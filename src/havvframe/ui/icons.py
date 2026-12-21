"""Programmatic app/tray icon, 0.8.0 «Warframe UI» line glyphs, avatar and currency helpers.

0.8.0: the 0.7.x «Orokin lily» is gone. ``make_app_icon`` draws a flat geometric mark:
a chamfered blue-graphite plate with a thin gold frame and a gold monogram — an elongated
hexagon around a stylised «H» whose crossbar is a small diamond (plus two diamond pips at
large sizes). No lotus, petals, gradients, glows or rounded corners.

``nav_icon`` draws thin (1.4 px @18) geometric line glyphs for the sidebar:
inventory (2×2 grid), relics (rhombus + core), report/platinum (coin + diamond),
settings (three sliders with square knobs), about (circle + «i»). Colours come from theme.

0.8.0 round 2: ``make_watermark_pixmap(size=160, opacity=0.10)`` returns the same emblem as a
translucent line-only watermark (transparent background, no plate) for empty rails/states.
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF

from . import theme


def _poly(*pts: tuple[float, float]) -> QPolygonF:
    return QPolygonF([QPointF(x, y) for x, y in pts])


def _plate(p: QPainter, s: float, *, small: bool) -> None:
    """Chamfered blue-graphite plate + thin gold frame (full-bleed, 1 px at 16–36 px)."""
    u = s / 64.0
    m = max(0.5, 1.0 * u)
    c = min(s * 0.16, max(1.2, 9.0 * u))
    pts = (
        (m + c, m), (s - m - c, m), (s - m, m + c), (s - m, s - m - c),
        (s - m - c, s - m), (m + c, s - m), (m, s - m - c), (m, m + c),
    )
    p.setBrush(QColor(theme.BG_CARD if small else theme.BG_PANEL))
    pen = QPen(
        QColor(theme.BORDER_GOLD_STRONG if small else theme.BORDER_GOLD),
        max(1.0, float(round(1.4 * u))),
    )
    pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
    p.setPen(pen)
    p.drawPolygon(_poly(*pts))


def _h_monogram(
    p: QPainter,
    s: float,
    *,
    top: float,
    bottom: float,
    pillar: float,
    half: float,
    dy: float,
    color: str = theme.GOLD_BRIGHT,
    bridge: bool = True,
) -> None:
    """Stylised «H»: two pillars + a diamond crossbar joining their inner edges (64-px grid)."""
    u = s / 64.0
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawRect(QRectF((32 - half - pillar / 2) * u, top * u, pillar * u, (bottom - top) * u))
    p.drawRect(QRectF((32 + half - pillar / 2) * u, top * u, pillar * u, (bottom - top) * u))
    if bridge:
        dx = half + pillar / 2 + 0.4
        p.drawPolygon(
            _poly(
                (32 * u, (32 - dy) * u),
                ((32 + dx) * u, 32 * u),
                (32 * u, (32 + dy) * u),
                ((32 - dx) * u, 32 * u),
            )
        )


def _pips(p: QPainter, s: float, *, ys: tuple[float, float], r: float, color: str) -> None:
    """Small solid diamonds above/below the monogram (64-px grid)."""
    u = s / 64.0
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    for y in ys:
        p.drawPolygon(
            _poly(
                (32 * u, (y - r) * u),
                ((32 + r) * u, y * u),
                (32 * u, (y + r) * u),
                ((32 - r) * u, y * u),
            )
        )


_APP_PIXMAP_CACHE: dict[int, QPixmap] = {}


def _app_pixmap(size: int) -> QPixmap:
    """Render the 0.8.0 mark natively at ``size`` px (cached; never rescaled from another size)."""
    size = max(16, int(size))
    cached = _APP_PIXMAP_CACHE.get(size)
    if cached is not None:
        return cached
    s = float(size)
    u = s / 64.0
    small = size < 24
    pm = QPixmap(int(s), int(s))
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    _plate(p, s, small=small)
    if small:
        # at 16–20 px the plate is only ~20 px wide: drop the hexagon/pips, keep a bold H
        # (drawn in device px on a 16-px grid: pillars 2 px, diamond bridge 8.2 px wide)
        k = s / 16.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.GOLD_BRIGHT))
        for cx in (5.4, 10.6):
            p.drawRect(QRectF((cx - 1.0) * k, 4.2 * k, 2.0 * k, 7.6 * k))
        p.drawPolygon(
            _poly((8.0 * k, 5.7 * k), (12.1 * k, 8.0 * k), (8.0 * k, 10.3 * k), (3.9 * k, 8.0 * k))
        )
    else:
        # elongated hexagon frame (GOLD_DIM), 1 px at 24–64, 3 px at 128
        p.setBrush(Qt.BrushStyle.NoBrush)
        hex_pen = QPen(QColor(theme.GOLD_DIM), max(1.0, float(round(1.3 * u))))
        hex_pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        p.setPen(hex_pen)
        rx, top, bot, shoulder = 18.0, 9.0, 55.0, 19.5
        p.drawPolygon(
            _poly(
                (32 * u, top * u), ((32 + rx) * u, shoulder * u), ((32 + rx) * u, (64 - shoulder) * u),
                (32 * u, bot * u), ((32 - rx) * u, (64 - shoulder) * u), ((32 - rx) * u, shoulder * u),
            )
        )
        if size >= 48:
            _pips(p, s, ys=(15.2, 48.8), r=2.3, color=theme.GOLD)
        _h_monogram(
            p, s, top=21.0, bottom=43.0, pillar=3.2, half=6.4, dy=4.6,
            color=theme.GOLD_BRIGHT,
        )
    p.end()
    _APP_PIXMAP_CACHE[size] = pm
    return pm


def make_app_icon(size: int = 64) -> QIcon:
    """0.8.0 geometric mark: chamfered graphite plate, thin gold frame, hexagon + «H»/diamond.

    The returned QIcon carries natively rendered frames for the usual sizes
    (16/24/32/36/48/64/128/256) plus the requested one, so title bar, taskbar and tray
    never rescale a single bitmap (the thin gold lines stay crisp).
    """
    want = max(16, int(size))
    icon = QIcon(_app_pixmap(want))
    for extra in (16, 24, 32, 36, 48, 64, 128, 256):
        if extra != want:
            icon.addPixmap(_app_pixmap(extra))
    return icon


_WATERMARK_CACHE: dict[tuple[int, int], QPixmap] = {}


def make_watermark_pixmap(size: int = 160, opacity: float = 0.10) -> QPixmap:
    """Large translucent line emblem for empty rails / empty states (round 2, critique Б1/W5).

    Same geometry as :func:`make_app_icon` — elongated hexagon + «H» with its diamond crossbar
    + two diamond pips — but on a transparent background and with **no** dark plate, so it sits
    as a watermark behind text. Lines are ``theme.GOLD`` / ``theme.GOLD_BRIGHT``; ``opacity`` is
    0..1 (use 0.06–0.10). Put the pixmap in a QLabel behind the empty-state copy
    (``setAttribute(Qt.WA_TransparentForMouseEvents, True)``).
    """
    s = max(24, int(size))
    op = max(0.0, min(1.0, float(opacity)))
    key = (s, int(round(op * 1000)))
    cached = _WATERMARK_CACHE.get(key)
    if cached is not None:
        return cached
    u = s / 64.0
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setOpacity(op)
    # elongated hexagon frame — identical coordinates to the app mark
    p.setBrush(Qt.BrushStyle.NoBrush)
    hex_pen = QPen(QColor(theme.GOLD), max(1.5, float(round(1.6 * u))))
    hex_pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
    p.setPen(hex_pen)
    rx, top, bot, shoulder = 18.0, 9.0, 55.0, 19.5
    p.drawPolygon(
        _poly(
            (32 * u, top * u), ((32 + rx) * u, shoulder * u), ((32 + rx) * u, (64 - shoulder) * u),
            (32 * u, bot * u), ((32 - rx) * u, (64 - shoulder) * u), ((32 - rx) * u, shoulder * u),
        )
    )
    _pips(p, s, ys=(15.2, 48.8), r=2.3, color=theme.GOLD)
    _h_monogram(
        p, s, top=21.0, bottom=43.0, pillar=3.2, half=6.4, dy=4.6,
        color=theme.GOLD_BRIGHT,
    )
    p.end()
    _WATERMARK_CACHE[key] = pm
    return pm


# --------------------------------------------------------------------------- 0.8.0 sidebar line glyphs
def nav_icon(kind: str, color: Optional[str] = None, size: int = 18) -> QPixmap:
    """Thin geometric line glyphs for the sidebar: inventory / relics / report / settings / about.

    ``color`` defaults to theme.GOLD (pass ``theme.TEXT_DIM`` for inactive, ``theme.GOLD_BRIGHT``
    for active). Stroke ~1.4 px at 18 px; no fonts, no filled blobs except the tiny accent cores.
    """
    color = color or theme.GOLD
    s = max(12, int(size))
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    u = s / 18.0
    pen = QPen(QColor(color), max(1.3, 1.4 * u))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    c = 9.0 * u

    if kind == "inventory":
        # 2×2 grid of square cells — «ячейки инвентаря»
        a, gap = 5.3 * u, 1.6 * u
        x0 = c - gap / 2 - a
        y0 = c - gap / 2 - a
        for iy in (0, 1):
            for ix in (0, 1):
                p.drawRect(QRectF(x0 + ix * (a + gap), y0 + iy * (a + gap), a, a))
    elif kind == "relics":
        # void relic: rhombus frame + filled diamond core
        p.drawPolygon(_poly((c, 1.9 * u), (16.1 * u, c), (c, 16.1 * u), (1.9 * u, c)))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        rr = 2.7 * u
        p.drawPolygon(_poly((c, c - rr), (c + rr, c), (c, c + rr), (c - rr, c)))
        p.setBrush(Qt.BrushStyle.NoBrush)
    elif kind == "report":
        # platinum: coin (circle) with a diamond face and a small core
        p.drawEllipse(QPointF(c, c), 6.7 * u, 6.7 * u)
        rr = 3.4 * u
        p.drawPolygon(_poly((c, c - rr), (c + rr, c), (c, c + rr), (c - rr, c)))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(c, c), 1.05 * u, 1.05 * u)
        p.setBrush(Qt.BrushStyle.NoBrush)
    elif kind == "settings":
        # three sliders with square knobs — «настройки» without a gear/sun
        for y, kx in ((4.3 * u, 11.6 * u), (9.0 * u, 5.8 * u), (13.7 * u, 9.4 * u)):
            p.drawLine(QPointF(2.4 * u, y), QPointF(15.6 * u, y))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(color))
            p.drawRect(QRectF(kx - 1.7 * u, y - 1.7 * u, 3.4 * u, 3.4 * u))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
    elif kind == "about":
        # info: circle + drawn «i» (dot + stem), no font glyph
        p.drawEllipse(QPointF(c, c), 6.7 * u, 6.7 * u)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(c, 5.35 * u), 0.95 * u, 0.95 * u)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawLine(QPointF(c, 8.2 * u), QPointF(c, 12.9 * u))
    else:
        # unknown kind: small diamond so the slot is never blank
        p.drawPolygon(_poly((c, 4.0 * u), (14.0 * u, c), (c, 14.0 * u), (4.0 * u, c)))
    p.end()
    return pm


def avatar_pixmap(letter: str, size: int = 42, online: bool = False) -> QPixmap:
    """Round avatar: cold graphite gradient + initial letter + gold ring (+ green status dot)."""
    from PySide6.QtGui import QFont, QLinearGradient

    s = max(24, int(size))
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    r = QRectF(1.5, 1.5, s - 3.0, s - 3.0)
    grad = QLinearGradient(0, 0, 0, s)
    grad.setColorAt(0.0, QColor(34, 42, 53, 255))
    grad.setColorAt(0.55, QColor(27, 34, 44, 255))
    grad.setColorAt(1.0, QColor(17, 22, 30, 255))
    p.setBrush(grad)
    p.setPen(QPen(QColor(201, 181, 126, 255), max(1.4, s * 0.045)))
    p.drawEllipse(r)
    text = (letter or "?").strip()[:1].upper()
    f = QFont(theme.FONT_BODY)
    f.setPixelSize(max(10, int(round(s * 0.42))))
    f.setWeight(QFont.Weight.DemiBold)
    p.setFont(f)
    p.setPen(QColor(242, 226, 176, 255))
    p.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, text)
    if online:
        d = max(8, int(round(s * 0.28)))
        p.setPen(QPen(QColor(11, 16, 22, 255), max(1.5, s * 0.055)))
        p.setBrush(QColor(143, 195, 156, 255))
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
