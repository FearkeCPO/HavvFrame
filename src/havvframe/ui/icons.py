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


# --------------------------------------------------------------------------- 0.3.5 user UI
def nav_icon(kind: str, color: str = "#c9b88f", size: int = 18) -> QPixmap:
    """Small line-art sidebar icons (inventory / relics / settings / about)."""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QFont

    s = max(12, int(size))
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color), max(1.3, s * 0.09))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    u = s / 18.0
    if kind == "inventory":
        for x, y in ((2.5, 2.5), (10.0, 2.5), (2.5, 10.0), (10.0, 10.0)):
            p.drawRoundedRect(QRectF(x * u, y * u, 5.5 * u, 5.5 * u), 1.6 * u, 1.6 * u)
    elif kind == "relics":
        pts = [QPointF(9 * u, 1.5 * u), QPointF(16.5 * u, 9 * u), QPointF(9 * u, 16.5 * u), QPointF(1.5 * u, 9 * u)]
        p.drawPolygon(QPolygonF(pts))
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(9 * u, 9 * u), 1.9 * u, 1.9 * u)
    elif kind == "settings":
        p.drawEllipse(QPointF(9 * u, 9 * u), 4.2 * u, 4.2 * u)
        p.drawEllipse(QPointF(9 * u, 9 * u), 1.5 * u, 1.5 * u)
        for i in range(8):
            ang = math.radians(i * 45)
            x1 = 9 * u + 5.6 * u * math.cos(ang)
            y1 = 9 * u + 5.6 * u * math.sin(ang)
            x2 = 9 * u + 7.6 * u * math.cos(ang)
            y2 = 9 * u + 7.6 * u * math.sin(ang)
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    elif kind == "report":
        # 0.6.6: столбики — «Отчётность».
        for x, h in ((3.4, 4.6), (8.4, 8.4), (13.4, 12.2)):
            p.drawLine(QPointF(x * u, 15.6 * u), QPointF(x * u, (15.6 - h) * u))
        p.drawLine(QPointF(2.0 * u, 16.2 * u), QPointF(16.0 * u, 16.2 * u))
    elif kind == "about":
        p.drawEllipse(QPointF(9 * u, 9 * u), 7.0 * u, 7.0 * u)
        f = QFont("Segoe UI", int(round(8.5 * u)))
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(0, 0, 18 * u, 18 * u), Qt.AlignmentFlag.AlignCenter, "i")
    p.end()
    return pm


def avatar_pixmap(letter: str, size: int = 42, online: bool = False) -> QPixmap:
    """Round avatar: gradient + initial letter + gold ring (+ green status dot)."""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QFont, QFontMetricsF, QLinearGradient

    s = max(24, int(size))
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    r = QRectF(1.5, 1.5, s - 3.0, s - 3.0)
    grad = QLinearGradient(0, 0, 0, s)
    grad.setColorAt(0.0, QColor(72, 58, 32, 255))
    grad.setColorAt(0.55, QColor(38, 46, 62, 255))
    grad.setColorAt(1.0, QColor(26, 32, 46, 255))
    p.setBrush(grad)
    p.setPen(QPen(QColor(200, 170, 105, 255), max(1.4, s * 0.045)))
    p.drawEllipse(r)
    text = (letter or "?").strip()[:1].upper()
    f = QFont("Segoe UI", int(round(s * 0.42)))
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor(246, 220, 160, 255))
    p.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, text)
    if online:
        d = max(8, int(round(s * 0.28)))
        p.setPen(QPen(QColor(11, 15, 22, 255), max(1.5, s * 0.055)))
        p.setBrush(QColor(143, 214, 164, 255))
        p.drawEllipse(QRectF(s - d - 0.5, s - d - 0.5, d, d))
    p.end()
    return pm


_CURRENCY_CACHE: dict[tuple[str, int], "QPixmap"] = {}


def currency_pixmap(name: str, size: int = 28) -> "QPixmap":
    """Original Warframe currency icon (Platinum/Credits/Ducats/Endo) from assets/ui/currency."""
    key = (str(name), int(size))
    cached = _CURRENCY_CACHE.get(key)
    if cached is not None:
        return cached
    pm = QPixmap()
    try:
        from ..core.paths import assets_dir

        path = assets_dir() / "ui" / "currency" / f"{name}.png"
        if path.is_file():
            raw = QPixmap(str(path))
            if not raw.isNull():
                pm = raw.scaled(
                    int(size),
                    int(size),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
    except Exception:
        pm = QPixmap()
    _CURRENCY_CACHE[key] = pm
    return pm


_WFM_LOGO_CACHE: dict[tuple[int, bool], "QPixmap"] = {}


def wfm_logo_pixmap(height: int = 22, *, dim: bool = False) -> "QPixmap":
    """Warframe.Market logo mark (assets/ui/wfm_logo.png) scaled to ``height`` px.

    0.4.1: marks items listed on Warframe.Market (inventory highlight, sidebar
    entry, «Мои ордера» button).  ``dim=True`` — faded variant for an inactive
    sidebar item.
    """
    key = (int(height), bool(dim))
    cached = _WFM_LOGO_CACHE.get(key)
    if cached is not None:
        return cached
    pm = QPixmap()
    try:
        from ..core.paths import assets_dir

        path = assets_dir() / "ui" / "wfm_logo.png"
        if path.is_file():
            raw = QPixmap(str(path))
            if not raw.isNull():
                pm = raw.scaledToHeight(int(height), Qt.TransformationMode.SmoothTransformation)
                if dim and not pm.isNull():
                    faded = QPixmap(pm.size())
                    faded.fill(Qt.GlobalColor.transparent)
                    painter = QPainter(faded)
                    painter.setOpacity(0.55)
                    painter.drawPixmap(0, 0, pm)
                    painter.end()
                    pm = faded
    except Exception:
        pm = QPixmap()
    _WFM_LOGO_CACHE[key] = pm
    return pm
