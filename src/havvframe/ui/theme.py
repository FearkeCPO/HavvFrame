"""HavvFrame user-facing UI theme (0.3.0): dark + gold, AlecaFrame-like layout.

All colours / the global stylesheet live here so the pages stay readable.
The admin window (``admin_window.py``) keeps its own legacy style.
"""
from __future__ import annotations

from typing import Optional

# --------------------------------------------------------------------------- palette
BG = "#0b0f16"
BG_SIDEBAR = "#0d121b"
BG_PANEL = "#111722"
BG_CARD = "#151c28"
BG_CARD_HOVER = "#1a2333"
BG_INPUT = "#0e141e"
BG_HOVER = "#1a2232"
BG_ACTIVE = "#1f2a3c"
BORDER = "#263043"
BORDER_SOFT = "#1d2635"
TEXT = "#eae4d4"
TEXT_DIM = "#9aa4b5"
TEXT_MUTED = "#808ca0"
GOLD = "#e2c17a"
GOLD_BRIGHT = "#f6dca0"
GOLD_DIM = "#9c8552"
GREEN = "#8fd6a4"
RED = "#e59a8a"
BLUE = "#8fb7e6"
AMBER = "#e8c48f"

QSS = f"""
* {{ font-family: "Segoe UI", "Inter", "Arial", sans-serif; }}
QWidget#root {{ background: {BG}; }}
QWidget#page {{ background: {BG}; }}
QFrame#sidebar {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #101724, stop:0.5 {BG_SIDEBAR}, stop:1 #090d14);
    border-right: 1px solid {BORDER_SOFT};
}}
QFrame#userChip {{ background: {BG_CARD}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#userChip:hover {{ background: {BG_CARD_HOVER}; border-color: {GOLD_DIM}; }}
QFrame#marketCard {{ background: {BG_CARD}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#marketCard:hover {{ background: {BG_CARD_HOVER}; border-color: {GOLD_DIM}; }}
QFrame#marketCard[active="true"] {{ background: {BG_ACTIVE}; border-color: {GOLD_DIM}; }}
QFrame#orderRow {{ background: {BG_CARD}; border: 1px solid {BORDER_SOFT}; border-radius: 10px; }}
QFrame#orderRow:hover {{ background: {BG_CARD_HOVER}; border-color: {BORDER}; }}
QFrame#orderRow[state="hidden"] {{ background: {BG_PANEL}; border-color: {BORDER_SOFT}; }}
QLabel#brand {{ color: {GOLD_BRIGHT}; font-size: 17px; font-weight: 700; letter-spacing: 0.3px; }}
QLabel#brandSub {{ color: {TEXT_MUTED}; font-size: 10.5px; }}
QLabel#navSection {{ color: {TEXT_MUTED}; font-size: 10.5px; font-weight: 700; letter-spacing: 1.4px; }}
QPushButton#nav {{
    background: transparent; border: none; border-left: 3px solid transparent;
    border-radius: 8px; padding: 9px 12px; text-align: left; color: {TEXT_DIM};
    font-size: 13.5px;
}}
QPushButton#nav:hover {{ background: {BG_HOVER}; color: {TEXT}; }}
QPushButton#nav:pressed {{ background: {BG_ACTIVE}; }}
QPushButton#nav[active="true"] {{
    background: {BG_ACTIVE}; color: {GOLD_BRIGHT}; border-left: 3px solid {GOLD};
    font-weight: 600;
}}
QPushButton#userChip {{
    background: {BG_CARD}; border: 1px solid {BORDER}; border-radius: 12px;
    padding: 9px 12px; text-align: left; color: {TEXT};
}}
QPushButton#userChip:hover {{ background: {BG_CARD_HOVER}; border-color: {GOLD_DIM}; }}
QPushButton#primary {{
    background: #3a2f17; border: 1px solid {GOLD_DIM}; color: {GOLD_BRIGHT};
    font-weight: 700; border-radius: 9px; padding: 10px 14px;
}}
QPushButton#primary:hover {{ background: #4a3b1c; border-color: {GOLD}; }}
QPushButton#ghost {{
    background: transparent; border: 1px solid {BORDER}; border-radius: 8px;
    padding: 7px 12px; color: {TEXT_DIM};
}}
QPushButton#ghost:hover {{ background: {BG_HOVER}; color: {TEXT}; border-color: {GOLD_DIM}; }}
QPushButton#sellBtn, QPushButton#orderBtn, QPushButton#priceBtn {{
    background: transparent; border: 1px solid {BORDER}; border-radius: 7px;
    padding: 3px 8px; color: {TEXT_DIM}; font-size: 11.5px;
}}
QPushButton#sellBtn:hover, QPushButton#orderBtn:hover, QPushButton#priceBtn:hover {{
    background: {BG_HOVER}; color: {GOLD_BRIGHT}; border-color: {GOLD_DIM};
}}
QPushButton#sellBtn:pressed, QPushButton#orderBtn:pressed, QPushButton#priceBtn:pressed {{ color: {GOLD_BRIGHT}; }}
QPushButton#priceBtn:disabled {{ color: {TEXT_MUTED}; border-color: {BORDER_SOFT}; }}
QPushButton#chip {{
    background: transparent; border: 1px solid {BORDER}; border-radius: 14px;
    padding: 5px 13px; color: {TEXT_DIM}; font-size: 12.5px;
}}
QPushButton#chip:hover {{ background: {BG_HOVER}; color: {TEXT}; }}
QPushButton#chip:pressed, QPushButton#seg:pressed, QPushButton#tab:pressed {{ color: {GOLD_BRIGHT}; }}
QPushButton#chip[active="true"] {{
    background: {BG_ACTIVE}; color: {GOLD_BRIGHT}; border-color: {GOLD_DIM}; font-weight: 600;
}}
QPushButton#seg {{
    background: transparent; border: 1px solid {BORDER}; border-radius: 8px;
    padding: 5px 10px; color: {TEXT_DIM}; font-size: 12px;
}}
QPushButton#seg:hover {{ background: {BG_HOVER}; color: {TEXT}; }}
QPushButton#seg:checked {{
    background: {BG_ACTIVE}; color: {GOLD_BRIGHT}; border-color: {GOLD_DIM}; font-weight: 600;
}}
QPushButton#tab {{
    background: transparent; border: none; border-bottom: 2px solid transparent;
    padding: 8px 14px 9px 14px; color: {TEXT_DIM}; font-size: 13.5px;
}}
QPushButton#tab:hover {{ color: {TEXT}; }}
QPushButton#tab[active="true"] {{ color: {GOLD_BRIGHT}; border-bottom: 2px solid {GOLD}; font-weight: 600; }}
QLineEdit#search {{
    background: {BG_INPUT}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 9px;
    padding: 8px 12px; selection-background-color: #4a3b1c;
}}
QLineEdit#search:focus {{ border-color: {GOLD_DIM}; }}
QLineEdit#field {{
    background: {BG_INPUT}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 7px;
    padding: 6px 9px;
}}
QLineEdit#field:focus {{ border-color: {GOLD_DIM}; }}
QComboBox#sort {{
    background: {BG_INPUT}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 9px;
    padding: 7px 10px; min-width: 170px;
}}
QComboBox#sort:hover {{ border-color: {GOLD_DIM}; }}
QComboBox#sort QAbstractItemView {{
    background: {BG_CARD}; color: {TEXT}; selection-background-color: {BG_ACTIVE};
    border: 1px solid {BORDER}; outline: none;
}}
QComboBox#sort::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView::item {{ padding: 6px 10px; min-height: 22px; }}
QFrame#card {{ background: {BG_CARD}; border: 1px solid {BORDER_SOFT}; border-radius: 14px; }}
QFrame#card[listed="true"] {{ background: #12262c; border: 1px solid #2f6f80; }}
QFrame#tile {{ background: {BG_PANEL}; border: 1px solid {BORDER_SOFT}; border-radius: 12px; }}
QFrame#row {{ background: transparent; border: none; border-bottom: 1px solid {BORDER_SOFT}; }}
QFrame#row:hover {{ background: {BG_CARD_HOVER}; }}
QFrame#row[listed="true"] {{ background: #12262c; border-left: 2px solid #399fb9; }}
QFrame#row[listed="true"]:hover {{ background: #16313a; }}
QFrame#row[selected="true"] {{ background: {BG_ACTIVE}; border-left: 2px solid {GOLD_BRIGHT}; }}
QFrame#row[selected="true"]:hover {{ background: #263348; }}
QFrame#row[listed="true"][selected="true"] {{ background: {BG_ACTIVE}; border-left: 2px solid {GOLD_BRIGHT}; }}
QFrame#card[selected="true"] {{ background: {BG_ACTIVE}; border: 1px solid {GOLD_BRIGHT}; }}
QFrame#card[listed="true"][selected="true"] {{ background: {BG_ACTIVE}; border: 1px solid {GOLD_BRIGHT}; }}
QLabel#pageTitle {{ color: {TEXT}; font-size: 25px; font-weight: 700; }}
QLabel#pageSub {{ color: {TEXT_DIM}; font-size: 12px; }}
QLabel#field {{ color: {TEXT_DIM}; font-size: 12px; }}
QLabel#hint {{ color: {TEXT_MUTED}; font-size: 11px; }}
QLabel#tileValue {{ color: {TEXT}; font-size: 19px; font-weight: 700; }}
QLabel#tileCaption {{ color: {TEXT_MUTED}; font-size: 11px; }}
QLabel#gold {{ color: {GOLD_BRIGHT}; font-weight: 700; }}
QLabel#dim {{ color: {TEXT_DIM}; }}
QLabel#muted {{ color: {TEXT_MUTED}; font-size: 11px; }}
QLabel#notice {{ color: {GREEN}; font-size: 12px; }}
QLabel#error {{ color: {RED}; font-size: 12px; }}
QLabel#badge {{
    background: {BG_ACTIVE}; color: {GOLD}; border-radius: 7px; padding: 2px 7px; font-size: 10.5px;
}}
QCheckBox {{ color: {TEXT_DIM}; spacing: 8px; }}
QCheckBox::indicator {{ width: 15px; height: 15px; border: 1px solid {BORDER}; border-radius: 4px; background: {BG_INPUT}; }}
QCheckBox::indicator:checked {{ background: {GOLD}; border-color: {GOLD}; }}
QSpinBox {{
    background: {BG_INPUT}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 7px;
    padding: 5px 7px; min-width: 96px;
}}
QSpinBox:focus {{ border-color: {GOLD_DIM}; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 0px; height: 0px; border: none; background: transparent; }}
QSpinBox::up-arrow, QSpinBox::down-arrow {{ width: 0px; height: 0px; image: none; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #2b3648; border-radius: 4px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: #3c4a61; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QToolTip {{ background: {BG_CARD}; color: {TEXT}; border: 1px solid {GOLD_DIM}; padding: 4px 7px; }}
QMenu {{ background: {BG_CARD}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item:selected {{ background: {BG_ACTIVE}; }}
"""


def fmt_int(value: Optional[int]) -> str:
    """1234567 -> '1 234 567' (narrow spaces are fine for labels)."""
    if value is None:
        return "—"
    try:
        return f"{int(value):,}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def fmt_compact(value: Optional[int]) -> str:
    """8100000 -> '8,1 млн'; 22930 -> '22,9 тыс.'; small numbers as-is."""
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if abs(v) >= 1_000_000:
        return f"{v / 1_000_000:.2f}".replace(".", ",") + " млн"
    if abs(v) >= 10_000:
        return f"{v / 1_000:.1f}".replace(".", ",") + " тыс."
    return fmt_int(int(v))


def price_text(platinum: Optional[int], *, unit: bool = False) -> str:
    if platinum is None:
        return "—"
    return f"{int(platinum)} пл."
