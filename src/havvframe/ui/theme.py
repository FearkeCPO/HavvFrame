"""HavvFrame UI theme — 0.7.0 «Тёмный Орокин» (0.7.1: читаемые шрифты).

Тёплый обсидиан + золото + слоновая кость. Весь интерфейс и цифры — Golos Text;
антиква (Cormorant SC) осталась только в логотипе-вордмарке «HavvFrame».
Все цвета / типографика / компоненты живут здесь; страницы используют токены.
"""
from __future__ import annotations

from string import Template
from typing import Optional

# --------------------------------------------------------------------------- palette (dark Orokin)
BG = "#0d0b09"
BG_SIDEBAR = "#0f0d0a"
BG_PANEL = "#15120e"
BG_CARD = "#1a1611"
BG_CARD_HOVER = "#221c15"
BG_INPUT = "#110f0c"
BG_HOVER = "#241e16"
BG_ACTIVE = "#2b2318"
BORDER = "#3a3225"
BORDER_SOFT = "#2a2319"
BORDER_STRONG = "#4a3f2b"
TEXT = "#f1e8d5"
TEXT_DIM = "#b8ab92"
TEXT_MUTED = "#948872"
TEXT_FAINT = "#6f6454"
GOLD = "#d9b36a"
GOLD_BRIGHT = "#f5dda2"
GOLD_DIM = "#8f7440"
GOLD_SURFACE = "#33280f"
GOLD_SURFACE_HOVER = "#44351a"
GREEN = "#9bd3a3"
RED = "#e08f7f"
BLUE = "#93b9dc"
AMBER = "#e6bd77"
CYAN = "#6fc0c8"
LISTED_BG = "#12262a"
LISTED_BG_HOVER = "#183238"
LISTED_BORDER = "#2f6f78"
LISTED_ACCENT = "#5fb7c0"

# --------------------------------------------------------------------------- typography
FONT_BODY = "Golos Text"
#: 0.7.1: заголовки/цифры — тот же читаемый Golos Text (антиква в мелком кегле не читалась).
FONT_DISPLAY = "Golos Text"
FONT_CAPS = "Golos Text"
#: 0.7.1: антиква — только для логотипа-вордмарка «HavvFrame» (крупный, с трекингом).
FONT_WORDMARK = "Cormorant SC"

#: шкала (px) — 6 ступеней вместо 18
TYPE_MICRO = 10.5
TYPE_CAPTION = 11.5
TYPE_BODY = 13
TYPE_LEAD = 15
TYPE_TITLE = 19
TYPE_H1 = 30
TYPE_HERO = 46

_FONTS_LOADED = False


def load_fonts() -> None:
    """Зарегистрировать вложенные шрифты (OFL) в QFontDatabase; идемпотентно."""
    global _FONTS_LOADED
    if _FONTS_LOADED:
        return
    try:
        from PySide6.QtGui import QFontDatabase

        from ..core.paths import assets_dir

        folder = assets_dir() / "fonts"
        if folder.is_dir():
            for path in sorted(folder.glob("*.ttf")):
                QFontDatabase.addApplicationFont(str(path))
        _FONTS_LOADED = True
    except Exception:  # noqa: BLE001 — без шрифтов просто останется Segoe UI
        pass


try:
    from ..core.paths import assets_dir as _assets_dir

    _UI_DIR = (_assets_dir() / "ui").as_posix()
except Exception:  # noqa: BLE001
    _UI_DIR = "assets/ui"

_CHECK_URL = f"{_UI_DIR}/check.png"
_CHEVRON_URL = f"{_UI_DIR}/chevron.png"


