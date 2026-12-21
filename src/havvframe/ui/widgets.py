"""Shared widgets: item block size, rarity price badges, sidebar chips (0.8.0 Warframe UI).

0.8.0: flat / cold / radius 0.  ``SizeSelector`` is a ``#seg`` control (CAPS), rarity
badges use the ``RARITY_*`` tokens (rectangles, no 6 px radius, no warm hand-picked
hex colours), MR pill is a hairline square instead of a gold pill.
"""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import theme

# --------------------------------------------------------------------------- block size
SIZE_MODES: list[tuple[str, str]] = [
    ("small", "Список"),
    ("medium", "Средний"),
    ("large", "Большой"),
]
SIZE_COLUMNS = {"small": 1, "medium": 2, "large": 3}
SIZE_LIMIT = {"small": 250, "medium": 160, "large": 96}
SIZE_ICON = {"small": 30, "medium": 46, "large": 64}
#: Minimum card width per grid mode (px) — used to drop a column on narrow windows.
_CARD_MIN_WIDTH = {"medium": 300, "large": 268}


def columns_for(size: str, viewport_width: int) -> int:
    """How many card columns fit: full (2/3) on a 1200-wide window, fewer on narrow ones.

    0.3.4 fix (ui-review-032): at the 1000×660 minimum window the third column of the
    «Большой» grid was clipped (horizontal scroll is off); drop to 2 (or 1) columns.
    """
    base = int(SIZE_COLUMNS.get(size, 1))
    if base <= 1:
        return base
    try:
        vw = int(viewport_width)
    except (TypeError, ValueError):
        vw = 0
    if vw <= 0:
        return base
    min_w = int(_CARD_MIN_WIDTH.get(size, 250))
    fit = max(1, int((vw + 10) // (min_w + 10)))
    return max(1, min(base, fit))

def normalize_size(value: Any) -> str:
    v = str(value or "").strip().lower()
    return v if v in SIZE_COLUMNS else "small"


class SizeSelector(QWidget):
    """Segmented control «СПИСОК | СРЕДНИЙ | БОЛЬШОЙ» (``#seg``, CAPS, item block size)."""

    changed = Signal(str)

    def __init__(self, current: str = "small", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._value = normalize_size(current)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self._buttons: dict[str, QPushButton] = {}
        for key, label in SIZE_MODES:
            b = QPushButton(theme.caps(label))
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setChecked(key == self._value)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(f"Вид: {label.lower()} — размер строк и плиток")
            b.clicked.connect(lambda _=False, k=key: self.set_value(k, emit=True))
            self._buttons[key] = b
            lay.addWidget(b)

    def value(self) -> str:
        return self._value

    def set_value(self, key: str, *, emit: bool = False) -> None:
        key = normalize_size(key)
        changed = key != self._value
        self._value = key
        for k, b in self._buttons.items():
            b.setChecked(k == key)
        if emit and changed:
            self.changed.emit(key)


# --------------------------------------------------------------------------- user chip (0.3.5)
class UserChip(QFrame):
    """Sidebar profile chip: avatar + nickname + MR pill + credits; click -> popup."""

    clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("userChip")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setToolTip("Профиль: платина, кредиты, дукаты, эндо, прайм-коллекция")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 7, 8, 7)
        lay.setSpacing(9)
        self._custom_avatar: Any = None
        self._avatar = QLabel()
        self._avatar.setFixedSize(38, 38)
        self._avatar.setStyleSheet("background: transparent; border: none;")
        lay.addWidget(self._avatar)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self._name = QLabel("Игрок")
        self._name.setStyleSheet(
            f"color: {theme.TEXT}; font-size: 12.5px; font-weight: 600; background: transparent;"
        )
        texts.addWidget(self._name)
        row = QHBoxLayout()
        row.setSpacing(6)
        self._mr = QLabel("MR —")
        self._mr.setStyleSheet(
            f"color: {theme.GOLD}; background: transparent; border: 1px solid {theme.BORDER};"
            ' border-radius: 0px; padding: 1px 5px; font-family: "Exo 2", "Fira Sans", sans-serif;'
            " font-size: 10px; font-weight: 600; letter-spacing: 0.9px;"
        )
        row.addWidget(self._mr)
        self._sub = QLabel("нет данных")
        self._sub.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 10.5px; background: transparent;")
        row.addWidget(self._sub)
        row.addStretch(1)
        texts.addLayout(row)
        lay.addLayout(texts, 1)
        self.set_player("Игрок", None, "нет данных", online=False)

    def set_player(self, name: str, mr: Optional[int], sub: str, *, online: bool = False) -> None:
        from .icons import avatar_pixmap

        name = (name or "Игрок").strip() or "Игрок"
        self._name.setText(name)
        self._name.setToolTip(name)
        self._mr.setText(f"MR {int(mr)}" if mr else "MR —")
        self._mr.setVisible(bool(mr))
        self._sub.setText(sub or "нет данных")
        if self._custom_avatar is not None:
            self._apply_avatar(self._custom_avatar)
        else:
            self._avatar.setPixmap(avatar_pixmap(name[:1], 38, online=online))

    def _apply_avatar(self, pm: Any) -> None:
        try:
            self._avatar.setPixmap(
                pm.scaled(
                    38,
                    38,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        except Exception:
            pass

    def set_avatar_pixmap(self, pm: Any) -> None:
        """Use the real Warframe glyph (loaded by ui.avatar) instead of the letter."""
        if pm is None or pm.isNull():
            return
        self._custom_avatar = pm
        self._apply_avatar(pm)

    def text(self) -> str:
        return f"{self._name.text()}\n{self._mr.text()} · {self._sub.text()}"

    def mouseReleaseEvent(self, ev: Any) -> None:  # noqa: N802
        try:
            from PySide6.QtCore import QPointF

            pos = ev.position() if hasattr(ev, "position") else QPointF(ev.pos())
            if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(pos.toPoint()):
                self.clicked.emit()
        except Exception:
            pass
        try:
            super().mouseReleaseEvent(ev)
        except Exception:
            pass


class MarketNavCard(QFrame):
    """0.4.2: sidebar «window» for Warframe.Market — its own boxed card.

    Logo + title + account status; a click opens the Warframe.Market page.  It is
    shaped like the profile chip (same card corners, hover border, active state),
    so the Market entry no longer looks like a stray nav row with a wide logo
    icon that shifts its text.
    """

    clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("marketCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setToolTip("Warframe.Market: аккаунт и мои ордера (только чтение)")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(10)
        from .icons import wfm_logo_pixmap

        self._logo = QLabel()
        self._logo.setFixedSize(32, 24)
        self._logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._logo.setStyleSheet("background: transparent; border: none;")
        pm = wfm_logo_pixmap(24)
        if not pm.isNull():
            self._logo.setPixmap(pm)
        lay.addWidget(self._logo)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        self._title = QLabel("Warframe.Market")
        self._title.setStyleSheet(
            f"color: {theme.TEXT}; font-size: 12.5px; font-weight: 600; background: transparent;"
        )
        texts.addWidget(self._title)
        self._status = QLabel("Вход не выполнен")
        self._status.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: 10.5px; background: transparent;"
        )
        texts.addWidget(self._status)
        lay.addLayout(texts, 1)
        for lab in (self._logo, self._title, self._status):
            try:
                lab.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            except Exception:
                pass

    def set_account_state(self, logged_in: bool, name: str = "", orders: int = 0) -> None:
        """Subtitle: «Вход не выполнен» / «Вход: Tenno».

        The order count is NOT put into the subtitle: a 204 px sidebar card clips
        «Вход: Tenno · ордеров на продажу: 7» — the full text (with the count) is in
        the tooltip instead.  0.8.0 r2 (UX B5): user-facing wording, no «sell-ордера».
        """
        if logged_in:
            who = (name or "аккаунт").strip() or "аккаунт"
            text = f"Вход: {who}"
            self._status.setText(text)
            self._status.setStyleSheet(
                f"color: {theme.GREEN}; font-size: 10.5px; background: transparent;"
            )
            self.setToolTip(
                f"Warframe.Market: вход выполнен ({who}) · ордеров на продажу: {int(orders or 0)}"
            )
        else:
            self._status.setText("Вход не выполнен")
            self._status.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: 10.5px; background: transparent;"
            )
            self.setToolTip("Warframe.Market: вход в аккаунт и мои ордера (только чтение)")

    def mouseReleaseEvent(self, ev: Any) -> None:  # noqa: N802
        try:
            from PySide6.QtCore import QPointF

            pos = ev.position() if hasattr(ev, "position") else QPointF(ev.pos())
            if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(pos.toPoint()):
                self.clicked.emit()
        except Exception:
            pass
        try:
            super().mouseReleaseEvent(ev)
        except Exception:
            pass


# --------------------------------------------------------------------------- relic price badges
_COLORS = {
    "gold": {
        "fg": theme.RARITY_GOLD,
        "bg": theme.RARITY_GOLD_BG,
        "border": theme.RARITY_GOLD_BORDER,
    },
    "silver": {
        "fg": theme.RARITY_SILVER,
        "bg": theme.RARITY_SILVER_BG,
        "border": theme.RARITY_SILVER_BORDER,
    },
    "bronze": {
        "fg": theme.RARITY_BRONZE,
        "bg": theme.RARITY_BRONZE_BG,
        "border": theme.RARITY_BRONZE_BORDER,
    },
    "avg": {"fg": theme.TEXT_DIM, "bg": "transparent", "border": "transparent"},
}
# Non-colour cue for the three metals (also distinguishes gold/bronze for CVD).
_GLYPHS = {"gold": "●", "silver": "◆", "bronze": "▲"}
_TIPS = {
    "gold": "Золото — самая дорогая редкая (Rare) награда реликвии",
    "silver": "Серебро — самая дорогая необычная (Uncommon) награда реликвии",
    "bronze": "Бронза — самая дорогая обычная (Common) награда реликвии",
    "avg": "≈ Среднее — средняя цена наград реликвии по известным ценам",
}
_FULL_WIDTHS = {"gold": 62, "silver": 62, "bronze": 62, "avg": 68}
_COMPACT_WIDTHS = {"gold": 54, "silver": 54, "bronze": 54, "avg": 62}
_GLYPH_CACHE: dict[tuple[str, int], Any] = {}


def rarity_glyph_pixmap(kind: str, px: int = 10) -> Any:
    """0.4.10: drawn rarity glyph (● gold / ◆ silver / ▲ bronze) — the same optical size.

    The old Unicode glyphs came from the UI font: different sizes and baselines, so
    the badges (and the legend) looked crooked.  Now all three are drawn on one
    ``px × px`` pixmap with the same bounding box & centre.
    """
    key = (str(kind), int(px))
    cached = _GLYPH_CACHE.get(key)
    if cached is not None:
        return cached
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QPainter, QPixmap, QPolygonF

    pm = QPixmap(int(px), int(px))
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        colour = QColor(_COLORS.get(kind, {}).get("fg") or theme.TEXT)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour)
        s = float(px)
        c = s / 2.0
        if kind == "gold":
            r = s * 0.34
            painter.drawEllipse(QPointF(c, c), r, r)
        elif kind == "silver":
            r = s * 0.46
            painter.drawPolygon(
                QPolygonF(
                    [QPointF(c, c - r), QPointF(c + r, c), QPointF(c, c + r), QPointF(c - r, c)]
                )
            )
        elif kind == "bronze":
            h = s * 0.78
            w = s * 0.92
            painter.drawPolygon(
                QPolygonF(
                    [QPointF(c, c - h / 2), QPointF(c + w / 2, c + h / 2), QPointF(c - w / 2, c + h / 2)]
                )
            )
    finally:
        painter.end()
    _GLYPH_CACHE[key] = pm
    return pm


def _plat_label(px: int = 11) -> QLabel:
    """0.4.10: small platinum icon label (the currency marker — no «пл.» text)."""
    lab = QLabel()
    try:
        from .icons import currency_pixmap

        pm = currency_pixmap("platinum", int(px))
        if pm is not None and not pm.isNull():
            lab.setPixmap(pm)
    except Exception:  # noqa: BLE001
        pass
    lab.setFixedSize(13, 13)
    lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lab.setStyleSheet("background: transparent; border: none;")
    lab.setToolTip("Платина")
    return lab


class _PriceBadge(QFrame):
    """One price badge (0.4.10): drawn rarity glyph + number + platinum icon."""

    def __init__(self, kind: str, width: int, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._kind = str(kind)
        # NB: setObjectName — the stylesheet below MUST be scoped to #priceBadge:
        # QLabel is a QFrame subclass, so a bare «QFrame { border… }» rule drew a
        # border around the number label too (0.4.10 bug, fixed in 0.4.11).
        self.setObjectName("priceBadge")
        self.setFixedHeight(24)
        self.setFixedWidth(int(width))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        lay.addStretch(1)
        self._glyph: Optional[QLabel] = None
        if self._kind in _GLYPHS:
            g = QLabel()
            g.setFixedSize(16, 16)
            g.setAlignment(Qt.AlignmentFlag.AlignCenter)
            g.setPixmap(rarity_glyph_pixmap(self._kind, 14))  # 0.4.11: bigger glyph
            g.setStyleSheet("background: transparent; border: none;")
            self._glyph = g
            lay.addWidget(g)
        self._num = QLabel("—")
        self._num.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # 0.8.0: tabular digits (Fira 600); colour comes from the tone stylesheet below.
        try:
            self._num.setFont(theme.tabular_font(12.5, 600))
        except Exception:  # noqa: BLE001
            pass
        lay.addWidget(self._num)
        self._plat: Optional[QLabel] = None
        if self._kind == "avg":
            # 0.4.11: the platinum icon stays only after «≈» (the metal badges are
            # platinum prices by definition; the legend says so too).
            self._plat = _plat_label(12)
            lay.addWidget(self._plat)
        lay.addStretch(1)
        self._empty = True
        self._paint()

    def text(self) -> str:
        return self._num.text()

    def set_price(self, val: Any) -> None:
        if val is None:
            self._empty = True
            self._num.setText("—")
        else:
            self._empty = False
            if self._kind == "avg":
                self._num.setText(f"≈ {float(val):.1f}".replace(".", ","))
            else:
                self._num.setText(str(int(val)))
        self._paint()

    def _paint(self) -> None:
        st = _COLORS.get(self._kind, _COLORS["avg"])
        if self._empty:
            self.setStyleSheet(
                "QFrame#priceBadge { background: transparent; border: 1px solid transparent; border-radius: 0px; } "
                f"QFrame#priceBadge QLabel {{ color: {theme.TEXT_MUTED}; background: transparent; }}"
            )
        else:
            self.setStyleSheet(
                f"QFrame#priceBadge {{ background: {st['bg']}; border: 1px solid {st['border']}; border-radius: 0px; }} "
                f"QFrame#priceBadge QLabel {{ color: {st['fg']}; background: transparent; }}"
            )
        for w in (self._glyph, self._plat):
            if w is not None:
                try:
                    w.setVisible(not self._empty)
                except Exception:  # noqa: BLE001
                    pass


class PriceBadges(QWidget):
    """Gold/silver/bronze (max reward price by rarity) + average price badges.

    0.4.10: a badge is a drawn rarity glyph (same 10 px optical size for all three) +
    the number + a platinum icon; ``texts()`` returns just the numbers.
    """

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        compact: bool = False,
        widths: Optional[dict[str, int]] = None,
    ) -> None:
        super().__init__(parent)
        w = widths or (_COMPACT_WIDTHS if compact else _FULL_WIDTHS)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self._badges: dict[str, _PriceBadge] = {}
        for key in ("gold", "silver", "bronze", "avg"):
            b = _PriceBadge(key, int(w.get(key, 62)))
            b.setToolTip(_TIPS[key])
            self._badges[key] = b
            lay.addWidget(b)

    def set_prices(self, pm: dict[str, Any]) -> None:
        for key, badge in self._badges.items():
            badge.set_price(pm.get(key))

    def texts(self) -> dict[str, str]:
        return {k: b.text() for k, b in self._badges.items()}


def price_headers(compact: bool = False) -> QWidget:
    """Column captions aligned with :class:`PriceBadges` (CAPS, RARITY_* colours, 0.8.0)."""
    w = _COMPACT_WIDTHS if compact else _FULL_WIDTHS
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    for key, text in (("gold", "золото"), ("silver", "серебро"), ("bronze", "бронза"), ("avg", "среднее")):
        lab = QLabel(theme.caps(text))
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lab.setFixedWidth(int(w.get(key, 62)))
        col = _COLORS[key]["fg"] if key != "avg" else theme.TEXT_MUTED
        lab.setStyleSheet(
            f"color: {col}; font-family: {theme.STACK_CAPS}; font-size: 10.5px; font-weight: 600;"
            " letter-spacing: 1.1px; background: transparent;"
        )
        lab.setToolTip(_TIPS[key])
        lay.addWidget(lab)
    return box


class PriceLegend(QWidget):
    """0.4.10: legend built from drawn rarity glyphs + platinum icon (no glyph soup)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        def _muted(text: str) -> QLabel:
            lab = QLabel(text)
            lab.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 11.5px; background: transparent;")
            return lab

        lay.addWidget(_muted("Цены наград:"))
        lay.addSpacing(4)
        for key, word in (("gold", "золото"), ("silver", "серебро"), ("bronze", "бронза")):
            g = QLabel()
            g.setFixedSize(14, 14)
            g.setAlignment(Qt.AlignmentFlag.AlignCenter)
            g.setPixmap(rarity_glyph_pixmap(key, 12))
            g.setStyleSheet("background: transparent; border: none;")
            lay.addWidget(g)
            w = QLabel(word)
            w.setStyleSheet(f"color: {_COLORS[key]['fg']}; font-size: 11.5px; background: transparent;")
            lay.addWidget(w)
            lay.addSpacing(4)
        lay.addWidget(_muted("— макс. по редкости"))
        lay.addSpacing(4)
        lay.addWidget(_muted("·"))
        lay.addSpacing(4)
        lay.addWidget(_muted("≈ среднее"))
        lay.addWidget(_plat_label(12))  # 0.4.11: platinum icon only after «≈»
        lay.addStretch(1)


def price_legend() -> QWidget:
    """One-line legend for the relic price badges (0.4.10: drawn glyphs + platinum icon)."""
    return PriceLegend()


class SelectableFrame(QFrame):
    """0.4.6: a clickable inventory row/card (click toggles the sell selection)."""

    clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def mouseReleaseEvent(self, ev: Any) -> None:  # noqa: N802
        try:
            from PySide6.QtCore import QPointF

            pos = ev.position() if hasattr(ev, "position") else QPointF(ev.pos())
            if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(pos.toPoint()):
                self.clicked.emit()
        except Exception:
            pass
        try:
            super().mouseReleaseEvent(ev)
        except Exception:
            pass
