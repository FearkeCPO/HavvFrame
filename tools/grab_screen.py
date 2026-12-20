"""Grab the primary screen to a PNG (dev helper).

Usage: .venv\\Scripts\\python.exe tools\\grab_screen.py out.png
"""
from __future__ import annotations

import sys

from PIL import ImageGrab


def main() -> int:
    out = sys.argv[1] if len(sys.argv) > 1 else "screen.png"
    img = ImageGrab.grab(all_screens=False)
    img.save(out)
    print(f"saved {out} {img.width}x{img.height}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
