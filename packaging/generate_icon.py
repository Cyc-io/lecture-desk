"""Generate crisp multi-resolution Lecture Desk brand icon (.ico) and SVG logo."""
from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw

LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">
  <defs>
    <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#1E6B63"/>
      <stop offset="100%" stop-color="#144946"/>
    </linearGradient>
  </defs>
  <rect x="6" y="6" width="116" height="116" rx="28" fill="url(#bg)"/>
  <rect x="26" y="28" width="54" height="72" rx="10" fill="#FAF9F5"/>
  <rect x="36" y="42" width="34" height="6" rx="3" fill="#1E6B63"/>
  <rect x="36" y="56" width="28" height="5" rx="2.5" fill="#7A9A95"/>
  <rect x="36" y="68" width="22" height="5" rx="2.5" fill="#7A9A95"/>
  <circle cx="88" cy="82" r="22" fill="#E8A44C"/>
  <polygon points="82,72 100,82 82,92" fill="#FAF9F5"/>
</svg>
"""


def generate_assets(repo_root: Path) -> tuple[Path, Path]:
    ico_path = repo_root / "packaging" / "assets" / "lecture-desk.ico"
    svg_path = repo_root / "docs" / "assets" / "logo.svg"
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text(LOGO_SVG.strip() + "\n", encoding="utf-8")

    # Render clean 512x512 master raster and downsample for crisp multi-size .ico
    s = 512
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([24, 24, 488, 488], radius=112, fill=(26, 95, 89, 255))
    # Notebook card
    d.rounded_rectangle([104, 112, 320, 400], radius=40, fill=(250, 249, 245, 255))
    d.rounded_rectangle([144, 168, 280, 192], radius=12, fill=(30, 107, 99, 255))
    d.rounded_rectangle([144, 224, 256, 244], radius=10, fill=(122, 154, 149, 255))
    d.rounded_rectangle([144, 272, 232, 292], radius=10, fill=(122, 154, 149, 255))
    # Play badge
    d.ellipse([264, 240, 440, 416], fill=(232, 164, 76, 255))
    d.polygon([(328, 288), (400, 328), (328, 368)], fill=(250, 249, 245, 255))

    im.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return ico_path, svg_path


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    ico, svg = generate_assets(root)
    print(f"Generated {ico} and {svg}")
