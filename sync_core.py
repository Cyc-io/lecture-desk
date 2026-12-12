"""One-way import of reviewed engine sources. No runtime dependency on the parent."""
import argparse
import difflib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILES = ("requirements.txt", "replay_companion/__init__.py", "replay_companion/capture.py",
         "replay_companion/engine.py", "replay_companion/presets/__init__.py")


def adapt(name, text):
    if name == "requirements.txt":
        return text.rstrip() + "\nav>=18,<19\n"
    text = text.replace("微信视频区", "录制区域")
    if name.endswith("engine.py"):
        # The browser exports rendered HTML. Keep endpoint selection outside the engine.
        text = text.split("    def export(")[0].rstrip() + "\n"
        for before, after in [
            ("import html\n", ""),
            ("root: Path, key: str", "root: Path, settings"),
            ("self.root, self.key = root, key", "self.root, self.settings = root, settings"),
            ("vlModel=None, relay=None", "vlModel=None"),
            ("create_provider(self.key, relay=relay) if relay else create_provider(self.key)",
             "create_provider(self.settings)"),
        ]:
            if text.count(before) != 1:
                raise ValueError(f"Review upstream changes in {name}")
            text = text.replace(before, after)
    return text


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path, help="upstream Python source directory")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    pending = {}
    for name in FILES:
        dest = ROOT / name
        old = dest.read_text("utf8") if dest.exists() else ""
        new = adapt(name, (args.source / name).read_text("utf8"))
        if old != new:
            print("".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), name, name)))
            pending[dest] = new
    if pending and not args.apply:
        raise SystemExit("Review diff before using --apply")
    for dest, data in pending.items():
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(data, encoding="utf8", newline="\n")
