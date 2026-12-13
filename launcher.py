"""Desktop standalone entry point for Lecture Desk (source and PyInstaller frozen EXE)."""
from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    from replay_companion.__main__ import main as server_main
    return server_main(argv)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
