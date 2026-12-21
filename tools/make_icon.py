"""Generate assets/havvframe.ico from the 0.8.0 geometric app mark (``ui.icons.make_app_icon``).

0.7.x drew its own PIL «relic star» here; 0.8.0 uses the single source of truth — the same
QPainter mark that the window/tray/dialogs show (chamfered graphite plate + gold hexagon/«H»).
Every ICO frame is rendered natively at its own size (16/24/32/48/64/128/256) so the thin lines
stay crisp, and stored as PNG-compressed frames (supported since Windows Vista).

Run:  .venv\\Scripts\\python.exe -X utf8 tools\\make_icon.py
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "havvframe.ico"
SIZES = (16, 24, 32, 48, 64, 128, 256)


def _png_frame(size: int) -> bytes:
    """Render the app mark natively at ``size`` px and return PNG bytes."""
    from PySide6.QtCore import QBuffer, QIODevice

    from havvframe.ui.icons import make_app_icon

    pm = make_app_icon(size).pixmap(size, size)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not pm.save(buf, "PNG"):
        raise RuntimeError(f"could not encode PNG frame {size}px")
    data = bytes(buf.data())
    buf.close()
    return data


def build_ico(sizes: tuple[int, ...] = SIZES) -> bytes:
    """Pack PNG frames into an .ico container (ICONDIR + ICONDIRENTRY[] + payloads)."""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv[:1])  # noqa: F841 — keep alive for QPixmap
    frames = [(int(s), _png_frame(int(s))) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(frames))  # reserved, type=1 (icon), count
    offset = 6 + 16 * len(frames)
    entries = bytearray()
    payload = bytearray()
    for size, png in frames:
        dim = 0 if size >= 256 else size  # 0 means 256 in the ICO directory
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
        payload += png
    return bytes(header + entries + payload)


def main() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(ROOT / "src"))
    icon = build_ico()
    OUT.write_bytes(icon)
    print(f"icon saved: {OUT} ({len(icon)} bytes, sizes: {', '.join(map(str, SIZES))})")


if __name__ == "__main__":
    main()
