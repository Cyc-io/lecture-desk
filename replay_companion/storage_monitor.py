"""Disk-space forecasts, categorized usage and safe cache cleanup previews."""
import secrets
import shutil
import time
from pathlib import Path


GIB = 1024 ** 3
MIB = 1024 ** 2


def _size(path):
    try:
        if path.is_file() and not path.is_symlink():
            return path.stat().st_size
    except OSError:
        return 0
    return 0


def _model_files(root):
    # Do not follow symlinks or Windows junctions, including the models root.
    if root.is_dir() and root.resolve() == root:
        for path in root.iterdir():
            if path.is_symlink() or path.resolve() != path:
                continue
            if path.is_dir():
                yield from _model_files(path)
            elif path.is_file():
                yield path


def _temporary(path):
    lower = path.name.lower()
    if lower.endswith(".lock"):
        return False
    return lower.endswith((".part", ".part.json", ".tmp")) or (path.name.startswith("tmp") and not path.suffix)


class StorageMonitor:
    def __init__(self, data_root, notes_root, minimum_start_bytes=350 * MIB,
                 warning_free_bytes=2 * GIB, critical_free_bytes=350 * MIB):
        self.data_root = Path(data_root).resolve()
        self.notes_root = Path(notes_root).resolve()
        self.minimum_start_bytes = minimum_start_bytes
        self.warning_free_bytes = warning_free_bytes
        self.critical_free_bytes = critical_free_bytes
        self._preview = None
        self._preview_token = None
        self._rate = 0.0
        self._last_sample = None
        self._last_usage_at = None
        self._usage = {"audio": 0, "screenshots": 0, "models": 0, "temporary": 0}

    def free_bytes(self):
        return shutil.disk_usage(self.data_root).free

    def before_start(self):
        free = self.free_bytes()
        if free < self.minimum_start_bytes:
            raise OSError("磁盘剩余空间不足，无法安全开始录制")
        return free

    def snapshot(self, elapsed=0):
        now = time.monotonic()
        refreshed = self._last_usage_at is None or now - self._last_usage_at >= 5
        if refreshed:
            usage = {"audio": 0, "screenshots": 0, "models": 0, "temporary": 0}
            for path in self.notes_root.glob("*/*"):
                if not path.is_file() or path.is_symlink():
                    continue
                name = path.name
                if name.startswith("audio-") and name.endswith(".wav"):
                    usage["audio"] += _size(path)
                elif name.startswith("board-") and name.endswith(".jpg"):
                    usage["screenshots"] += _size(path)
                elif name.endswith((".tmp", ".part")):
                    usage["temporary"] += _size(path)
            models = self.data_root / "models"
            for path in _model_files(models):
                usage["temporary" if _temporary(path) else "models"] += _size(path)
            self._usage = usage
            self._last_usage_at = now
        usage = self._usage
        written = usage["audio"] + usage["screenshots"]
        if refreshed:
            if self._last_sample and now > self._last_sample[0]:
                previous_time, previous_size = self._last_sample
                self._rate = max(0.0, (written - previous_size) / (now - previous_time))
            self._last_sample = (now, written)
        free = self.free_bytes()
        estimate = max(0, int((free - self.critical_free_bytes) / self._rate)) if self._rate > 0 else None
        state = "critical" if free < self.critical_free_bytes else "low" if free < self.warning_free_bytes else "ok"
        return dict(freeBytes=free, categories=usage, writeBytesPerSecond=round(self._rate, 1),
                    estimatedSeconds=estimate, state=state, minimumStartBytes=self.minimum_start_bytes)

    def preview_cleanup(self):
        models = self.data_root / "models"
        candidates = []
        for path in _model_files(models):
            if path.name.lower().endswith(".lock"):
                continue
            if (_temporary(path) or path.suffix.lower() in (".onnx", ".tokens")
                    or path.relative_to(models).as_posix() == "sensevoice/tokens.txt"):
                stat = path.stat()
                candidates.append((path, stat.st_size, stat.st_mtime_ns, stat.st_ino))
        self._preview = candidates
        self._preview_token = secrets.token_urlsafe(24)
        return dict(token=self._preview_token,
                    files=[dict(name=str(path.relative_to(models)), category="模型/临时缓存", sizeBytes=size)
                           for path, size, *_ in candidates],
                    totalBytes=sum(size for _, size, *_ in candidates))

    def clear_preview(self, token):
        if not self._preview or not isinstance(token, str) or not secrets.compare_digest(token, self._preview_token):
            raise ValueError("清理预览已失效，请重新预览")
        removed, freed = 0, 0
        for path, size, modified, inode in self._preview:
            try:
                resolved = path.resolve(strict=True)
                stat = path.stat()
                if (resolved != path or path.is_symlink()
                        or (stat.st_size, stat.st_mtime_ns, stat.st_ino) != (size, modified, inode)):
                    continue
                path.unlink()
                removed += 1
                freed += size
            except OSError:
                continue
        self._preview = self._preview_token = None
        self._last_usage_at = None
        return dict(filesRemoved=removed, bytesFreed=freed)
