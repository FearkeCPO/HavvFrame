"""Shared widgets for the 0.3.2 user UI: item block size + relic price badges."""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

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


# --------------------------------------------------------------------------- relic price badges
_COLORS = {
    "gold": {"fg": "#f6d996", "bg": "#3a2f17", "border": "#7a6333"},
    "silver": {"fg": "#dfe6f2", "bg": "#26303f", "border": "#5a6a80"},
    "bronze": {"fg": "#e3a878", "bg": "#33251a", "border": "#7c5333"},
    "avg": {"fg": theme.TEXT_DIM, "bg": "transparent", "border": "transparent"},
}
_TIPS = {
    "gold": "Золото — самая дорогая редкая (Rare) награда реликвии",
    "silver": "Серебро — самая дорогая необычная (Uncommon) награда реликвии",
    "bronze": "Бронза — самая дорогая обычная (Common) награда реликвии",
    "avg": "≈ Среднее — средняя цена наград реликвии по известным ценам",
}
_FULL_WIDTHS = {"gold": 62, "silver": 62, "bronze": 62, "avg": 70}
_COMPACT_WIDTHS = {"gold": 52, "silver": 52, "bronze": 52, "avg": 58}


def _label_style(key: str, empty: bool = False) -> str:
    st = _COLORS[key]
    base = "border-radius: 6px; font-size: 12px; padding: 0px 2px;"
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
            lab.setFixedHeight(22)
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
                lab.setText(f"● {int(val)}")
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
        lab.setStyleSheet(f"color: {col}; font-size: 10.5px;")
        lab.setToolTip(_TIPS[key])
        lay.addWidget(lab)
    return box


def price_legend() -> QLabel:
    """One-line legend: what the coloured dots / ≈ mean (shown above relic lists)."""
    lab = QLabel(
        f'<span style="color: #f6d996">● золото</span>&nbsp;&nbsp;'
        f'<span style="color: #dfe6f2">● серебро</span>&nbsp;&nbsp;'
        f'<span style="color: #e3a878">● бронза</span>&nbsp;&nbsp;'
        f'<span style="color: {theme.TEXT_DIM}">≈ среднее</span>'
        f'<span style="color: {theme.TEXT_MUTED}"> — макс. цена награды реликвии этой редкости</span>'
    )
    lab.setTextFormat(Qt.TextFormat.RichText)
    lab.setObjectName("muted")
    return lab