def _tokens() -> dict[str, str]:
    return {
        "BG": BG,
        "BG_SIDEBAR": BG_SIDEBAR,
        "BG_PANEL": BG_PANEL,
        "BG_CARD": BG_CARD,
        "BG_CARD_HOVER": BG_CARD_HOVER,
        "BG_INPUT": BG_INPUT,
        "BG_HOVER": BG_HOVER,
        "BG_ACTIVE": BG_ACTIVE,
        "BORDER": BORDER,
        "BORDER_SOFT": BORDER_SOFT,
        "BORDER_STRONG": BORDER_STRONG,
        "TEXT": TEXT,
        "TEXT_DIM": TEXT_DIM,
        "TEXT_MUTED": TEXT_MUTED,
        "TEXT_FAINT": TEXT_FAINT,
        "GOLD": GOLD,
        "GOLD_BRIGHT": GOLD_BRIGHT,
        "GOLD_DIM": GOLD_DIM,
        "GOLD_SURFACE": GOLD_SURFACE,
        "GOLD_SURFACE_HOVER": GOLD_SURFACE_HOVER,
        "GREEN": GREEN,
        "RED": RED,
        "BLUE": BLUE,
        "AMBER": AMBER,
        "CYAN": CYAN,
        "LISTED_BG": LISTED_BG,
        "LISTED_BG_HOVER": LISTED_BG_HOVER,
        "LISTED_BORDER": LISTED_BORDER,
        "LISTED_ACCENT": LISTED_ACCENT,
        "FONT_BODY": FONT_BODY,
        "FONT_DISPLAY": FONT_DISPLAY,
        "FONT_CAPS": FONT_CAPS,
        "FONT_WORDMARK": FONT_WORDMARK,
        "CHECK_URL": _CHECK_URL,
        "CHEVRON_URL": _CHEVRON_URL,
    }


