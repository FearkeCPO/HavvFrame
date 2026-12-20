"""Programmatic app/tray icon (no binary assets needed)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF


def make_app_icon(size: int = 64) -> QIcon:
    """Dark rounded square with a golden four-pointed relic star."""
    size = max(16, int(size))
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pad = max(1.0, size * 0.03)
    p.setBrush(QColor(14, 18, 26, 255))
    p.setPen(QPen(QColor(200, 170, 105, 255), max(1.0, size * 0.045)))
    p.drawRoundedRect(pad, pad, size - 2 * pad, size - 2 * pad, size * 0.22, size * 0.22)

    cx = cy = size / 2.0
    outer = size * 0.30
    inner = size * 0.105
    pts: list[QPointF] = []
    for i in range(8):
        ang = math.radians(i * 45 - 90)
        rad = outer if i % 2 == 0 else inner
        pts.append(QPointF(cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(232, 198, 122, 255))
    p.drawPolygon(QPolygonF(pts))
    # small inner highlight
    p.setBrush(QColor(255, 236, 190, 210))
    p.drawEllipse(QPointF(cx, cy), size * 0.035, size * 0.035)
    p.end()
    return QIcon(pm)
