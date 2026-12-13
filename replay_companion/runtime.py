"""Runtime path resolution separating read-only app resources from writable user data.

Supports three execution modes cleanly:
  1. Source checkout: resources at repo root, user data at ``<repo>/data``.
  2. Portable Windows EXE (onedir): resources at ``sys._MEIPASS`` (or exe dir),
     user data at ``<exe_dir>/data`` when writable.
  3. Installed Windows EXE (e.g. Program Files / Inno Setup): marker file
     ``installed.marker`` or non-writable exe dir -> user data at
     ``%LOCALAPPDATA%\\LectureDesk\\data`` so upgrades never overwrite user notes or models.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """Directory containing LectureDesk.exe when frozen, or repository root in source mode."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resource_root() -> Path:
    """Directory containing bundled read-only assets (web/, node_modules/, replay_companion/)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return app_dir()
    return Path(__file__).resolve().parents[1]


def _dir_is_writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix=".ld-write-test-", dir=directory, delete=True):
            pass
        return True
    except OSError:
        return False


def is_installed_mode() -> bool:
    """Return True when running as an installed Windows client (prefers %LOCALAPPDATA%)."""
    if not is_frozen():
        return False
    exe_dir = app_dir()
    if (exe_dir / "portable.marker").is_file():
        return False
    if (exe_dir / "installed.marker").is_file():
        return True
    # Check standard Windows Program Files locations
    exe_str = str(exe_dir).casefold()
    for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
        pf = os.environ.get(env_key)
        if pf and exe_str.startswith(str(Path(pf).resolve()).casefold()):
            return True
    return False


def runtime_mode() -> str:
    if not is_frozen():
        return "source"
    return "installed" if is_installed_mode() else "portable"


def default_data_dir() -> Path:
    """Resolve the default writable user data directory safely across source, portable, and installed builds."""
    env_override = os.environ.get("LECTURE_DESK_HOME", "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve()

    if not is_frozen():
        return (app_dir() / "data").resolve()

    local_app = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "LectureDesk" / "data"
    if is_installed_mode():
        return local_app.resolve()

    portable_data = app_dir() / "data"
    if _dir_is_writable(portable_data):
        return portable_data.resolve()
    return local_app.resolve()
