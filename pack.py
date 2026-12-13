"""Build a source-only archive from an explicit list. No Git history or user data."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent
FILES = (
    "replay_companion/asr.py", "replay_companion/video.py",
    "replay_companion/windows.py",
    "replay_companion/browser.py", "replay_companion/player_audio.js",
    ".gitignore", ".gitattributes", "README.md", "LICENSE", "requirements.txt", "package.json",
    "package-lock.json", "start.cmd", "start.bat", "smoke.py", "audio_isolation_smoke.py", "P0_AUDIO_ISOLATION_HANDOFF.md", "sync_core.py", "pack.py",
    "web/index.html", "web/app.js", "web/style.css",
    "replay_companion/__init__.py", "replay_companion/__main__.py",
    "replay_companion/presets/__init__.py", "replay_companion/capture.py",
    "replay_companion/engine.py", "replay_companion/provider.py", "replay_companion/region.py",
    "docs/recording-reliability-integration.md",
    "replay_companion/health.py", "replay_companion/recovery.py", "replay_companion/power.py",
    "replay_companion/storage_monitor.py", "replay_companion/notifications.py",
)

if __name__ == "__main__":
    target = ROOT / "dist/lecture-desk-source.zip"
    target.parent.mkdir(exist_ok=True)
    with ZipFile(target, "w", ZIP_DEFLATED) as archive:
        for name in FILES:
            path = ROOT / name
            if path.resolve() != path:
                raise ValueError(name)
            archive.write(path, "lecture-desk/" + name)
    print(target)
