"""Current-user Windows DPAPI storage for provider API keys."""

from __future__ import annotations

import base64
import binascii
import ctypes
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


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


def _endpoint(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    result = value.strip().rstrip("/")
    return result or None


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

    The encrypted blob is base64-encoded in ``apiKeyEncrypted``. The endpoint
    binding is stored beside it; changing ``baseURL`` makes ``read`` fail closed.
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

    def status(self, endpoint: str | None = None) -> KeyStatus:
        config = _read_config(self.config_path)
        legacy = isinstance(config.get(self.key_field), str) and bool(config[self.key_field].strip())
        blob = config.get(self.encrypted_field)
        protected = isinstance(blob, str) and bool(blob)
        if not protected:
            return KeyStatus(legacy, False, None, legacy, "发现旧版明文配置，请先迁移。" if legacy else None)
        saved = _endpoint(config.get(self.endpoint_field))
        current = _endpoint(endpoint or config.get("baseURL"))
        if saved is None or current is None:
            return KeyStatus(True, True, None, legacy, "需要明确 API 地址后才能读取密钥。")
        if saved != current:
            return KeyStatus(True, True, False, legacy, "API 地址已变化，未自动复用原密钥。")
        return KeyStatus(True, True, True, legacy)

    def public_status(self, endpoint: str | None = None) -> dict[str, Any]:
        return self.status(endpoint).to_public_dict()

    def has_key(self) -> bool:
        return self.status().has_key

    def save(self, key: str, *, endpoint: str | None = None) -> None:
        if not isinstance(key, str) or not key.strip():
            raise ApiKeyStoreError("API Key 不能为空。")
        config = _read_config(self.config_path)
        binding = _endpoint(endpoint or config.get("baseURL"))
        if binding is None:
            raise ApiKeyStoreError("保存 API Key 前必须提供 API 地址。")
        raw = key.encode("utf-8")
        backend = self._backend()
        encrypted = backend.protect(raw)
        try:
            if backend.unprotect(encrypted) != raw:
                raise DecryptionError("API Key 加密后验证不一致，原配置未更改。")
        except ApiKeyStoreError:
            raise
        except Exception as exc:
            raise DecryptionError("API Key 加密后无法验证，原配置未更改。") from exc
        updated = dict(config)
        updated.pop(self.key_field, None)
        updated[self.encrypted_field] = base64.b64encode(encrypted).decode("ascii")
        updated[self.endpoint_field] = binding
        _atomic_json(self.config_path, updated)

    def read(self, *, endpoint: str | None = None) -> str:
        config = _read_config(self.config_path)
        encoded = config.get(self.encrypted_field)
        if not isinstance(encoded, str) or not encoded:
            if isinstance(config.get(self.key_field), str) and config[self.key_field].strip():
                raise ApiKeyStoreError("检测到旧版明文 API Key，请显式调用 migrate_legacy_config()。")
            raise ApiKeyStoreError("尚未保存 API Key。")
        saved = _endpoint(config.get(self.endpoint_field))
        current = _endpoint(endpoint or config.get("baseURL"))
        if saved is None or current is None or saved != current:
            raise EndpointMismatchError("API 地址变化或未确认，未自动向新地址发送原密钥。")
        try:
            ciphertext = base64.b64decode(encoded, validate=True)
            result = self._backend().unprotect(ciphertext).decode("utf-8")
        except UnsupportedPlatformError:
            raise
        except Exception as exc:
            raise DecryptionError("无法解密 API Key，请重新输入；未写入明文。") from exc
        if not result:
            raise DecryptionError("解密后的 API Key 为空，请重新输入。")
        return result

    def migrate_legacy_config(self, *, endpoint: str | None = None) -> MigrationResult:
        config = _read_config(self.config_path)
        old_key = config.get(self.key_field)
        if not isinstance(old_key, str) or not old_key.strip():
            return MigrationResult(False, isinstance(config.get(self.encrypted_field), str), "没有发现需要迁移的旧版明文密钥。")
        binding = _endpoint(endpoint or config.get("baseURL"))
        if binding is None:
            raise ApiKeyStoreError("旧版配置缺少 API 地址，无法安全迁移。")
        plaintext = old_key.strip().encode("utf-8")
        backend = self._backend()
        encrypted = backend.protect(plaintext)
        try:
            if backend.unprotect(encrypted) != plaintext:
                raise DecryptionError("旧版 API Key 加密后验证不一致，明文仍保留。")
        except ApiKeyStoreError:
            raise
        except Exception as exc:
            raise DecryptionError("旧版 API Key 无法完成加密验证，明文仍保留。") from exc
        updated = dict(config)
        updated.pop(self.key_field, None)
        updated[self.encrypted_field] = base64.b64encode(encrypted).decode("ascii")
        updated[self.endpoint_field] = binding
        _atomic_json(self.config_path, updated)
        return MigrationResult(True, True, "旧版 API Key 已迁移到当前用户 DPAPI 保护存储。")

    def delete(self) -> None:
        config = _read_config(self.config_path)
        updated = dict(config)
        updated.pop(self.key_field, None)
        updated.pop(self.encrypted_field, None)
        updated.pop(self.endpoint_field, None)
        _atomic_json(self.config_path, updated)