# --------------------------------------------------------------------------- QSS (main window / global)
_QSS_TEMPLATE = r"""
* { font-family: "$FONT_BODY", "Segoe UI", "Arial", sans-serif; }
QWidget { color: $TEXT; }
QWidget#root, QWidget#page { background: $BG; }
QFrame#sidebar {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #171410, stop:0.5 $BG_SIDEBAR, stop:1 #0a0807);
    border-right: 1px solid $BORDER_SOFT;
}

/* ---------- side navigation ---------- */
QFrame#userChip { background: $BG_CARD; border: 1px solid $BORDER; border-radius: 12px; }
QFrame#userChip:hover { background: $BG_CARD_HOVER; border-color: $GOLD_DIM; }
QFrame#marketCard { background: $BG_CARD; border: 1px solid $BORDER; border-radius: 12px; }
QFrame#marketCard:hover { background: $BG_CARD_HOVER; border-color: $GOLD_DIM; }
QFrame#marketCard[active="true"] { background: $BG_ACTIVE; border-color: $GOLD_DIM; }
QLabel#brand { font-family: "$FONT_WORDMARK"; color: $GOLD_BRIGHT; font-size: 23px; font-weight: 700; letter-spacing: 1.6px; }
QLabel#brandSub { color: $TEXT_MUTED; font-size: 10px; letter-spacing: 0.4px; }
QLabel#navSection { font-family: "$FONT_BODY"; color: $TEXT_DIM; font-size: 11px; font-weight: 700; letter-spacing: 1.2px; }
QPushButton#nav {
    background: transparent; border: none; border-left: 3px solid transparent;
    border-radius: 8px; padding: 9px 12px; text-align: left; color: $TEXT_DIM;
    font-size: 13px;
}
QPushButton#nav:hover { background: $BG_HOVER; color: $TEXT; }
QPushButton#nav:pressed { background: $BG_ACTIVE; }
QPushButton#nav[active="true"] {
    background: $BG_ACTIVE; color: $GOLD_BRIGHT; border-left: 3px solid $GOLD;
    font-weight: 600;
}

/* ---------- buttons: primary / secondary / ghost / danger / inline ---------- */
QPushButton {
    background: transparent; border: 1px solid $BORDER; border-radius: 8px;
    padding: 7px 12px; color: $TEXT_DIM;
}
QPushButton:hover { background: $BG_HOVER; color: $TEXT; border-color: $GOLD_DIM; }
QPushButton:pressed { background: $BG_ACTIVE; }
QPushButton:focus { border-color: $GOLD; }
QPushButton:disabled { color: $TEXT_FAINT; border-color: $BORDER_SOFT; background: transparent; }
QPushButton#primary {
    background: $GOLD_SURFACE; border: 1px solid $GOLD_DIM; color: $GOLD_BRIGHT;
    font-weight: 700; border-radius: 8px; padding: 10px 16px;
}
QPushButton#primary:hover { background: $GOLD_SURFACE_HOVER; border-color: $GOLD; color: #fff0c8; }
QPushButton#primary:pressed { background: #2a2010; }
QPushButton#primary:disabled { background: #211b10; color: $TEXT_FAINT; border-color: $BORDER_SOFT; }
QPushButton#secondary {
    background: $BG_ACTIVE; border: 1px solid $BORDER; color: $TEXT;
    border-radius: 8px; padding: 8px 14px;
}
QPushButton#secondary:hover { background: $BG_HOVER; border-color: $GOLD_DIM; color: $GOLD_BRIGHT; }
QPushButton#ghost {
    background: transparent; border: 1px solid $BORDER; border-radius: 8px;
    padding: 7px 12px; color: $TEXT_DIM;
}
QPushButton#ghost:hover { background: $BG_HOVER; color: $TEXT; border-color: $GOLD_DIM; }
QPushButton#danger {
    background: transparent; border: 1px solid #5a3a31; border-radius: 8px;
    padding: 7px 12px; color: $RED;
}
QPushButton#danger:hover { background: #2c1a15; border-color: $RED; color: #f6c4b8; }
QPushButton#orderBtn, QPushButton#sellBtn, QPushButton#priceBtn {
    background: transparent; border: 1px solid $BORDER; border-radius: 6px;
    padding: 3px 8px; color: $TEXT_DIM; font-size: 11px;
}
QPushButton#orderBtn:hover, QPushButton#sellBtn:hover, QPushButton#priceBtn:hover {
    background: $BG_HOVER; color: $TEXT; border-color: $GOLD_DIM;
}
QPushButton#orderSold {
    background: $GOLD_SURFACE; border: 1px solid $GOLD_DIM; color: $GOLD_BRIGHT;
    font-weight: 600; border-radius: 6px; padding: 4px 10px; font-size: 11.5px;
}
QPushButton#orderSold:hover { background: $GOLD_SURFACE_HOVER; border-color: $GOLD; }
QPushButton#orderDanger {
    background: transparent; border: 1px solid #5a3a31; color: $RED;
    border-radius: 6px; padding: 3px 8px; font-size: 11px;
}
QPushButton#orderDanger:hover { background: #2c1a15; border-color: $RED; }

/* ---------- toggles: chip (pill) / seg / tabs ---------- */
QPushButton#chip {
    background: transparent; border: 1px solid $BORDER; border-radius: 14px;
    padding: 5px 13px; color: $TEXT_DIM; font-size: 12px;
}
QPushButton#chip:hover { background: $BG_HOVER; color: $TEXT; }
QPushButton#chip:pressed { color: $GOLD_BRIGHT; }
QPushButton#chip[active="true"] {
    background: $BG_ACTIVE; color: $GOLD_BRIGHT; border-color: $GOLD_DIM; font-weight: 600;
}
QPushButton#seg {
    background: transparent; border: 1px solid $BORDER; border-radius: 8px;
    padding: 5px 10px; color: $TEXT_DIM; font-size: 12px;
}
QPushButton#seg:hover { background: $BG_HOVER; color: $TEXT; }
QPushButton#seg:pressed { color: $GOLD_BRIGHT; }
QPushButton#seg:checked {
    background: $BG_ACTIVE; color: $GOLD_BRIGHT; border-color: $GOLD_DIM; font-weight: 600;
}
QPushButton#tab {
    background: transparent; border: none; border-bottom: 2px solid transparent;
    padding: 8px 14px 9px 14px; color: $TEXT_DIM; font-size: 13px;
}
QPushButton#tab:hover { color: $TEXT; }
QPushButton#tab:pressed { color: $GOLD_BRIGHT; }
QPushButton#tab[active="true"] { color: $GOLD_BRIGHT; border-bottom: 2px solid $GOLD; font-weight: 600; }

/* ---------- inputs ---------- */
QLineEdit {
    background: $BG_INPUT; color: $TEXT; border: 1px solid $BORDER; border-radius: 8px;
    padding: 6px 10px; selection-background-color: $GOLD_SURFACE_HOVER; selection-color: $GOLD_BRIGHT;
}
QLineEdit:focus { border-color: $GOLD_DIM; }
QLineEdit:disabled { color: $TEXT_FAINT; }
QLineEdit#search {
    background: $BG_INPUT; color: $TEXT; border: 1px solid $BORDER; border-radius: 8px;
    padding: 8px 12px; selection-background-color: $GOLD_SURFACE_HOVER;
}
QLineEdit#search:focus { border-color: $GOLD_DIM; }
QLineEdit#field {
    background: $BG_INPUT; color: $TEXT; border: 1px solid $BORDER; border-radius: 8px;
    padding: 6px 10px;
}
QLineEdit#field:focus { border-color: $GOLD_DIM; }
QComboBox {
    background: $BG_INPUT; color: $TEXT; border: 1px solid $BORDER; border-radius: 8px;
    padding: 6px 10px;
}
QComboBox:hover { border-color: $GOLD_DIM; }
QComboBox:focus { border-color: $GOLD_DIM; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox::down-arrow { image: url("$CHEVRON_URL"); width: 10px; height: 10px; }
QComboBox QAbstractItemView {
    background: $BG_CARD; color: $TEXT; selection-background-color: $BG_ACTIVE;
    selection-color: $GOLD_BRIGHT; border: 1px solid $BORDER; outline: none;
}
QComboBox QAbstractItemView::item { padding: 6px 10px; min-height: 22px; }
QComboBox#sort {
    background: $BG_INPUT; color: $TEXT; border: 1px solid $BORDER; border-radius: 8px;
    padding: 7px 10px; min-width: 170px;
}
QComboBox#sort:hover { border-color: $GOLD_DIM; }
QSpinBox {
    background: $BG_INPUT; color: $TEXT; border: 1px solid $BORDER; border-radius: 8px;
    padding: 5px 7px; min-width: 90px;
}
QSpinBox:focus { border-color: $GOLD_DIM; }
QSpinBox::up-button, QSpinBox::down-button { width: 0px; height: 0px; border: none; background: transparent; }
QSpinBox::up-arrow, QSpinBox::down-arrow { width: 0px; height: 0px; image: none; }
QCheckBox { color: $TEXT_DIM; spacing: 8px; }
QCheckBox::indicator { width: 15px; height: 15px; border: 1px solid $BORDER_STRONG; border-radius: 4px; background: $BG_INPUT; }
QCheckBox::indicator:hover { border-color: $GOLD_DIM; }
QCheckBox::indicator:checked { background: $GOLD; border-color: $GOLD; image: url("$CHECK_URL"); }
QSlider::groove:horizontal { height: 4px; background: $BORDER; border-radius: 2px; }
QSlider::sub-page:horizontal { background: $GOLD; height: 4px; border-radius: 2px; }
QSlider::add-page:horizontal { background: $BORDER; height: 4px; border-radius: 2px; }
QSlider::handle:horizontal {
    background: $GOLD_BRIGHT; width: 14px; height: 14px; margin: -6px 0;
    border-radius: 7px; border: 1px solid $GOLD_DIM;
}
QSlider::handle:horizontal:hover { background: #fff0c8; }
QProgressBar { background: $BG_PANEL; border: 1px solid $BORDER_SOFT; border-radius: 4px; height: 8px; text-align: center; color: $TEXT_DIM; }
QProgressBar::chunk { background: $GOLD; border-radius: 4px; }

/* ---------- cards / rows ---------- */
QFrame#orderRow { background: $BG_CARD; border: 1px solid $BORDER_SOFT; border-radius: 12px; }
QFrame#orderRow:hover { background: $BG_CARD_HOVER; border-color: $BORDER; }
QFrame#orderRow[state="hidden"] { background: $BG_PANEL; border-color: $BORDER_SOFT; }
QFrame#card { background: $BG_CARD; border: 1px solid $BORDER_SOFT; border-radius: 12px; }
QFrame#card:hover { border-color: $BORDER; }
QFrame#card[listed="true"] { background: $LISTED_BG; border: 1px solid $LISTED_BORDER; }
QFrame#tile { background: $BG_PANEL; border: 1px solid $BORDER_SOFT; border-radius: 12px; }
QFrame#row { background: transparent; border: none; border-bottom: 1px solid $BORDER_SOFT; }
QFrame#row:hover { background: $BG_CARD_HOVER; }
QFrame#row[listed="true"] { background: $LISTED_BG; border-left: 2px solid $LISTED_ACCENT; }
QFrame#row[listed="true"]:hover { background: $LISTED_BG_HOVER; }
QFrame#row[selected="true"] { background: $BG_ACTIVE; border-left: 2px solid $GOLD_BRIGHT; }
QFrame#row[selected="true"]:hover { background: #332a1c; }
QFrame#row[listed="true"][selected="true"] { background: $BG_ACTIVE; border-left: 2px solid $GOLD_BRIGHT; }
QFrame#card[selected="true"] { background: $BG_ACTIVE; border: 1px solid $GOLD_BRIGHT; }
QFrame#card[listed="true"][selected="true"] { background: $BG_ACTIVE; border: 1px solid $GOLD_BRIGHT; }

/* ---------- labels ---------- */
QLabel#pageTitle { font-family: "$FONT_BODY"; color: $TEXT; font-size: 28px; font-weight: 700; letter-spacing: 0.2px; }
QLabel#pageSub { color: $TEXT_DIM; font-size: 12px; }
QLabel#field { color: $TEXT_DIM; font-size: 12px; }
QLabel#hint { color: $TEXT_MUTED; font-size: 11px; }
QLabel#tileValue { font-family: "$FONT_BODY"; color: $TEXT; font-size: 22px; font-weight: 700; }
QLabel#tileCaption { color: $TEXT_MUTED; font-size: 11px; }
QLabel#gold { color: $GOLD_BRIGHT; font-weight: 700; }
QLabel#dim { color: $TEXT_DIM; }
QLabel#muted { color: $TEXT_MUTED; font-size: 11px; }
QLabel#notice { color: $GREEN; font-size: 12px; }
QLabel#error { color: $RED; font-size: 12px; }
QLabel#badge {
    background: $BG_ACTIVE; color: $GOLD; border-radius: 6px; padding: 2px 7px; font-size: 10.5px;
}

/* ---------- scroll / popup ---------- */
QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #4a3e2c; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #66563a; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #4a3e2c; border-radius: 4px; min-width: 28px; }
QScrollBar::handle:horizontal:hover { background: #66563a; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }
QToolTip { background: $BG_CARD; color: $TEXT; border: 1px solid $GOLD_DIM; padding: 5px 8px; }
QMenu { background: $BG_CARD; color: $TEXT; border: 1px solid $BORDER; padding: 4px; }
QMenu::item:selected { background: $BG_ACTIVE; }
"""

