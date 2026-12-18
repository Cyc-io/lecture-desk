"""Desktop standalone entry point for Lecture Desk (source and PyInstaller frozen EXE)."""
from __future__ import annotations

import sys


def _configure_windows_gui() -> None:
    import ctypes
    import msvcrt
    import os

    # Windowed PyInstaller sets these streams to None, even for redirected CLI output.
    kernel = ctypes.windll.kernel32
    kernel.GetStdHandle.restype = ctypes.c_void_p
    for name, number in (("stdout", -11), ("stderr", -12)):
        if getattr(sys, name) is not None:
            continue
        handle = kernel.GetStdHandle(number)
        if handle and kernel.GetFileType(ctypes.c_void_p(handle)) in (1, 3):
            descriptor = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
            stream = os.fdopen(descriptor, "w", encoding="utf-8", errors="replace", closefd=False)
        else:
            stream = open(os.devnull, "w", encoding="utf-8")
        setattr(sys, name, stream)


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32":
        _configure_windows_gui()
    from replay_companion.__main__ import main as server_main
    return server_main(argv)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
