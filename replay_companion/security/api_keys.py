"""Current-user Windows DPAPI storage for provider API keys."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit


class ApiKeyStoreError(RuntimeError):
    """Base class for safe API-key storage failures."""


class UnsupportedPlatformError(ApiKeyStoreError):
    """DPAPI is unavailable on this platform."""


class DecryptionError(ApiKeyStoreError):
    """A protected key could not be decrypted or verified."""


class EndpointMismatchError(ApiKeyStoreError):
    """A key saved for another endpoint must not be reused automatically."""


class ConfigFormatError(ApiKeyStoreError):
    """Configuration JSON is malformed or not an object."""


class DPAPIBackend(Protocol):
    def protect(self, plaintext: bytes) -> bytes: ...
    def unprotect(self, ciphertext: bytes) -> bytes: ...


@dataclass(frozen=True)
class MigrationResult:
    migrated: bool
    has_key: bool
    message: str


@dataclass(frozen=True)
class KeyStatus:
    has_key: bool
    protected: bool
    endpoint_matches: bool | None
    needs_migration: bool
    reason: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {"hasKey": self.has_key, "protected": self.protected,
                "endpointMatches": self.endpoint_matches,
                "needsMigration": self.needs_migration, "reason": self.reason}


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


class WindowsDPAPI:
    """ctypes wrapper for CryptProtectData/CryptUnprotectData current-user scope."""

    _CRYPTPROTECT_UI_FORBIDDEN = 0x1

    def __init__(self) -> None:
        if os.name != "nt":
            raise UnsupportedPlatformError(
                "Windows DPAPI 仅支持 Windows；未写入明文密钥，请使用 Windows 或其他受支持的安全存储。"
            )
        self._crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_DATA_BLOB), ctypes.c_wchar_p,
            ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(_DATA_BLOB)]
        self._crypt32.CryptProtectData.restype = ctypes.c_bool
        self._crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_DATA_BLOB),
            ctypes.POINTER(ctypes.c_wchar_p), ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_DATA_BLOB)]
        self._crypt32.CryptUnprotectData.restype = ctypes.c_bool
        self._kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        self._kernel32.LocalFree.restype = ctypes.c_void_p

    @staticmethod
    def _blob(data: bytes) -> tuple[_DATA_BLOB, Any]:
        buffer = ctypes.create_string_buffer(data)
        return _DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer

    def protect(self, plaintext: bytes) -> bytes:
        if not plaintext:
            raise ApiKeyStoreError("不能保护空密钥。")
        source, keepalive = self._blob(plaintext)
        output = _DATA_BLOB()
        if not self._crypt32.CryptProtectData(ctypes.byref(source), None, None, None, None,
                                               self._CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output)):
            raise ApiKeyStoreError(f"Windows DPAPI 加密失败（错误码 {ctypes.get_last_error()}）。")
        try:
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            del keepalive
            self._kernel32.LocalFree(output.pbData)

    def unprotect(self, ciphertext: bytes) -> bytes:
        if not ciphertext:
            raise DecryptionError("受保护密钥为空。")
        source, keepalive = self._blob(ciphertext)
        output = _DATA_BLOB()
        description = ctypes.c_wchar_p()
        if not self._crypt32.CryptUnprotectData(ctypes.byref(source), ctypes.byref(description),
                None, None, None, self._CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output)):
            raise DecryptionError(f"Windows DPAPI 解密失败（错误码 {ctypes.get_last_error()}）。")
        try:
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            del keepalive
            if description:
                self._kernel32.LocalFree(description)
            self._kernel32.LocalFree(output.pbData)


def normalize_endpoint(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    result = value.strip().rstrip("/")
    if not result:
        return None
    parts = urlsplit(result)
    if not parts.hostname or parts.username is not None:
        return None
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    if parts.port == 0:
        return None
    if parts.port and parts.port != {"https": 443, "http": 80}.get(parts.scheme):
        host += f":{parts.port}"
    return parts._replace(netloc=host).geturl()


def _read_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as stream:
            value = json.load(stream)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ConfigFormatError(f"无法安全读取配置文件：{path.name}。") from exc
    if not isinstance(value, dict):
        raise ConfigFormatError("配置文件必须是 JSON 对象。")
    return value


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    temporary: Path | None = None
    try:
        descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        temporary = Path(name)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        temporary = None
        if os.name != "nt":
            try:
                directory = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            except OSError:
                pass
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class ApiKeyStore:
    """Protect an API key in the existing JSON config with Windows DPAPI.

    New blobs include the canonical endpoint inside the protected payload.
    The active endpoint is mirrored in the two legacy fields for compatibility.
    """

    def __init__(self, config_path: str | os.PathLike[str], *, backend: DPAPIBackend | None = None,
                 key_field: str = "apiKey", encrypted_field: str = "apiKeyEncrypted",
                 endpoint_field: str = "apiKeyEndpoint") -> None:
        self.config_path = Path(config_path)
        self.backend = backend
        self.key_field = key_field
        self.encrypted_field = encrypted_field
        self.endpoint_field = endpoint_field

    def _backend(self) -> DPAPIBackend:
        if self.backend is None:
            self.backend = WindowsDPAPI()
        return self.backend

    def _entries(self, config):
        entries = config.get("apiKeyEntries")
        if entries is not None:
            if not isinstance(entries, dict):
                raise ConfigFormatError("密钥索引格式错误")
            return dict(entries)
        saved = normalize_endpoint(config.get(self.endpoint_field))
        blob = config.get(self.encrypted_field)
        return {saved: blob} if saved and blob else {}

    def status(self, endpoint: str | None = None) -> KeyStatus:
        config = _read_config(self.config_path)
        entries = self._entries(config)
        current = normalize_endpoint(endpoint or config.get("baseURL"))
        if entries.get(current):
            return KeyStatus(True, True, True, False)
        if config.get(self.key_field) and current == normalize_endpoint(config.get("baseURL")):
            return KeyStatus(True, False, None, True, "发现旧版明文配置，请先迁移。")
        if entries:
            return KeyStatus(False, False, False, False, "此地址未保存密钥，不会复用其他地址的密钥。")
        return KeyStatus(False, False, None, False)

    def public_status(self, endpoint: str | None = None) -> dict[str, Any]:
        return self.status(endpoint).to_public_dict()

    def has_key(self) -> bool:
        return self.status().has_key

    def _seal(self, key, binding):
        raw = json.dumps([binding, key], ensure_ascii=False).encode("utf-8")
        backend = self._backend()
        encrypted = backend.protect(raw)
        try:
            if backend.unprotect(encrypted) != raw:
                raise ValueError
        except Exception as exc:
            raise DecryptionError("API Key 加密验证失败，原配置未更改。") from exc
        return base64.b64encode(encrypted).decode("ascii")

    def commit(self, settings, *, key="", clear=False, endpoint=None):
        """Commit profile changes and credential changes in one atomic replace."""
        old = _read_config(self.config_path)
        entries = self._entries(old)
        active = normalize_endpoint(settings.get("baseURL"))
        target = normalize_endpoint(endpoint or settings.get("baseURL"))
        if not target:
            raise ApiKeyStoreError("保存 API Key 前必须提供 API 地址。")
        updated = dict(settings)
        for field in (self.key_field, self.encrypted_field, self.endpoint_field, "apiKeyEntries"):
            updated.pop(field, None)
        legacy = old.get(self.key_field)
        previous = normalize_endpoint(old.get("baseURL"))
        if legacy and not old.get(self.encrypted_field) and not ((key or clear) and target == previous):
            if previous != active:
                raise ApiKeyStoreError("请先迁移或清除旧版明文密钥，再更换地址。")
            updated[self.key_field] = legacy
        if clear:
            entries.pop(target, None)
        elif key:
            entries[target] = self._seal(key, target)
        # Upgrade the single legacy ciphertext only after verifying its original binding.
        if "apiKeyEntries" not in old:
            for address in entries:
                if address != target or not key:
                    entries[address] = self._seal(self.read(endpoint=address), address)
        if entries:
            updated["apiKeyEntries"] = entries
        if active in entries:
            updated[self.encrypted_field] = entries[active]
            updated[self.endpoint_field] = active
        _atomic_json(self.config_path, updated)

    def save(self, key: str, *, endpoint: str | None = None) -> None:
        if not isinstance(key, str) or not key.strip():
            raise ApiKeyStoreError("API Key 不能为空。")
        self.commit(_read_config(self.config_path), key=key, endpoint=endpoint)

    def read(self, *, endpoint: str | None = None) -> str:
        config = _read_config(self.config_path)
        current = normalize_endpoint(endpoint or config.get("baseURL"))
        entries = self._entries(config)
        if not current or current not in entries:
            if entries:
                raise EndpointMismatchError("API 地址变化或未确认，未自动向新地址发送原密钥。")
            raise ApiKeyStoreError("尚未保存受保护的 API Key。")
        try:
            ciphertext = base64.b64decode(entries[current], validate=True)
            result = self._backend().unprotect(ciphertext).decode("utf-8")
            if "apiKeyEntries" in config or result.startswith('["'):
                binding, result = json.loads(result)
                if binding != current:
                    raise EndpointMismatchError("密钥与 API 地址不匹配。")
            if not isinstance(result, str) or not result:
                raise ValueError
            return result
        except (UnsupportedPlatformError, EndpointMismatchError):
            raise
        except Exception as exc:
            raise DecryptionError("无法解密 API Key，请重新输入；未写入明文。") from exc

    def migrate_legacy_config(self, *, endpoint: str | None = None) -> MigrationResult:
        config = _read_config(self.config_path)
        old_key = config.get(self.key_field)
        if not isinstance(old_key, str) or not old_key.strip():
            return MigrationResult(False, self.status(endpoint).has_key, "没有发现需要迁移的旧版明文密钥。")
        binding = normalize_endpoint(config.get("baseURL"))
        if not binding or (endpoint and normalize_endpoint(endpoint) != binding):
            raise EndpointMismatchError("旧版密钥地址不匹配，无法安全迁移。")
        self.save(old_key.strip(), endpoint=binding)
        return MigrationResult(True, True, "旧版 API Key 已迁移到当前用户 DPAPI 保护存储。")

    def delete(self, *, endpoint: str | None = None) -> None:
        self.commit(_read_config(self.config_path), clear=True, endpoint=endpoint)