QSS = Template(_QSS_TEMPLATE).substitute(_tokens())

# --------------------------------------------------------------------------- dialog / admin styles
_DIALOG_EXTRA = r"""
QDialog { background: $BG; }
QLabel#dialogTitle { font-family: "$FONT_BODY"; font-size: 21px; font-weight: 700; color: $GOLD_BRIGHT; letter-spacing: 0.2px; }
QLabel#subtitle { color: $TEXT_DIM; font-size: 12px; }
QLabel#summary { color: $TEXT; font-size: 13px; font-weight: 600; }
QLabel#safety { color: $TEXT_MUTED; font-size: 11px; }
QPushButton#priceBtn { background: transparent; border: 1px solid $BORDER; border-radius: 6px; padding: 4px 9px; color: $TEXT_DIM; font-size: 11.5px; }
QPushButton#priceBtn:hover { background: $BG_HOVER; color: $TEXT; border-color: $GOLD_DIM; }
"""
DIALOG_QSS = QSS + Template(_DIALOG_EXTRA).substitute(_tokens())

_ADMIN_EXTRA = r"""
QWidget { background: $BG; color: $TEXT; font-size: 13px; }
QLabel#title { font-family: "$FONT_BODY"; font-size: 24px; font-weight: 700; color: $GOLD_BRIGHT; }
QLabel#subtitle { color: $TEXT_DIM; font-size: 12px; }
QLabel#section { color: $TEXT_DIM; font-family: "$FONT_BODY"; font-size: 11px; font-weight: 700; letter-spacing: 1.2px; }
QLabel#field { color: $TEXT_DIM; font-size: 12px; }
QLabel#hint { color: $TEXT_MUTED; font-size: 11px; }
QLabel#status { color: $TEXT; font-size: 13px; }
QLabel#notice { color: $GREEN; font-size: 12px; }
QLabel#error { color: $RED; font-size: 12px; }
QLabel#safety { color: $TEXT_MUTED; font-size: 11px; }
QScrollArea > QWidget > QWidget { background: $BG; }
"""
ADMIN_QSS = QSS + Template(_ADMIN_EXTRA).substitute(_tokens())


# --------------------------------------------------------------------------- formatters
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
