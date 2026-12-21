"""Programmatic app/tray icon (no binary assets needed)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF


def make_app_icon(size: int = 64) -> QIcon:
    """0.7.0 «Орокинская лилия»: обсидиан, двойная золотая филигрань, лотос с самоцветом."""
    from PySide6.QtGui import QLinearGradient

    size = max(16, int(size))
    s = float(size)
    pm = QPixmap(int(s), int(s))
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pad = max(1.0, s * 0.03)
    grad = QLinearGradient(0, 0, 0, s)
    grad.setColorAt(0.0, QColor(42, 34, 24))
    grad.setColorAt(0.55, QColor(24, 20, 14))
    grad.setColorAt(1.0, QColor(13, 11, 9))
    p.setBrush(grad)
    p.setPen(QPen(QColor(143, 116, 64), max(1.0, s * 0.035)))
    rad = s * 0.21
    p.drawRoundedRect(pad, pad, s - 2 * pad, s - 2 * pad, rad, rad)
    inset = s * 0.095
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(217, 179, 106, 110), max(1.0, s * 0.02)))
    p.drawRoundedRect(inset, inset, s - 2 * inset, s - 2 * inset, rad * 0.68, rad * 0.68)

    cx = cy = s / 2.0

    def petal(px: float, py: float, rx: float, ry: float, rot: float, base: str) -> None:
        p.save()
        p.translate(px, py)
        p.rotate(rot)
        g = QLinearGradient(0, -ry, 0, ry)
        c = QColor(base)
        g.setColorAt(0.0, c.lighter(125))
        g.setColorAt(1.0, c)
        p.setBrush(g)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(-rx, -ry, 2 * rx, 2 * ry))
        p.restore()

    # нижние лепестки (в тени), боковые, центральный — «лилия»
    petal(cx - s * 0.085, cy + s * 0.145, s * 0.040, s * 0.105, 152, "#7a6234")
    petal(cx + s * 0.085, cy + s * 0.145, s * 0.040, s * 0.105, -152, "#7a6234")
    petal(cx - s * 0.205, cy + s * 0.055, s * 0.042, s * 0.135, 60, "#8a7038")
    petal(cx + s * 0.205, cy + s * 0.055, s * 0.042, s * 0.135, -60, "#8a7038")
    petal(cx - s * 0.102, cy + s * 0.020, s * 0.054, s * 0.185, 34, "#d9b36a")
    petal(cx + s * 0.102, cy + s * 0.020, s * 0.054, s * 0.185, -34, "#d9b36a")
    petal(cx, cy - s * 0.030, s * 0.060, s * 0.215, 0, "#f5dda2")
    # самоцвет в центре
    p.setPen(QPen(QColor(143, 116, 64), max(0.8, s * 0.018)))
    p.setBrush(QColor(20, 16, 11))
    p.drawEllipse(QPointF(cx, cy + s * 0.050), s * 0.048, s * 0.048)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(245, 221, 162))
    p.drawEllipse(QPointF(cx, cy + s * 0.050), s * 0.019, s * 0.019)
    # верхний финиал: малый ромб
    p.setBrush(QColor(245, 221, 162))
    p.setPen(Qt.PenStyle.NoPen)
    d = s * 0.034
    ty = cy - s * 0.365
    p.drawPolygon(
        QPolygonF(
            [
                QPointF(cx, ty - d * 1.5),
                QPointF(cx + d, ty),
                QPointF(cx, ty + d * 1.5),
                QPointF(cx - d, ty),
            ]
        )
    )
    # нижняя черта-акцент
    p.setPen(QPen(QColor(143, 116, 64), max(0.8, s * 0.016)))
    p.drawLine(QPointF(cx - s * 0.10, cy + s * 0.345), QPointF(cx + s * 0.10, cy + s * 0.345))
    p.end()
    return QIcon(pm)


# --------------------------------------------------------------------------- 0.7.0 Orokin line glyphs
def _diamond(p: QPainter, cx: float, cy: float, r: float, *, filled: bool, color: str) -> None:
    """Ромб (орокинский ромб) — общий элемент навигационных глифов."""
    pts = [
        QPointF(cx, cy - r),
        QPointF(cx + r, cy),
        QPointF(cx, cy + r),
        QPointF(cx - r, cy),
    ]
    if filled:
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
    p.drawPolygon(QPolygonF(pts))
    if filled:
        p.setBrush(Qt.BrushStyle.NoBrush)


def nav_icon(kind: str, color: str = "#c9b88f", size: int = 18) -> QPixmap:
    """0.7.0: орокинские line-глифы сайдбара (inventory / relics / report / settings / about)."""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QFont

    s = max(12, int(size))
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color), max(1.25, s * 0.075))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    u = s / 18.0
    c = QPointF(9 * u, 9 * u)
    if kind == "inventory":
        # «сокровищница»: 2×2 орокинских ромба
        rr = 2.45 * u
        for x, y in ((5.9, 5.9), (12.1, 5.9), (5.9, 12.1), (12.1, 12.1)):
            _diamond(p, x * u, y * u, rr, filled=False, color=color)
    elif kind == "relics":
        _diamond(p, c.x(), c.y(), 7.1 * u, filled=False, color=color)
        _diamond(p, c.x(), c.y(), 2.9 * u, filled=False, color=color)
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(c, 1.25 * u, 1.25 * u)
    elif kind == "report":
        # платина: монета с ромбом-самоцветом и лучами
        p.drawEllipse(c, 6.9 * u, 6.9 * u)
        _diamond(p, c.x(), c.y(), 3.3 * u, filled=False, color=color)
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(c, 1.0 * u, 1.0 * u)
        for ang in (0, 90, 180, 270):
            a = math.radians(ang)
            p.drawLine(
                QPointF(c.x() + 6.9 * u * math.cos(a), c.y() + 6.9 * u * math.sin(a)),
                QPointF(c.x() + 8.6 * u * math.cos(a), c.y() + 8.6 * u * math.sin(a)),
            )
    elif kind == "settings":
        # орокинское солнце: кольцо + чередующиеся лучи
        p.drawEllipse(c, 3.2 * u, 3.2 * u)
        p.drawEllipse(c, 1.05 * u, 1.05 * u)
        for i in range(8):
            ang = math.radians(i * 45)
            r1 = 5.4 * u
            r2 = (7.9 if i % 2 == 0 else 6.9) * u
            p.drawLine(
                QPointF(c.x() + r1 * math.cos(ang), c.y() + r1 * math.sin(ang)),
                QPointF(c.x() + r2 * math.cos(ang), c.y() + r2 * math.sin(ang)),
            )
    elif kind == "about":
        p.drawEllipse(c, 7.0 * u, 7.0 * u)
        f = QFont("Oranienbaum", int(round(10.0 * u)))
        f.setBold(True)
        p.setFont(f)
        p.setPen(QPen(QColor(color)))
        p.drawText(QRectF(0, -0.4 * u, 18 * u, 18 * u), Qt.AlignmentFlag.AlignCenter, "i")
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
