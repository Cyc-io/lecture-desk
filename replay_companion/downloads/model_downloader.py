"""Resumable, hash-verified downloads for explicitly configured model files."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urljoin, urlsplit

import httpx


class DownloadError(RuntimeError):
    """A download could not be safely completed."""


class DownloadCancelled(DownloadError):
    """The caller cancelled a download."""


class DownloadIntegrityError(DownloadError):
    """The downloaded file does not match its configured integrity data."""


class DownloadSpaceError(DownloadError):
    """There is insufficient disk space to continue."""


class DownloadLockError(DownloadError):
    """Another process owns the destination lock."""


@dataclass(frozen=True)
class DownloadSpec:
    name: str
    destination: Path
    sources: tuple[str, ...]
    sha256: str
    expected_size: int | None = None
    trusted_hosts: tuple[str, ...] = ()
    max_size: int = 2 * 1024 * 1024 * 1024
    replace_existing: bool = False

    def __post_init__(self) -> None:
        if not self.name or Path(self.name).name != self.name:
            raise ValueError("模型文件名必须是单个文件名。")
        if not self.sources:
            raise ValueError("至少需要一个明确配置的下载源。")
        if len(self.sha256) != 64 or any(char not in "0123456789abcdefABCDEF" for char in self.sha256):
            raise ValueError("必须配置有效的 SHA-256。")
        if self.expected_size is not None and self.expected_size <= 0:
            raise ValueError("expected_size 必须大于零。")
        if self.max_size <= 0 or (self.expected_size is not None and self.expected_size > self.max_size):
            raise ValueError("模型文件大小超出 max_size。")
        if not self.trusted_hosts:
            raise ValueError("必须显式配置可信下载主机白名单。")
        trusted = {host.lower().rstrip(".") for host in self.trusted_hosts}
        for source in self.sources:
            parsed = urlsplit(source)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError("下载源必须是无凭据、无查询参数的 HTTPS URL。")
            if parsed.hostname.lower().rstrip(".") not in trusted:
                raise ValueError("下载源主机不在可信白名单中。")


@dataclass(frozen=True)
class DownloadProgress:
    name: str
    status: str
    bytes_received: int
    total_bytes: int | None
    percent: float | None
    speed_bps: float | None
    eta_seconds: float | None
    attempt: int
    source_host: str


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    size: int
    sha256: str
    source_host: str
    elapsed_seconds: float


class DownloadControl:
    """Thread-safe pause/resume/cancel control, observed between chunks."""

    def __init__(self) -> None:
        self._cancelled = threading.Event()
        self._resume = threading.Event()
        self._resume.set()

    def pause(self) -> None:
        self._resume.clear()

    def resume(self) -> None:
        self._resume.set()

    def cancel(self) -> None:
        self._cancelled.set()
        self._resume.set()

    def checkpoint(self) -> None:
        while not self._resume.wait(0.1):
            if self._cancelled.is_set():
                raise DownloadCancelled("模型下载已取消；已完成部分保留以便续传。")
        if self._cancelled.is_set():
            raise DownloadCancelled("模型下载已取消；已完成部分保留以便续传。")


class _DestinationLock:
    def __init__(self, path: Path, timeout: float) -> None:
        self.path = path
        self.timeout = timeout
        self._stream = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._stream = self.path.open("a+b")
        if self._stream.seek(0, os.SEEK_END) == 0:
            self._stream.write(b"\0")
            self._stream.flush()
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self._stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self._stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self._stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except (OSError, BlockingIOError):
                if time.monotonic() >= deadline:
                    self._stream.close()
                    self._stream = None
                    raise DownloadLockError("相同模型正在下载，请稍后重试。") from None
                time.sleep(0.05)

    def __exit__(self, exc_type, exc, traceback) -> None:
        if self._stream is None:
            return
        try:
            self._stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._stream.fileno(), fcntl.LOCK_UN)
        finally:
            self._stream.close()
            self._stream = None


ProgressCallback = Callable[[DownloadProgress], None]


class ModelDownloader:
    def __init__(self, *, timeout: float = 30.0, retries: int = 2, chunk_size: int = 256 * 1024,
                 lock_timeout: float = 0.0, transport: httpx.BaseTransport | None = None,
                 free_space_reserve: int = 1024 * 1024) -> None:
        if retries < 0 or chunk_size <= 0:
            raise ValueError("retries 必须非负且 chunk_size 必须大于零。")
        self.timeout = timeout
        self.retries = retries
        self.chunk_size = chunk_size
        self.lock_timeout = lock_timeout
        self.transport = transport
        self.free_space_reserve = max(0, free_space_reserve)

    @staticmethod
    def _part_paths(destination: Path) -> tuple[Path, Path]:
        return destination.with_name(destination.name + ".part"), destination.with_name(destination.name + ".part.json")

    @staticmethod
    def _host(url: str) -> str:
        return (urlsplit(url).hostname or "").lower()

    def _request(self, client: httpx.Client, source: str, headers: dict[str, str], trusted: set[str]):
        url = source
        for _ in range(8):
            parsed = urlsplit(url)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                    or parsed.fragment or parsed.hostname.lower().rstrip(".") not in trusted):
                raise DownloadError("下载重定向目标不在 HTTPS 可信主机白名单中。")
            response = client.send(client.build_request("GET", url, headers=headers), stream=True)
            if response.status_code not in (301, 302, 303, 307, 308):
                return response, self._host(url)
            location = response.headers.get("location")
            response.close()
            if not location:
                raise DownloadError("下载源返回了无效重定向。")
            url = urljoin(url, location)
        raise DownloadError("下载源重定向次数过多。")

    @staticmethod
    def _metadata(path: Path) -> dict:
        try:
            value = json.loads(path.read_text("utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, UnicodeError):
            return {}

    @staticmethod
    def _write_metadata(path: Path, value: dict) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as stream:
                json.dump(value, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _validate_file(self, path: Path, spec: DownloadSpec) -> tuple[int, str]:
        size = path.stat().st_size
        if size > spec.max_size or (spec.expected_size is not None and size != spec.expected_size):
            raise DownloadIntegrityError("模型文件大小校验失败。")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(self.chunk_size), b""):
                digest.update(chunk)
        actual = digest.hexdigest()
        if actual.lower() != spec.sha256.lower():
            raise DownloadIntegrityError("模型文件 SHA-256 校验失败。")
        return size, actual

    def _check_space(self, directory: Path, required: int | None) -> None:
        if required is None:
            return
        try:
            free = shutil.disk_usage(directory).free
        except OSError:
            return
        if free < required + self.free_space_reserve:
            raise DownloadSpaceError("磁盘空间不足，模型下载已停止。")

    def _emit(self, callback: ProgressCallback | None, spec: DownloadSpec, status: str,
              received: int, total: int | None, started: float, attempt: int, host: str) -> None:
        if callback is None:
            return
        elapsed = max(time.monotonic() - started, 0.001)
        speed = received / elapsed
        percent = (min(100.0, received * 100.0 / total) if total else None)
        eta = (max(0.0, (total - received) / speed) if total and speed > 0 else None)
        callback(DownloadProgress(spec.name, status, received, total, percent, speed, eta, attempt, host))

    def _download_source(self, client: httpx.Client, spec: DownloadSpec, source: str, attempt: int,
                         part: Path, metadata_path: Path, control: DownloadControl,
                         progress: ProgressCallback | None, started: float) -> str:
        source_host = self._host(source)
        metadata = self._metadata(metadata_path)
        offset = part.stat().st_size if part.exists() else 0
        if metadata.get("source") != source or not metadata.get("validator"):
            part.unlink(missing_ok=True)
            metadata_path.unlink(missing_ok=True)
            metadata = {}
            offset = 0
        headers: dict[str, str] = {"Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
            headers["If-Range"] = metadata["validator"]
        response, final_host = self._request(client, source, headers, {h.lower().rstrip(".") for h in spec.trusted_hosts})
        try:
            if response.status_code == 416:
                match = re.fullmatch(r"bytes \*/(\d+)", response.headers.get("content-range", ""), re.I)
                server_size = int(match.group(1)) if match else None
                known_size = spec.expected_size if spec.expected_size is not None else server_size
                if known_size is not None and offset == known_size and (server_size is None or server_size == known_size):
                    try:
                        self._validate_file(part, spec)
                    except (OSError, DownloadIntegrityError):
                        part.unlink(missing_ok=True)
                        metadata_path.unlink(missing_ok=True)
                        raise DownloadIntegrityError("Range 文件已完整但校验失败，已清除损坏断点。") from None
                    return final_host
                part.unlink(missing_ok=True)
                metadata_path.unlink(missing_ok=True)
                raise DownloadError("Range 请求无效，已清除不完整文件；请重试下载。")
            range_total = None
            if response.status_code == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+|\*)",
                                     response.headers.get("content-range", ""), re.I)
                if not match or int(match.group(1)) != offset or int(match.group(2)) < offset:
                    part.unlink(missing_ok=True)
                    metadata_path.unlink(missing_ok=True)
                    raise DownloadError("服务器返回的 Content-Range 无效，已重置断点。")
                range_end = int(match.group(2))
                range_total = None if match.group(3) == "*" else int(match.group(3))
                if range_total is not None and range_end >= range_total:
                    part.unlink(missing_ok=True)
                    metadata_path.unlink(missing_ok=True)
                    raise DownloadError("服务器返回的 Content-Range 总长度无效，已重置断点。")
                if spec.expected_size is not None and range_total is not None and range_total != spec.expected_size:
                    part.unlink(missing_ok=True)
                    metadata_path.unlink(missing_ok=True)
                    raise DownloadIntegrityError("下载文件版本或总长度已变化，已清除旧断点。")
                mode = "ab" if offset else "wb"
            elif response.status_code == 200:
                # A server may ignore Range or an If-Range validator may have changed.
                offset = 0
                mode = "wb"
            else:
                response.raise_for_status()
                raise DownloadError(f"模型下载失败（HTTP {response.status_code}）。")

            if response.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
                raise DownloadError("下载源返回压缩编码；为保证断点和文件校验一致，已拒绝响应。")

            etag = response.headers.get("etag")
            validator = (etag if etag and not etag.strip().lower().startswith("w/")
                         else response.headers.get("last-modified"))
            if offset and (not validator or validator != metadata.get("validator")):
                part.unlink(missing_ok=True)
                metadata_path.unlink(missing_ok=True)
                raise DownloadError("续传响应无法确认文件版本，已清除旧断点；请重试。")
            if not validator:
                metadata_path.unlink(missing_ok=True)
            else:
                self._write_metadata(metadata_path, {"source": source, "validator": validator})

            content_length = response.headers.get("content-length")
            try:
                response_length = int(content_length) if content_length is not None else None
            except ValueError:
                response_length = None
            total = spec.expected_size or range_total
            if total is None and response_length is not None:
                total = offset + response_length if response.status_code == 206 else response_length
            if response_length is not None and response_length + offset > spec.max_size:
                raise DownloadIntegrityError("服务器声明的模型文件超过大小上限。")
            self._check_space(spec.destination.parent, (total - offset) if total else response_length)
            received = offset
            self._emit(progress, spec, "downloading", received, total, started, attempt, final_host)
            with part.open(mode) as output:
                for chunk in response.iter_bytes(self.chunk_size):
                    control.checkpoint()
                    if not chunk:
                        continue
                    output.write(chunk)
                    received += len(chunk)
                    if received > spec.max_size or (total is not None and received > total):
                        raise DownloadIntegrityError("模型下载内容超过配置文件大小。")
                    self._emit(progress, spec, "downloading", received, total, started, attempt, final_host)
                output.flush()
                os.fsync(output.fileno())
            if total is not None and received != total:
                raise DownloadError("下载中断：文件大小不完整，保留已验证断点以便续传。")
            return final_host
        finally:
            response.close()

    def download(self, spec: DownloadSpec, *, progress: ProgressCallback | None = None,
                 control: DownloadControl | None = None) -> DownloadResult:
        control = control or DownloadControl()
        destination = Path(spec.destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        lock_path = destination.with_name(destination.name + ".lock")
        part, metadata = self._part_paths(destination)
        if destination.is_file():
            try:
                size, digest = self._validate_file(destination, spec)
                return DownloadResult(destination, size, digest, "cache", time.monotonic() - started)
            except (OSError, DownloadIntegrityError):
                pass
        errors: list[str] = []
        with _DestinationLock(lock_path, self.lock_timeout):
            if destination.is_file():
                try:
                    size, digest = self._validate_file(destination, spec)
                    return DownloadResult(destination, size, digest, "cache", time.monotonic() - started)
                except (OSError, DownloadIntegrityError):
                    pass
            if destination.exists() and not spec.replace_existing:
                raise DownloadError("目标路径已有不符合当前校验信息的文件；为保护现有模型，未覆盖。确认替换后设置 replace_existing=True。")
            with httpx.Client(timeout=self.timeout, follow_redirects=False, trust_env=False,
                              transport=self.transport) as client:
                for attempt in range(1, self.retries + 2):
                    for source in spec.sources:
                        control.checkpoint()
                        try:
                            final_host = self._download_source(client, spec, source, attempt, part, metadata,
                                                               control, progress, started)
                            size, digest = self._validate_file(part, spec)
                            self._emit(progress, spec, "verified", size, size, started, attempt, final_host)
                            if destination.exists() and not spec.replace_existing:
                                try:
                                    cached_size, cached_digest = self._validate_file(destination, spec)
                                except (OSError, DownloadIntegrityError):
                                    raise DownloadError("下载期间目标路径出现其他文件；为保护现有模型，未覆盖。") from None
                                part.unlink(missing_ok=True)
                                metadata.unlink(missing_ok=True)
                                return DownloadResult(destination, cached_size, cached_digest, "cache",
                                                      time.monotonic() - started)
                            os.replace(part, destination)
                            metadata.unlink(missing_ok=True)
                            return DownloadResult(destination, size, digest, final_host,
                                                  time.monotonic() - started)
                        except DownloadCancelled:
                            raise
                        except (httpx.HTTPError, OSError, DownloadError) as exc:
                            if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                                raise DownloadSpaceError("磁盘空间不足，模型下载已停止。") from None
                            if isinstance(exc, DownloadIntegrityError):
                                part.unlink(missing_ok=True)
                                metadata.unlink(missing_ok=True)
                            errors.append(type(exc).__name__)
                    if attempt <= self.retries:
                        time.sleep(min(0.25 * (2 ** (attempt - 1)), 2.0))
            if part.exists() and spec.expected_size is not None and part.stat().st_size > spec.expected_size:
                part.unlink(missing_ok=True)
                metadata.unlink(missing_ok=True)
            reason = ", ".join(errors[-4:]) or "unknown"
            if any("Timeout" in e for e in errors):
                raise DownloadError(f"语音模型下载超时（{reason}）：网络连接缓慢，请点击「继续」断点续传或使用离线导入。")
            raise DownloadError(f"模型文件下载或校验失败；已尝试配置源并重试（{reason}）。")

    def import_file(self, source_path: str | os.PathLike[str], spec: DownloadSpec) -> DownloadResult:
        """Validate an offline model and atomically install without deleting its source."""
        source = Path(source_path)
        destination = Path(spec.destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        lock_path = destination.with_name(destination.name + ".lock")
        part, metadata = self._part_paths(destination)
        with _DestinationLock(lock_path, self.lock_timeout):
            if destination.is_file():
                try:
                    size, digest = self._validate_file(destination, spec)
                    return DownloadResult(destination, size, digest, "cache", time.monotonic() - started)
                except (OSError, DownloadIntegrityError):
                    pass
            if destination.exists() and not spec.replace_existing:
                raise DownloadError("目标路径已有不符合当前校验信息的文件；为保护现有模型，未覆盖。确认替换后设置 replace_existing=True。")
            try:
                if source.stat().st_size > spec.max_size:
                    raise DownloadIntegrityError("导入模型超过大小上限。")
                self._check_space(destination.parent, source.stat().st_size)
                shutil.copyfile(source, part)
                size, digest = self._validate_file(part, spec)
                os.replace(part, destination)
                metadata.unlink(missing_ok=True)
                return DownloadResult(destination, size, digest, "offline-import", time.monotonic() - started)
            except OSError as exc:
                part.unlink(missing_ok=True)
                if exc.errno == errno.ENOSPC:
                    raise DownloadSpaceError("磁盘空间不足，离线模型未安装。") from None
                raise DownloadError("离线模型读取或安装失败。") from exc
            except DownloadError:
                part.unlink(missing_ok=True)
                raise
