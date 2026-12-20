"""Generate assets/havvframe.ico (dark rounded square + golden relic star)."""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "havvframe.ico"


def main() -> None:
    size = 256
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle(
        (8, 8, size - 8, size - 8), radius=58, fill=(14, 18, 26, 255), outline=(200, 170, 105, 255), width=9
    )
    cx = cy = size / 2
    outer, inner = size * 0.30, size * 0.105
    pts = []
    for i in range(8):
        a = math.radians(i * 45 - 90)
        r = outer if i % 2 == 0 else inner
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    d.polygon(pts, fill=(232, 198, 122, 255))
    d.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), fill=(255, 236, 190, 230))
    im.save(OUT, sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)])
    print("icon saved:", OUT)


if __name__ == "__main__":
    main()
