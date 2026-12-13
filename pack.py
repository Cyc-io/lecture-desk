"""Build a source-only archive from an explicit allowlist. No Git history, models, or user data."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent
FILES = (
    ".gitignore",
    ".gitattributes",
    "README.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "THIRD_PARTY_NOTICES.md",
    "LICENSE",
    "requirements.txt",
    "package.json",
    "package-lock.json",
    "launcher.py",
    "start.cmd",
    "start.bat",
    "download-course.cmd",
    "smoke.py",
    "audio_isolation_smoke.py",
    "P0_AUDIO_ISOLATION_HANDOFF.md",
    "sync_core.py",
    "pack.py",
    "packaging/build_windows.py",
    "packaging/generate_icon.py",
    "packaging/LectureDesk.iss",
    "packaging/assets/lecture-desk.ico",
    "web/index.html",
    "web/app.js",
    "web/style.css",
    "replay_companion/__init__.py",
    "replay_companion/__main__.py",
    "replay_companion/asr.py",
    "replay_companion/astra_video.py",
    "replay_companion/benchmarks.py",
    "replay_companion/browser.py",
    "replay_companion/capture.py",
    "replay_companion/content_filter.py",
    "replay_companion/courseware.py",
    "replay_companion/engine.py",
    "replay_companion/errors.py",
    "replay_companion/fast_media.py",
    "replay_companion/health.py",
    "replay_companion/media_registry.py",
    "replay_companion/multicam.py",
    "replay_companion/notifications.py",
    "replay_companion/ocr.py",
    "replay_companion/offline_pipeline.py",
    "replay_companion/offline_video.py",
    "replay_companion/player_audio.js",
    "replay_companion/power.py",
    "replay_companion/presets/__init__.py",
    "replay_companion/provider.py",
    "replay_companion/recovery.py",
    "replay_companion/region.py",
    "replay_companion/runtime.py",
    "replay_companion/stage_cache.py",
    "replay_companion/storage_monitor.py",
    "replay_companion/tasks.py",
    "replay_companion/timeline.py",
    "replay_companion/updater.py",
    "replay_companion/version.py",
    "replay_companion/video.py",
    "replay_companion/windows.py",
    "replay_companion/security/__init__.py",
    "replay_companion/security/api_keys.py",
    "replay_companion/security/logging.py",
    "replay_companion/slide_deck.py",
    "replay_companion/downloads/__init__.py",
    "replay_companion/downloads/model_downloader.py",
    "replay_companion/diagnostics/__init__.py",
    "replay_companion/diagnostics/environment.py",
    "replay_companion/diagnostics/report.py",
    "replay_companion/intelligence/__init__.py",
    "replay_companion/intelligence/chapters.py",
    "replay_companion/intelligence/chunking.py",
    "replay_companion/intelligence/citations.py",
    "replay_companion/intelligence/emphasis.py",
    "replay_companion/intelligence/generator.py",
    "replay_companion/intelligence/models.py",
    "replay_companion/intelligence/review.py",
    "replay_companion/intelligence/templates.py",
    "replay_companion/intelligence/usage.py",
    "replay_companion/library/__init__.py",
    "replay_companion/library/core.py",
    "replay_companion/exporters/__init__.py",
    "replay_companion/exporters/common.py",
    "replay_companion/exporters/equations.py",
    "replay_companion/exporters/markdown.py",
    "replay_companion/exporters/pdf.py",
    "replay_companion/exporters/subtitles.py",
    "replay_companion/exporters/word.py",
    "docs/recording-reliability-integration.md",
    "docs/integration/security.md",
    "docs/integration/intelligence.md",
    "docs/integration/library.md",
    "docs/integration/offline-video.md",
    "docs/OFFLINE_PROCESSING_GUIDE.md",
    "docs/API_CONTRACT.md",
    "docs/PERFORMANCE_REPORT.md",
    "docs/TEST_REPORT.md",
    "docs/GITHUB_RELEASE_HANDOFF.md",
    "docs/FINAL_AUDIT.md",
    "docs/BUILD_GUIDE.md",
    "docs/RELEASE_CHECKLIST.md",
    "docs/KNOWN_ISSUES.md",
    "docs/assets/logo.svg",
)

FORBIDDEN_PREFIXES = ("data/", ".venv/", "node_modules/", ".git/", "dist/", "logs/")


def build_archive(target: Path | None = None) -> Path:
    dest = target or (ROOT / "dist/lecture-desk-source.zip")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(dest, "w", ZIP_DEFLATED) as archive:
        for name in FILES:
            if name.startswith(FORBIDDEN_PREFIXES):
                raise ValueError(f"Forbidden path in release whitelist: {name}")
            path = ROOT / name
            if not path.is_file() or path.is_symlink() or path.resolve() != path:
                raise ValueError(f"Invalid source file: {name}")
            archive.write(path, "lecture-desk/" + name)
    return dest


if __name__ == "__main__":
    print(build_archive())
