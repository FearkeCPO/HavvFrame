"""HavvFrame 0.8.0 — Warframe-UI chrome building blocks (round 2, critique Б1 / W2 / W5).

Small, stable API for page / dialog implementers::

    from havvframe.ui import chrome
    chrome.kicker("СЕГОДНЯ")             # QLabel, objectName "kicker" (Exo 10/600/+2.0 GOLD, CAPS)
    chrome.GoldRule()                     # QFrame, h=8: 1 px BORDER_GOLD rule + 5 px GOLD diamond (right)
    chrome.ChamferPanel()                 # QFrame: 8 px cut at top-right & bottom-left, BG_PANEL + 1 px BORDER_GOLD

``kicker`` / ``GoldRule`` / ``ChamferPanel`` take an optional ``parent`` as the first positional
argument after their own params (``kicker(text, parent=None)``, ``GoldRule(parent=None)``,
``ChamferPanel(parent=None)``) and can be dropped straight into a layout.

Notes
-----
* ``GoldRule`` paints itself (no QSS role); it is 8 px high and expands horizontally.
  Add vertical air with ``layout.addSpacing(...)`` / margins, not by styling it.
* ``ChamferPanel`` paints the cut-corner shape itself; its own stylesheet is forced to
  ``background: transparent; border: none`` so the theme never draws a rectangle behind it.
  Do **not** give it objectName ``hero`` / ``rail`` (those are rectangular theme roles);
  children are normal widgets styled by the theme. Add a layout with contentsMargins
  (16–20 px) yourself, exactly like a ``#hero`` / ``#rail`` frame.
* Neither shape uses shadows, glows or soft corners — only flat BG_PANEL + a thin gold line.
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QWidget

from . import theme

#: Cut size (px) of :class:`ChamferPanel` corners and fixed height of :class:`GoldRule`.
CHAMFER = 8
RULE_H = 8
#: Gold diamond at the right end of :class:`GoldRule` (half-diagonal, px → 5 px wide).
DIAMOND_R = 2.5


def kicker(text: str, parent: Optional[QWidget] = None) -> QLabel:
    """Small gold CAPS label that sits above an H1 / dialog title.

    objectName ``kicker`` → Exo 2 10 px / 600 / +2.0, ``GOLD`` (see ``theme.QSS``).
    The text is uppercased here because QSS has no ``text-transform``.
    """
    lab = QLabel(theme.caps(text), parent)
    lab.setObjectName("kicker")
    return lab


def _poly(*pts: tuple[float, float]) -> QPolygonF:
    return QPolygonF([QPointF(x, y) for x, y in pts])


class GoldRule(QFrame):
    """1 px gold hairline across the full width + a small gold diamond at the right end.

    Fixed height 8 px, expanding width. Used under page headers (with ``kicker``) and inside
    panels instead of plain ``QFrame`` separators. Painted in ``paintEvent``; it has no QSS role.
    """

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        color: Optional[str] = None,
        accent: Optional[str] = None,
        diamond: bool = True,
    ) -> None:
        super().__init__(parent)
        self._color = color or theme.BORDER_GOLD
        self._accent = accent or theme.GOLD
        self._diamond = bool(diamond)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFixedHeight(RULE_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        # never let a generic QFrame/ancestor rule paint a plate behind the hairline
        self.setStyleSheet("GoldRule { background: transparent; border: none; }")

    def sizeHint(self) -> QSize:  # noqa: N802 — Qt API
        return QSize(240, RULE_H)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 — Qt API
        return QSize(24, RULE_H)

    def paintEvent(self, event) -> None:  # noqa: N802 — Qt API
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        # a 1 px line on a half-pixel row is crisp (no AA blur)
        y = float(round(h / 2.0)) - 0.5
        pen = QPen(QColor(self._color), 1.0)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        p.setPen(pen)
        p.drawLine(QPointF(0.0, y), QPointF(w, y))
        if self._diamond and w > 16.0:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self._accent))
            cx = w - DIAMOND_R - 1.5
            p.drawPolygon(
                _poly(
                    (cx, y - DIAMOND_R),
                    (cx + DIAMOND_R, y),
                    (cx, y + DIAMOND_R),
                    (cx - DIAMOND_R, y),
                )
            )
        p.end()


class ChamferPanel(QFrame):
    """Gold-framed panel with two cut corners: 8 px at top-right and bottom-left.

    Fill ``BG_PANEL`` + 1 px ``BORDER_GOLD``; no radius, no shadow. Painted by ``paintEvent``
    so the panel is a real polygon (children clip inside the layout, not the shape).
    Put a layout with contentsMargins (16–20 px) inside, e.g.::

        panel = ChamferPanel()
        lay = QVBoxLayout(panel); lay.setContentsMargins(18, 16, 18, 16)
        lay.addWidget(chrome.kicker("СЕГОДНЯ")); lay.addWidget(value)

    Do not set objectName ``hero`` / ``rail`` on it (the theme would paint a rectangle too).
    """

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        chamfer: int = CHAMFER,
        fill: Optional[str] = None,
        border: Optional[str] = None,
        border_width: float = 1.0,
    ) -> None:
        super().__init__(parent)
        self._chamfer = max(0, int(chamfer))
        self._fill = fill or theme.BG_PANEL
        self._border = border or theme.BORDER_GOLD
        self._bw = max(0.0, float(border_width))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        # the theme must NOT paint a rectangular QFrame behind the chamfered polygon
        self.setStyleSheet("ChamferPanel { background: transparent; border: none; }")

    # -- geometry (also handy for tests / layout probes) --------------------------------
    def chamfer(self) -> int:
        return self._chamfer

    def shape_points(self) -> list[tuple[float, float]]:
        """Polygon outline in widget coordinates: square TL/BR, cut TR/BL by ``chamfer`` px."""
        w = float(self.width())
        h = float(self.height())
        c = float(min(self._chamfer, max(0.0, min(w, h) / 2.0)))
        o = 0.5 * self._bw  # keep the 1 px stroke inside the widget rect
        return [
            (o, o),
            (w - c, o),
            (w - o, c),
            (w - o, h - o),
            (c, h - o),
            (o, h - c),
        ]

    def paintEvent(self, event) -> None:  # noqa: N802 — Qt API
        w = float(self.width())
        h = float(self.height())
        if w <= 1.0 or h <= 1.0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pts = self.shape_points()
        if self._bw > 0.0:
            pen = QPen(QColor(self._border), self._bw)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            p.setPen(pen)
            p.setBrush(QColor(self._fill))
            p.drawPolygon(_poly(*pts))
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self._fill))
            p.drawPolygon(_poly(*pts))
        p.end()


__all__ = ["CHAMFER", "DIAMOND_R", "RULE_H", "ChamferPanel", "GoldRule", "kicker"]
