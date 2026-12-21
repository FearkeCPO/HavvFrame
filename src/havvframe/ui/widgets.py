"""Shared widgets for the 0.3.2 user UI: item block size + relic price badges."""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import theme

# --------------------------------------------------------------------------- block size
SIZE_MODES: list[tuple[str, str]] = [
    ("small", "Маленький"),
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
    """Segmented control «Маленький | Средний | Большой» (item block size)."""

    changed = Signal(str)

    def __init__(self, current: str = "small", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._value = normalize_size(current)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self._buttons: dict[str, QPushButton] = {}
        for key, label in SIZE_MODES:
            b = QPushButton(label)
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setChecked(key == self._value)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(f"Размер блоков: {label.lower()}")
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
            f"color: {theme.TEXT}; font-size: 13.5px; font-weight: 700; background: transparent;"
        )
        texts.addWidget(self._name)
        row = QHBoxLayout()
        row.setSpacing(6)
        self._mr = QLabel("MR —")
        self._mr.setStyleSheet(
            f"color: {theme.GOLD_BRIGHT}; background: {theme.BG_ACTIVE}; border-radius: 7px;"
            " padding: 1px 6px; font-size: 10px; font-weight: 700;"
        )
        row.addWidget(self._mr)
        self._sub = QLabel("нет данных")
        self._sub.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 10.5px; background: transparent;")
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
            f"color: {theme.TEXT}; font-size: 13px; font-weight: 700; background: transparent;"
        )
        texts.addWidget(self._title)
        self._status = QLabel("Вход не выполнен")
        self._status.setStyleSheet(
            f"color: {theme.TEXT_DIM}; font-size: 10.5px; background: transparent;"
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
        «Вход: Tenno · ордеров: 7» — the full text (with the count) is in the
        tooltip instead.
        """
        if logged_in:
            who = (name or "аккаунт").strip() or "аккаунт"
            text = f"Вход: {who}"
            self._status.setText(text)
            self._status.setStyleSheet(
                f"color: {theme.GREEN}; font-size: 10.5px; background: transparent;"
            )
            self.setToolTip(
                f"Warframe.Market: вход выполнен ({who}) · мои sell-ордера: {int(orders or 0)}"
            )
        else:
            self._status.setText("Вход не выполнен")
            self._status.setStyleSheet(
                f"color: {theme.TEXT_DIM}; font-size: 10.5px; background: transparent;"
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
    "gold": {"fg": "#f8dd96", "bg": "#3b2e12", "border": "#a0813b"},
    "silver": {"fg": "#e4ebf6", "bg": "#223141", "border": "#74879f"},
    "bronze": {"fg": "#efb07d", "bg": "#382217", "border": "#a36138"},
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
_FULL_WIDTHS = {"gold": 58, "silver": 58, "bronze": 58, "avg": 64}
_COMPACT_WIDTHS = {"gold": 52, "silver": 52, "bronze": 52, "avg": 58}


def _label_style(key: str, empty: bool = False) -> str:
    st = _COLORS[key]
    base = "border-radius: 6px; font-size: 13px; font-weight: 600; padding: 0px 2px;"
    if empty:
        return f"color: {theme.TEXT_MUTED}; background: transparent; border: 1px solid transparent; {base}"
    return f"color: {st['fg']}; background: {st['bg']}; border: 1px solid {st['border']}; {base}"


class PriceBadges(QWidget):
    """Gold/silver/bronze (max reward price by rarity) + average price badges."""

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
        self._labels: dict[str, QLabel] = {}
        for key in ("gold", "silver", "bronze", "avg"):
            lab = QLabel("—")
            lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lab.setFixedHeight(24)
            lab.setFixedWidth(int(w.get(key, 62)))
            lab.setStyleSheet(_label_style(key, empty=True))
            lab.setToolTip(_TIPS[key])
            self._labels[key] = lab
            lay.addWidget(lab)

    def set_prices(self, pm: dict[str, Any]) -> None:
        for key, lab in self._labels.items():
            val = pm.get(key)
            if val is None:
                lab.setText("—")
                lab.setStyleSheet(_label_style(key, empty=True))
            elif key == "avg":
                lab.setText(f"≈ {val:.1f}".replace(".", ","))
                lab.setStyleSheet(_label_style(key))
            else:
                lab.setText(f"{_GLYPHS[key]} {int(val)}")
                lab.setStyleSheet(_label_style(key))

    def texts(self) -> dict[str, str]:
        return {k: v.text() for k, v in self._labels.items()}


def price_headers(compact: bool = False) -> QWidget:
    """Column captions aligned with :class:`PriceBadges` (for the list view)."""
    w = _COMPACT_WIDTHS if compact else _FULL_WIDTHS
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    for key, text in (("gold", "золото"), ("silver", "серебро"), ("bronze", "бронза"), ("avg", "среднее")):
        lab = QLabel(text)
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lab.setFixedWidth(int(w.get(key, 62)))
        col = _COLORS[key]["fg"] if key != "avg" else theme.TEXT_MUTED
        lab.setStyleSheet(f"color: {col}; font-size: 12px; font-weight: 600;")
        lab.setToolTip(_TIPS[key])
        lay.addWidget(lab)
    return box


def price_legend() -> QLabel:
    """One-line legend: what the coloured dots / ≈ mean (shown above relic lists)."""
    lab = QLabel(
        f'<span style="color: #808ca0">Цены наград:</span>&nbsp;&nbsp;'
        f'<span style="color: #f8dd96">● золото</span>&nbsp;&nbsp;'
        f'<span style="color: #e4ebf6">◆ серебро</span>&nbsp;&nbsp;'
        f'<span style="color: #efb07d">▲ бронза</span>'
        f'<span style="color: #808ca0"> — макс. по редкости</span>&nbsp;&nbsp;·&nbsp;&nbsp;'
        f'<span style="color: {theme.TEXT_DIM}">≈ среднее</span>'
    )
    lab.setTextFormat(Qt.TextFormat.RichText)
    lab.setObjectName("muted")
    lab.setStyleSheet("font-size: 11.5px;")
    return lab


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
