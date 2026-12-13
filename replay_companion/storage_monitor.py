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
                 warning_free_bytes=2 * GIB, critical_free_bytes=350 * MIB,
                 videos_root=None):
        self.data_root = Path(data_root).resolve()
        self.notes_root = Path(notes_root).resolve()
        self.videos_root = Path(videos_root).resolve() if videos_root else (self.data_root / "videos").resolve()
        self.minimum_start_bytes = minimum_start_bytes
        self.warning_free_bytes = warning_free_bytes
        self.critical_free_bytes = critical_free_bytes
        self._preview = None
        self._preview_token = None
        self._rate = 0.0
        self._last_sample = None
        self._last_usage_at = None
        self._usage = {"audio": 0, "screenshots": 0, "models": 0, "temporary": 0}

    def set_videos_root(self, new_dir):
        target = Path(new_dir).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        if not target.is_dir():
            raise ValueError("资料保存目录无效")
        self.videos_root = target
        self._last_usage_at = None
        return target

    def free_bytes(self, target_dir=None):
        root = Path(target_dir) if target_dir else self.data_root
        if not root.exists():
            root = self.data_root
        return shutil.disk_usage(root).free

    def total_bytes(self, target_dir=None):
        root = Path(target_dir) if target_dir else self.data_root
        if not root.exists():
            root = self.data_root
        return shutil.disk_usage(root).total

    def estimate_task_bytes(self, mode="fast_text", duration=0.0, file_size=0, keep_video=True):
        """Conservative pre-task capacity estimate based on media size, duration, and mode."""
        dur = max(0.0, float(duration or 0.0))
        fsize = max(0, int(file_size or 0))
        video_bytes = fsize if keep_video else 0
        # 16 kHz mono 16-bit PCM = 32,000 bytes/sec
        audio_bytes = int(dur * 32000) if mode != "assets_only" else int(dur * 32000)
        # Sparse slides ~ 1 slide per 40s * ~180 KB JPEG
        slide_bytes = int((dur / 40.0) * 180 * 1024) if mode == "full_multimedia" else 0
        overhead = 32 * MIB
        total = video_bytes + audio_bytes + slide_bytes + overhead
        free = self.free_bytes(self.videos_root if keep_video else self.data_root)
        return {
            "estimatedBytes": total,
            "freeBytes": free,
            "sufficient": free >= total + self.critical_free_bytes,
            "marginBytes": free - total,
            "breakdown": {
                "videoBytes": video_bytes,
                "audioCacheBytes": audio_bytes,
                "slideImagesBytes": slide_bytes,
                "safetyBufferBytes": overhead,
            },
        }

    def detailed_snapshot(self, media_registry=None):
        """Full 8-category storage breakdown + per-course usage table."""
        cats = {
            "originalVideos": 0,
            "downloadedVideos": 0,
            "audioCache": 0,
            "slideImages": 0,
            "ocrTranscripts": 0,
            "aiNotes": 0,
            "localModels": 0,
            "tempFiles": 0,
        }
        reg_entries = media_registry.list_entries() if media_registry is not None else {}
        counted_video_paths: set[str] = set()
        per_course: list[dict] = []

        if self.notes_root.is_dir():
            for sdir in sorted(self.notes_root.iterdir()):
                if not sdir.is_dir() or sdir.is_symlink():
                    continue
                sid = sdir.name
                if len(sid) != 32:
                    continue
                course_title = sid
                sjson = sdir / "session.json"
                if sjson.is_file():
                    try:
                        import json
                        meta = json.loads(sjson.read_text("utf-8"))
                        course_title = str(meta.get("course") or sid)
                    except Exception:
                        pass
                c_audio = c_slides = c_ocr_tr = c_notes = c_temp = 0
                for p in sdir.rglob("*"):
                    if not p.is_file() or p.is_symlink():
                        continue
                    sz = _size(p)
                    name = p.name
                    if _temporary(p):
                        c_temp += sz
                    elif name.startswith("audio-") and name.endswith(".wav"):
                        c_audio += sz
                    elif name.startswith("board-") and name.endswith(".jpg"):
                        c_slides += sz
                    elif name in (
                        "transcript.json", "transcript_corrected.json", "ocr.json",
                        "reference.txt", "filter_report.json", "chapters.json",
                        "courseware.json", "slide_deck.json",
                    ):
                        c_ocr_tr += sz
                    elif name == "note.json" or p.parent.name == "versions":
                        c_notes += sz
                cats["audioCache"] += c_audio
                cats["slideImages"] += c_slides
                cats["ocrTranscripts"] += c_ocr_tr
                cats["aiNotes"] += c_notes
                cats["tempFiles"] += c_temp

                c_dl_vid = 0
                c_orig_vid = 0
                reg = reg_entries.get(sid)
                if isinstance(reg, dict) and reg.get("path"):
                    vp = Path(reg["path"])
                    if vp.is_file() and not vp.is_symlink():
                        vsz = _size(vp)
                        vkey = str(vp.resolve())
                        if reg.get("sourceKind") == "downloaded":
                            c_dl_vid = vsz
                            if vkey not in counted_video_paths:
                                cats["downloadedVideos"] += vsz
                                counted_video_paths.add(vkey)
                        else:
                            c_orig_vid = vsz
                            if vkey not in counted_video_paths:
                                cats["originalVideos"] += vsz
                                counted_video_paths.add(vkey)

                total_c = c_audio + c_slides + c_ocr_tr + c_notes + c_temp + c_dl_vid + c_orig_vid
                per_course.append({
                    "sessionId": sid,
                    "course": course_title,
                    "audioBytes": c_audio,
                    "slideBytes": c_slides,
                    "transcriptOcrBytes": c_ocr_tr,
                    "noteBytes": c_notes,
                    "tempBytes": c_temp,
                    "downloadedVideoBytes": c_dl_vid,
                    "originalVideoBytes": c_orig_vid,
                    "totalBytes": total_c,
                    "hasDownloadedVideo": c_dl_vid > 0,
                    "hasOriginalVideo": c_orig_vid > 0,
                })

        # Unregistered downloaded videos or temp files inside videos_root
        if self.videos_root.is_dir():
            for p in self.videos_root.iterdir():
                if not p.is_file() or p.is_symlink():
                    continue
                sz = _size(p)
                if _temporary(p):
                    cats["tempFiles"] += sz
                elif p.suffix.lower() in (".mp4", ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".m4v", ".mov", ".mkv", ".webm"):
                    vkey = str(p.resolve())
                    if vkey not in counted_video_paths:
                        cats["downloadedVideos"] += sz
                        counted_video_paths.add(vkey)

        models = self.data_root / "models"
        for p in _model_files(models):
            cats["tempFiles" if _temporary(p) else "localModels"] += _size(p)

        free = self.free_bytes()
        total_disk = self.total_bytes()
        state = "critical" if free < self.critical_free_bytes else "low" if free < self.warning_free_bytes else "ok"
        per_course.sort(key=lambda item: item["totalBytes"], reverse=True)
        return {
            "freeBytes": free,
            "totalDiskBytes": total_disk,
            "state": state,
            "minimumStartBytes": self.minimum_start_bytes,
            "videosDir": str(self.videos_root),
            "categories": cats,
            "totalManagedBytes": sum(cats.values()),
            "perCourse": per_course,
        }

    def clean_temp_files(self, *, active_session_ids=()):
        """Clean invalid .tmp/.part files safely. Never touches .lock, notes, or original videos."""
        active = set(active_session_ids or ())
        removed, freed = 0, 0
        roots = [self.data_root / "models", self.videos_root]
        for r in roots:
            if not r.is_dir():
                continue
            for p in list(r.rglob("*")):
                if not p.is_file() or p.is_symlink() or not _temporary(p):
                    continue
                sz = _size(p)
                try:
                    p.unlink()
                    removed += 1
                    freed += sz
                except OSError:
                    pass
        if self.notes_root.is_dir():
            for sdir in self.notes_root.iterdir():
                if not sdir.is_dir() or sdir.name in active:
                    continue
                for p in list(sdir.iterdir()):
                    if p.is_file() and not p.is_symlink() and _temporary(p):
                        sz = _size(p)
                        try:
                            p.unlink()
                            removed += 1
                            freed += sz
                        except OSError:
                            pass
        self._last_usage_at = None
        return {"filesRemoved": removed, "bytesFreed": freed}

    def clean_regenerable_cache(self, session_id=None, *, clean_audio=True, clean_slides=False, active_session_ids=()):
        """Clean regenerable audio/slide caches without EVER touching notes, transcripts, or videos."""
        active = set(active_session_ids or ())
        removed, freed = 0, 0
        if not self.notes_root.is_dir():
            return {"filesRemoved": 0, "bytesFreed": 0}
        targets = [self.notes_root / session_id] if session_id else list(self.notes_root.iterdir())
        for sdir in targets:
            if not sdir.is_dir() or sdir.is_symlink() or sdir.name in active or len(sdir.name) != 32:
                continue
            for p in list(sdir.iterdir()):
                if not p.is_file() or p.is_symlink():
                    continue
                should = (
                    (clean_audio and p.name.startswith("audio-") and p.name.endswith(".wav"))
                    or (clean_slides and p.name.startswith("board-") and p.name.endswith(".jpg"))
                )
                if should:
                    sz = _size(p)
                    try:
                        p.unlink()
                        removed += 1
                        freed += sz
                    except OSError:
                        pass
        self._last_usage_at = None
        return {"filesRemoved": removed, "bytesFreed": freed}

    def clean_all_caches(self, *, active_session_ids=()):
        """One-click safe cleanup: remove temporary files + regenerable PCM audio caches."""
        temp_res = self.clean_temp_files(active_session_ids=active_session_ids)
        audio_res = self.clean_regenerable_cache(
            None,
            clean_audio=True,
            clean_slides=False,
            active_session_ids=active_session_ids,
        )
        staging = self.data_root / "courseware_staging"
        extra_removed = extra_freed = 0
        if staging.is_dir() and not staging.is_symlink():
            cutoff = time.time() - 86400
            for p in list(staging.iterdir()):
                if not p.is_file() or p.is_symlink():
                    continue
                try:
                    if p.stat().st_mtime < cutoff:
                        sz = _size(p)
                        p.unlink()
                        extra_removed += 1
                        extra_freed += sz
                except OSError:
                    pass
        return {
            "filesRemoved": temp_res["filesRemoved"] + audio_res["filesRemoved"] + extra_removed,
            "bytesFreed": temp_res["bytesFreed"] + audio_res["bytesFreed"] + extra_freed,
            "tempFilesRemoved": temp_res["filesRemoved"],
            "audioCacheRemoved": audio_res["filesRemoved"],
        }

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
