"""One-way import of reviewed engine sources. No runtime dependency on the parent."""
import argparse
import difflib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# The standalone engine, capture lifecycle and ASR dependencies now diverge.
FILES = ("replay_companion/__init__.py", "replay_companion/presets/__init__.py")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path, help="upstream Python source directory")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    pending = {}
    for name in FILES:
        dest = ROOT / name
        old = dest.read_text("utf8") if dest.exists() else ""
        new = (args.source / name).read_text("utf8")
        if old != new:
            print("".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), name, name)))
            pending[dest] = new
    if pending and not args.apply:
        raise SystemExit("Review diff before using --apply")
    for dest, data in pending.items():
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(data, encoding="utf8", newline="\n")
