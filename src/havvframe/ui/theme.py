"""HavvFrame UI theme — 0.8.0 «Warframe UI»: cold graphite + restrained gold.

Дизайн-язык по мотивам игрового интерфейса Warframe (см. ``research/wf_ui_refs/ANALYSIS.md``,
``FONTS.md``): холодный сине-графитовый фон, тонкие 1 px линии, квадратные панели (radius 0),
сдержанное золото (линия / CAPS-подпись / цена / активное состояние), off-white текст.

Три шрифтовых роли (OFL, лежат в ``assets/fonts/``):
  * ``FONT_BODY    = "Fira Sans"``  — body, имена, цифры, поля, подсказки (400/500/600/700);
  * ``FONT_CAPS    = "Exo 2"``      — CAPS-роли: секции, nav, табы, кнопки, бейджи, шапка таблицы;
  * ``FONT_DISPLAY = "Forum"``      — ТОЛЬКО крупно (>= 20 px): H1 страницы, заголовок диалога,
    hero приветствия/About, бренд-вордмарк. Никогда — цифры/body/мелкий текст.
  * ``Golos Text`` остаётся в QSS-стеке как fallback (покрывает ``→``/``₽``, если Fira недоступна).

QSS ``text-transform`` не поддерживает: CAPS пишут страницы в тексте (или ``caps()`` / ``QFont.setCapitalization``);
в QSS заданы только семейство / размер / вес / разрядка / цвет роли.

objectName-роли (★ — новые в 0.8.0, их используют исполнители экранов):

  ★ #kicker       Exo 2 10 / 600 / +2.0  GOLD        маленький CAPS над H1/заголовком (chrome.kicker())
  ★ #sectionCap   Exo 2 12 / 600 / +1.7  GOLD        CAPS-заголовок секции на странице (СЕГОДНЯ · ЦЕЛИ)
  ★ #tableHead    Exo 2 11 / 600 / +1.3  TEXT_DIM    шапка таблицы (без заливки, низ 1 px BORDER)
  ★ #tableRow     Fira 13; transparent + низ BORDER_SOFT; hover BG_HOVER; selected/listed
  ★ #heroValue    Fira 42 / 600  TEXT                hero-цифра (tabular через tabular_font())
  ★ #heroUnit     Fira 15 / 500  TEXT_DIM            единица рядом с hero («пл.»)
  ★ #metricValue  Fira 26 / 600  TEXT                число-метрика (неделя/месяц)
  ★ #tileUnit     Fira 13 / 500  TEXT_DIM            единица в плитке/строке
  ★ #hero         BG_PANEL + 1 px BORDER_GOLD        hero-панель (1–2 на экран)
  ★ #rail         BG_PANEL + 1 px BORDER_GOLD        правый рельс выбора (Инвентарь/Реликвии)
  ★ #statTile     BG_PANEL + 1 px BORDER             стат-плитка (batch_sell_dialog)
  ★ #linkBtn      Exo 2 11 / 600  GOLD, ghost-ссылка (hover GOLD_BRIGHT + нижняя линия)
  ★ #badge[tone=…]  QLabel#badge + tone: neutral|muted|listed|success|warning|danger|gold
    (tone задаётся dynamic property ДО polish: ``w.setProperty("tone", "listed")``)
  ★ #primary[cta="true"]  большая CTA-кнопка (#primary 32 px → 40 px, 13 px / +1.6)

  #pageTitle      Forum 30 / 400 / +2.4  GOLD_BRIGHT     H1 страницы (CAPS в тексте)
  #dialogTitle    Forum 22 / 400 / +1.8  GOLD_BRIGHT     заголовок диалога
  #title          Forum 22 / 400 / +1.8  GOLD_BRIGHT     заголовок админ-окна
  #brand          Forum 22 / 400 / +1.5  GOLD_BRIGHT     вордмарк HavvFrame
  #brandSub       Exo 2 10 / 500 / +0.7  TEXT_MUTED      подпись под вордмарком; влезает в 158 px
                                                         в текущем виде («v0.8.0 · Warframe-компаньон»);
                                                         CAPS-вариант должен быть короче (WARFRAME-КОМПАНЬОН)
  #pageSub        Fira 12 / 400  TEXT_DIM                подзаголовок страницы
  #subtitle       Fira 12 / 400  TEXT_DIM                подзаголовок диалога/админки
  #field          Fira 12 / 400  TEXT_DIM                подпись поля (QLabel); QLineEdit#field — как поле
  #hint / #muted / #safety   Fira 11.5 / 400  TEXT_MUTED
  #notice         Fira 12 / 500  GREEN        #error  Fira 12 / 500  RED
  #summary        Fira 13 / 600  TEXT         #status Fira 13 / 400  TEXT
  #nav            Exo 2 12 / 500→600 / +1.5  TEXT_DIM → active GOLD_BRIGHT + 2 px GOLD слева
  #navSection     Exo 2 11 / 600 / +1.6  TEXT_MUTED      ТОЛЬКО сайдбар
  #tab            Exo 2 12 / 600 / +1.2  TEXT_DIM → active GOLD_BRIGHT + 2 px GOLD низ
  #chip           Exo 2 11 / 600 / +1.0  TEXT_DIM → active GOLD_SURFACE + 1 px GOLD + 2 px GOLD_BRIGHT низ
  #seg            Exo 2 11 / 600 / +0.9  TEXT_DIM → checked GOLD_SURFACE + GOLD_BRIGHT + 1 px GOLD
  #badge          Exo 2 11 / 600 / +1.1  прямоугольник 1 px, tone-варианты
  #tileCaption    Exo 2 11 / 600 / +1.5  TEXT_MUTED      подпись стат-плитки
  #tileValue      Fira 22 / 600  TEXT                    значение стат-плитки (tabular)
  #orderRow / #row / #tile / #card / #chip / #seg — см. QSS ниже (hairline, radius 0, gold только у selected)
  #orderBtn / #sellBtn / #priceBtn   ghost-text inline (20 px): БЕЗ рамки, padding 3px 6px, TEXT_DIM;
                                     hover GOLD_SURFACE (холодный) + GOLD_BRIGHT; pressed BG_ACTIVE
  #orderSold      inline 20 px: ЕДИНСТВЕННАЯ обрамлённая (1 px BORDER_GOLD_STRONG + GOLD_BRIGHT)
  #orderDanger    inline 20 px: transparent (1 px прозрачная рамка), RED; hover #221a1a + RED рамка;
                  [armed="true"] — DANGER_BG (холодный) + RED рамка + DANGER_TEXT_HOVER
  #ghost          Exo 2 12/600/+1.3 GOLD, без рамки, 2 px нижняя линия (hover GOLD_BRIGHT)
  #primary        BG_CARD + 1 px BORDER_GOLD + 2 px низ GOLD, GOLD_BRIGHT; тёмная, без золотой заливки
  #secondary      = базовый QPushButton: BG_CARD + 1 px BORDER, TEXT
  #danger         transparent + 1 px DANGER_BORDER, RED
  #search         QLineEdit: BG_INPUT + 1 px BORDER_GOLD + 2 px низ GOLD, h34
  #sort           QComboBox: BG_INPUT + BORDER + низ BORDER_GOLD, Exo 2 12/600/+1.2 GOLD
  QDialog (DIALOG_QSS): BG_PANEL + 1 px BORDER_GOLD; #priceBtn вынесен в общий QSS
  QMenu: BG_CARD + 1 px BORDER_GOLD; selected GOLD_SURFACE + GOLD_BRIGHT
  QToolTip: TOOLTIP_BG + 1 px BORDER_GOLD, 12 px TEXT

Что изменилось против 0.7.x: палитра «тёмного Орокина» (тёплый обсидиан/кремовый) заменена на
холодный сине-графит; все border-radius 4–14 px → 0; градиент сайдбара убран; антиква Cormorant SC
удалена (Forum только для H1/диалога/вордмарка); Cormorant-токены/селекторы не сохранялись — имена
констант и роли objectName сохранены. Добавлены токены BG_OVERLAY, BORDER_GOLD*, GOLD_TEXT_HOVER,
GOLD_DISABLED, CHART_*, RARITY_*, DANGER_*/SUCCESS_*/WARNING_*, ROW_HIDDEN_BG, TOOLTIP_BG, типографика
TYPE_*/TRACK_* и метрики RADIUS*/SIDEBAR_W/PAGE_PAD_*/BLOCK_GAP/PANEL_PAD*/ROW_H*/BTN_H*/INPUT_H/
GRID_GAP/RAIL_W; QSS использует их через Template.

Раунд 2 (строгие ревью, Б2/Б3/W2/W4/W8/W9):
  * состояния ХОЛОДНЫЕ: GOLD_SURFACE #1b2430, GOLD_SURFACE_HOVER #243040, WARNING_BG #11161e,
    DANGER_BG #1a1d24, DANGER_BG_PRESSED #22262f, RARITY_*_BG #151b24/#141b24/#161b22; тёплыми
    остались только «металл» (fg/линии) и fg редкости;
  * график: CHART_BAR #596477 (сталь), CHART_BAR_TODAY #c9b57e, CHART_GRID #232c37;
  * inline-кнопки ордеров — ghost-text (см. выше), обрамлена только #orderSold;
  * QCheckBox indicator 16×16, рамка TEXT_MUTED #8b8a82 (≈5:1), checked — GOLD + check.png;
  * #tableHead → 11 px TEXT_DIM; #badge → 11 px;
  * фон страниц — один сдержанный qradialgradient (#111923→#0c1118→#080b10) на QStackedWidget
    `#root` (контентная зона; кастомные QWidget-страницы QSS-фон сами не рисуют); `#page` и
    внутренние holder'ы — transparent, поэтому патчей внутри скроллов нет;
  * новый модуль ``chrome.py``: ``kicker()``, ``GoldRule`` (линия + ромб), ``ChamferPanel`` (срез 8 px);
    ``icons.make_watermark_pixmap(size, opacity)`` — полупрозрачная line-эмблема для пустых зон.
"""
from __future__ import annotations

from string import Template
from typing import Optional

# ============================================================ 0.8.0 — Warframe UI (cold graphite + restrained gold)
# ---- surfaces ---------------------------------------------------------
BG = "#0a0e14"
BG_SIDEBAR = "#0b1016"
BG_PANEL = "#11161e"
BG_CARD = "#151b24"
BG_CARD_HOVER = "#1b222c"
BG_INPUT = "#0c1118"
BG_HOVER = "#1a212b"
BG_ACTIVE = "#222a35"
BG_OVERLAY = "#05070a"

# ---- lines / frames ---------------------------------------------------
BORDER_SOFT = "#1c2531"
BORDER = "#2a3441"
BORDER_STRONG = "#3e4b5b"
BORDER_GOLD_DIM = "#454339"
BORDER_GOLD = "#69624c"
BORDER_GOLD_STRONG = "#9b8d66"

# ---- gold -------------------------------------------------------------
GOLD = "#c9b57e"
GOLD_BRIGHT = "#f2e2b0"
GOLD_TEXT_HOVER = "#fff3cc"
GOLD_DISABLED = "#7d7254"
GOLD_DIM = "#8e7e55"
#: 0.8.0 round 2 (critique Б3): state fills are COLD blue-graphite, never warm brown.
#: Gold stays on the border/underline/text; selected = cold fill + gold frame/stripe.
GOLD_SURFACE = "#1b2430"          # was #2a2418 (warm) — selected / active chip+seg / CTA hover
GOLD_SURFACE_HOVER = "#243040"    # was #352d1c (warm) — hover of a selected/active surface

# ---- text -------------------------------------------------------------
TEXT = "#ecebe7"
TEXT_DIM = "#a9a89f"
TEXT_MUTED = "#8b8a82"
TEXT_FAINT = "#64686e"

# ---- semantic accents (имена сохранены для страниц/тестов) --------------
GREEN = "#8fc39c"      # success / income / visible
RED = "#de9282"        # danger / expense / error
AMBER = "#d9b877"      # warning / discrepancy
CYAN = "#7fb8c3"       # WFM / energy / info accent
BLUE = "#8fb3d9"       # optional info/currency
LISTED_BG = "#0f1a1e"
LISTED_BG_HOVER = "#122328"
LISTED_BORDER = "#2e5158"
LISTED_ACCENT = "#7fb8c3"

# ---- chart / rarity ----------------------------------------------------
#: 0.8.0 round 2 (critique Б2/Б3): bars are STEEL, only «today» carries restrained gold;
#: rarity badges keep their metal fg/glyph, but the cell fills are cold.
CHART_BAR = "#596477"             # was #b8a36c (solid gold wall)
CHART_BAR_TODAY = "#c9b57e"       # was #f2e2b0
CHART_GRID = "#232c37"
RARITY_GOLD, RARITY_GOLD_BG, RARITY_GOLD_BORDER = "#f2e2b0", "#151b24", "#5a4e2e"
RARITY_SILVER, RARITY_SILVER_BG, RARITY_SILVER_BORDER = "#c4ccd4", "#141b24", "#43505d"
RARITY_BRONZE, RARITY_BRONZE_BG, RARITY_BRONZE_BORDER = "#d9a47a", "#161b22", "#5b4030"

# ---- state tints (0.8.0: плашки/бейджи/баннеры/строки; локальный хардкод больше не нужен) ----
SUCCESS_BG = "#122019"
SUCCESS_BORDER = "#3f5b49"
DANGER_BG = "#1a1d24"             # was #221714 (warm) — cold armed/error tint
DANGER_BG_PRESSED = "#22262f"     # was #2a1c19 (warm)
DANGER_HOVER_BG = "#221a1a"       # orderDanger hover (per round-2 review)
DANGER_BORDER = "#5b3c35"
DANGER_TEXT_HOVER = "#f4b9ab"
WARNING_BG = "#11161e"            # was #221d13 (warm) — cold panel + amber outline
WARNING_BORDER = "#5a4c2e"
ROW_HIDDEN_BG = "#0d1219"
TOOLTIP_BG = "#0d1118"

# ---- shape / spacing (4-px сетка) ---------------------------------------
RADIUS = 0            # везде; 2 — только как глобальная замена, не смешивать
RADIUS_SM = 2         # опционально; по умолчанию не использовать
SIDEBAR_W = 232
PAGE_PAD_X = 28
PAGE_PAD_TOP = 22
BLOCK_GAP = 12
PANEL_PAD = 16
PANEL_PAD_LG = 20
ROW_H = 40
ROW_H_TALL = 56
BTN_H = 32
BTN_H_SM = 26
BTN_H_CTA = 40
INPUT_H = 32
GRID_GAP = 10
RAIL_W = 232

# ---- typography ---------------------------------------------------------
FONT_BODY = "Fira Sans"        # 400/500/600/700 — body, labels, numbers, inputs (OFL)
FONT_CAPS = "Exo 2"            # 500/600/700 (VF) — CAPS: sections, nav, buttons, tags, table header (OFL)
FONT_DISPLAY = "Forum"         # 400 — page title 28–30 / dialog title 20–22 / wordmark 21–22 (OFL)
FONT_WORDMARK = FONT_DISPLAY   # было "Cormorant SC" (удалён в 0.8.0)

#: QSS-стеки с fallback (Golos Text остаётся запасным sans'ом; покрывает «→»/«₽»).
STACK_BODY = f'"{FONT_BODY}", "Golos Text", "Segoe UI", sans-serif'
STACK_CAPS = f'"{FONT_CAPS}", "{FONT_BODY}", "Golos Text", "Segoe UI", sans-serif'
STACK_DISPLAY = f'"{FONT_DISPLAY}", "{FONT_BODY}", "Golos Text", "Segoe UI", serif'

#: шкала (px) — роли из ANALYSIS §2.2 / FONTS.md §5
TYPE_MICRO = 10.5      # table header / badge / nav section (только CAPS)
TYPE_CAPTION = 11.5    # hint / secondary / CAPS 11–12
TYPE_BODY = 13         # body, имена, поля
TYPE_LEAD = 15         # hero unit / lead
TYPE_TITLE = 20        # заголовок диалога (Forum 20–22)
TYPE_H1 = 30           # page title (Forum 28–30; дефолт 30)
TYPE_HERO = 42         # hero-число (Fira 42–44 / 600)
TYPE_HERO_SM = 26      # число-метрика (неделя/месяц)

TRACK_MICRO = 1.3      # table header
TRACK_CAPS = 1.6       # section caps
TRACK_BUTTON = 1.2     # кнопки
TRACK_H1 = 2.4         # page title
TRACK_NAV = 1.5        # nav / tabs
TRACK_HERO = -0.5      # hero-цифра

_FONTS_LOADED = False


def load_fonts() -> None:
    """Зарегистрировать вложенные шрифты (OFL) из ``assets/fonts/*.ttf``; идемпотентно.

    Грузит всё семейство: Fira Sans 4 начертания, Exo 2 VF, Forum Regular + Golos Text (fallback).
    """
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


def caps(text: str) -> str:
    """UPPERCASE-хелпер: QSS не умеет ``text-transform``; применять к коротким ярлыкам (<= 3–4 слов)."""
    return (text or "").upper()


def tabular_font(pixel_size: float = TYPE_BODY, weight: int = 600, family: str = FONT_BODY):
    """QFont для чисел: sans + табличные цифры (``tnum``). QSS этого не умеет.

    ``weight`` — 400/500/600/700 (Fira Sans); для hero/колонок/плиток использовать 600.
    """
    from PySide6.QtGui import QFont

    font = QFont(family)
    font.setPixelSize(int(round(pixel_size)))
    try:
        font.setWeight(QFont.Weight(int(weight)))
    except Exception:  # noqa: BLE001
        pass
    try:
        font.setFeature(QFont.Tag("tnum"), 1)
    except Exception:  # noqa: BLE001 — PySide6 < 6.7
        pass
    return font


try:
    from ..core.paths import assets_dir as _assets_dir

    _UI_DIR = (_assets_dir() / "ui").as_posix()
except Exception:  # noqa: BLE001
    _UI_DIR = "assets/ui"

_CHECK_URL = f"{_UI_DIR}/check.png"
_CHEVRON_URL = f"{_UI_DIR}/chevron.png"


def _tokens() -> dict[str, str]:
    """Все цвета/типографика/метрики, которые подставляет QSS-шаблон (``$TOKEN``)."""
    return {
        # surfaces
        "BG": BG,
        "BG_SIDEBAR": BG_SIDEBAR,
        "BG_PANEL": BG_PANEL,
        "BG_CARD": BG_CARD,
        "BG_CARD_HOVER": BG_CARD_HOVER,
        "BG_INPUT": BG_INPUT,
        "BG_HOVER": BG_HOVER,
        "BG_ACTIVE": BG_ACTIVE,
        "BG_OVERLAY": BG_OVERLAY,
        # lines / frames
        "BORDER": BORDER,
        "BORDER_SOFT": BORDER_SOFT,
        "BORDER_STRONG": BORDER_STRONG,
        "BORDER_GOLD_DIM": BORDER_GOLD_DIM,
        "BORDER_GOLD": BORDER_GOLD,
        "BORDER_GOLD_STRONG": BORDER_GOLD_STRONG,
        # gold
        "GOLD": GOLD,
        "GOLD_BRIGHT": GOLD_BRIGHT,
        "GOLD_TEXT_HOVER": GOLD_TEXT_HOVER,
        "GOLD_DISABLED": GOLD_DISABLED,
        "GOLD_DIM": GOLD_DIM,
        "GOLD_SURFACE": GOLD_SURFACE,
        "GOLD_SURFACE_HOVER": GOLD_SURFACE_HOVER,
        # text
        "TEXT": TEXT,
        "TEXT_DIM": TEXT_DIM,
        "TEXT_MUTED": TEXT_MUTED,
        "TEXT_FAINT": TEXT_FAINT,
        # semantic accents
        "GREEN": GREEN,
        "RED": RED,
        "BLUE": BLUE,
        "AMBER": AMBER,
        "CYAN": CYAN,
        "LISTED_BG": LISTED_BG,
        "LISTED_BG_HOVER": LISTED_BG_HOVER,
        "LISTED_BORDER": LISTED_BORDER,
        "LISTED_ACCENT": LISTED_ACCENT,
        # chart / rarity
        "CHART_BAR": CHART_BAR,
        "CHART_BAR_TODAY": CHART_BAR_TODAY,
        "CHART_GRID": CHART_GRID,
        "RARITY_GOLD": RARITY_GOLD,
        "RARITY_GOLD_BG": RARITY_GOLD_BG,
        "RARITY_GOLD_BORDER": RARITY_GOLD_BORDER,
        "RARITY_SILVER": RARITY_SILVER,
        "RARITY_SILVER_BG": RARITY_SILVER_BG,
        "RARITY_SILVER_BORDER": RARITY_SILVER_BORDER,
        "RARITY_BRONZE": RARITY_BRONZE,
        "RARITY_BRONZE_BG": RARITY_BRONZE_BG,
        "RARITY_BRONZE_BORDER": RARITY_BRONZE_BORDER,
        # state tints
        "SUCCESS_BG": SUCCESS_BG,
        "SUCCESS_BORDER": SUCCESS_BORDER,
        "DANGER_BG": DANGER_BG,
        "DANGER_BG_PRESSED": DANGER_BG_PRESSED,
        "DANGER_HOVER_BG": DANGER_HOVER_BG,
        "DANGER_BORDER": DANGER_BORDER,
        "DANGER_TEXT_HOVER": DANGER_TEXT_HOVER,
        "WARNING_BG": WARNING_BG,
        "WARNING_BORDER": WARNING_BORDER,
        "ROW_HIDDEN_BG": ROW_HIDDEN_BG,
        "TOOLTIP_BG": TOOLTIP_BG,
        # fonts / stacks
        "FONT_BODY": FONT_BODY,
        "FONT_DISPLAY": FONT_DISPLAY,
        "FONT_CAPS": FONT_CAPS,
        "FONT_WORDMARK": FONT_WORDMARK,
        "STACK_BODY": STACK_BODY,
        "STACK_CAPS": STACK_CAPS,
        "STACK_DISPLAY": STACK_DISPLAY,
        # typography scale
        "TYPE_MICRO": str(TYPE_MICRO),
        "TYPE_CAPTION": str(TYPE_CAPTION),
        "TYPE_BODY": str(TYPE_BODY),
        "TYPE_LEAD": str(TYPE_LEAD),
        "TYPE_TITLE": str(TYPE_TITLE),
        "TYPE_H1": str(TYPE_H1),
        "TYPE_HERO": str(TYPE_HERO),
        "TYPE_HERO_SM": str(TYPE_HERO_SM),
        "TRACK_MICRO": str(TRACK_MICRO),
        "TRACK_CAPS": str(TRACK_CAPS),
        "TRACK_BUTTON": str(TRACK_BUTTON),
        "TRACK_H1": str(TRACK_H1),
        "TRACK_NAV": str(TRACK_NAV),
        "TRACK_HERO": str(TRACK_HERO),
        # shape / spacing
        "RADIUS": str(RADIUS),
        "RADIUS_SM": str(RADIUS_SM),
        "SIDEBAR_W": str(SIDEBAR_W),
        "PAGE_PAD_X": str(PAGE_PAD_X),
        "PAGE_PAD_TOP": str(PAGE_PAD_TOP),
        "BLOCK_GAP": str(BLOCK_GAP),
        "PANEL_PAD": str(PANEL_PAD),
        "PANEL_PAD_LG": str(PANEL_PAD_LG),
        "ROW_H": str(ROW_H),
        "ROW_H_TALL": str(ROW_H_TALL),
        "BTN_H": str(BTN_H),
        "BTN_H_SM": str(BTN_H_SM),
        "BTN_H_CTA": str(BTN_H_CTA),
        "INPUT_H": str(INPUT_H),
        "GRID_GAP": str(GRID_GAP),
        "RAIL_W": str(RAIL_W),
        # assets
        "CHECK_URL": _CHECK_URL,
        "CHEVRON_URL": _CHEVRON_URL,
    }


# ============================================================ QSS (main window / global)
# Правила: radius 0, линии 1 px (2 px — только активный underline/полоса/CTA-кромка), без теней и
# свечений. Единственный градиент — сдержанная радиальная глубина корневой страницы (см. base).
# Золото — рамка/CAPS/цена/актив; крупные числа — off-white Fira 600 (tabular в Python).
_QSS_TEMPLATE = r"""
/* ---------- base ---------- */
* { font-family: $STACK_BODY; }
QWidget { color: $TEXT; font-size: ${TYPE_BODY}px; }
/* 0.8.0 round 2: one restrained depth layer — a radial gradient at the top-centre of the content
   area (#111923 -> #0c1118 -> #080b10). It lives on the QStackedWidget #root, because custom
   QWidget page subclasses (InventoryPage…AboutPage) do not paint a QSS background of their own
   without WA_StyledBackground; pages and their inner QWidget#page holders stay transparent, so
   there are no gradient patches inside scroll areas. Contrast drop is ≤2 units at the top. */
QWidget#root {
    background: qradialgradient(cx:0.5, cy:0.0, radius:0.95, fx:0.5, fy:0.0,
                                stop:0 #111923, stop:0.55 #0c1118, stop:1 #080b10);
}
QWidget#page { background: transparent; }
QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }

/* ---------- sidebar: shell / brand / sections / nav ---------- */
QFrame#sidebar { background: $BG_SIDEBAR; border: none; border-right: 1px solid $BORDER_SOFT; }
QLabel#brand {
    font-family: $STACK_DISPLAY; color: $GOLD_BRIGHT; font-size: 22px; font-weight: 400;
    letter-spacing: 1.5px;
}
QLabel#brandSub {
    font-family: $STACK_CAPS; color: $TEXT_MUTED; font-size: 10px; font-weight: 500;
    letter-spacing: 0.7px;
}
QLabel#navSection {
    font-family: $STACK_CAPS; color: $TEXT_MUTED; font-size: ${TYPE_MICRO}px; font-weight: 600;
    letter-spacing: 1.6px;
}
QPushButton#nav {
    background: transparent; border: none; border-left: 2px solid transparent;
    border-radius: ${RADIUS}px; padding: 0 12px; min-height: 36px; text-align: left;
    color: $TEXT_DIM; font-family: $STACK_CAPS; font-size: 12px; font-weight: 500;
    letter-spacing: ${TRACK_NAV}px;
}
QPushButton#nav:hover { background: $BG_HOVER; color: $TEXT; }
QPushButton#nav:pressed { background: $BG_ACTIVE; }
QPushButton#nav:focus { border-left: 2px solid $BORDER_GOLD; }
QPushButton#nav[active="true"] {
    background: $BG_ACTIVE; color: $GOLD_BRIGHT; border-left: 2px solid $GOLD; font-weight: 600;
}
QPushButton#nav:disabled { color: $TEXT_FAINT; }

QFrame#userChip { background: $BG_PANEL; border: 1px solid $BORDER; border-radius: ${RADIUS}px; }
QFrame#userChip:hover { background: $BG_CARD; border-color: $BORDER_GOLD; }
QFrame#userChip[active="true"] { background: $BG_CARD; border-color: $BORDER_GOLD_STRONG; }
QFrame#marketCard {
    background: $BG_PANEL; border: 1px solid $BORDER; border-left: 2px solid transparent;
    border-radius: ${RADIUS}px;
}
QFrame#marketCard:hover { background: $BG_CARD; border-color: $BORDER_GOLD; }
QFrame#marketCard[active="true"] {
    background: $BG_CARD; border-color: $BORDER_GOLD_STRONG; border-left: 2px solid $GOLD;
}
QFrame#profilePopup {
    background: $BG_CARD; border: 1px solid $BORDER_GOLD; border-radius: ${RADIUS}px;
}

/* ---------- buttons: secondary (base) / primary / ghost / danger ---------- */
QPushButton, QPushButton#secondary {
    background: $BG_CARD; border: 1px solid $BORDER; border-radius: ${RADIUS}px;
    padding: 0 14px; min-height: 30px; color: $TEXT;
    font-family: $STACK_CAPS; font-size: 12px; font-weight: 600; letter-spacing: 1.3px;
}
QPushButton:hover, QPushButton#secondary:hover {
    background: $BG_HOVER; border-color: $BORDER_GOLD; color: $GOLD_BRIGHT;
}
QPushButton:pressed, QPushButton#secondary:pressed { background: $BG_ACTIVE; border-color: $BORDER_GOLD; }
QPushButton:focus, QPushButton#secondary:focus { border-color: $GOLD_BRIGHT; }
QPushButton:disabled, QPushButton#secondary:disabled {
    background: transparent; border-color: $BORDER_SOFT; color: $TEXT_FAINT;
}

QPushButton#primary {
    background: $BG_CARD; border: 1px solid $BORDER_GOLD; border-bottom: 2px solid $GOLD;
    color: $GOLD_BRIGHT; font-weight: 700; letter-spacing: 1.5px; padding: 0 16px; min-height: 29px;
}
QPushButton#primary:hover {
    background: $GOLD_SURFACE; border-color: $BORDER_GOLD_STRONG;
    border-bottom: 2px solid $GOLD_BRIGHT; color: $GOLD_TEXT_HOVER;
}
QPushButton#primary:pressed {
    background: $GOLD_SURFACE_HOVER; border-color: $GOLD_BRIGHT;
    border-bottom: 2px solid $GOLD_BRIGHT; color: $GOLD_TEXT_HOVER;
}
QPushButton#primary:focus { border-color: $GOLD_BRIGHT; }
QPushButton#primary:disabled {
    background: transparent; border-color: $BORDER_GOLD_DIM;
    border-bottom: 1px solid $BORDER_GOLD_DIM; color: $GOLD_DISABLED;
}
QPushButton#primary[cta="true"] { min-height: 37px; font-size: 13px; letter-spacing: 1.6px; }

QPushButton#ghost {
    background: transparent; border: none; border-bottom: 2px solid transparent;
    border-radius: ${RADIUS}px; padding: 0 2px 4px 2px; min-height: 24px; color: $GOLD;
    font-family: $STACK_CAPS; font-size: 12px; font-weight: 600; letter-spacing: 1.3px;
}
QPushButton#ghost:hover { background: transparent; border-bottom: 2px solid $GOLD; color: $GOLD_BRIGHT; }
QPushButton#ghost:pressed {
    background: $GOLD_SURFACE; border-bottom: 2px solid $GOLD_BRIGHT; color: $GOLD_TEXT_HOVER;
}
QPushButton#ghost:focus { border-bottom: 2px solid $GOLD_BRIGHT; }
QPushButton#ghost:disabled, QPushButton#ghost:disabled:hover {
    background: transparent; border-bottom: 2px solid $BORDER; color: $TEXT_FAINT;
}

QPushButton#danger {
    background: transparent; border: 1px solid $DANGER_BORDER; border-radius: ${RADIUS}px;
    padding: 0 14px; min-height: 30px; color: $RED;
    font-family: $STACK_CAPS; font-size: 12px; font-weight: 600; letter-spacing: 1.3px;
}
QPushButton#danger:hover { background: $DANGER_BG; border-color: $RED; color: $DANGER_TEXT_HOVER; }
QPushButton#danger:pressed { background: $DANGER_BG_PRESSED; border-color: $RED; }
QPushButton#danger:focus { border-color: $RED; }
QPushButton#danger:disabled { background: transparent; border-color: $BORDER_SOFT; color: $TEXT_FAINT; }

/* ---------- inline buttons (rows / orders), 0.8.0 round 2 (critique W2) ----------
   Ghost-text: no frame, CAPS 11/600/+1.0, 20 px tall. Only #orderSold keeps a gold frame.
   Hover fills are COLD ($GOLD_SURFACE #1b2430 / $BG_ACTIVE #222a35). */
QPushButton#orderBtn, QPushButton#sellBtn, QPushButton#priceBtn {
    background: transparent; border: none; border-radius: ${RADIUS}px;
    padding: 3px 6px; min-height: 0px; color: $TEXT_DIM;
    font-family: $STACK_CAPS; font-size: 11px; font-weight: 600; letter-spacing: 1.0px;
}
QPushButton#orderBtn:hover, QPushButton#sellBtn:hover, QPushButton#priceBtn:hover {
    background: $GOLD_SURFACE; color: $GOLD_BRIGHT;
}
QPushButton#orderBtn:pressed, QPushButton#sellBtn:pressed, QPushButton#priceBtn:pressed {
    background: $BG_ACTIVE; color: $GOLD_TEXT_HOVER;
}
QPushButton#orderBtn:focus, QPushButton#sellBtn:focus, QPushButton#priceBtn:focus {
    background: $GOLD_SURFACE; color: $GOLD_BRIGHT;
}
QPushButton#orderBtn:disabled, QPushButton#sellBtn:disabled, QPushButton#priceBtn:disabled {
    background: transparent; color: $TEXT_FAINT;
}
QPushButton#orderSold {
    background: transparent; border: 1px solid $BORDER_GOLD_STRONG; border-radius: ${RADIUS}px;
    padding: 2px 9px; min-height: 0px; color: $GOLD_BRIGHT;
    font-family: $STACK_CAPS; font-size: 11px; font-weight: 600; letter-spacing: 1.0px;
}
QPushButton#orderSold:hover { background: $GOLD_SURFACE; border-color: $GOLD_BRIGHT; color: $GOLD_TEXT_HOVER; }
QPushButton#orderSold:pressed { background: $GOLD_SURFACE_HOVER; border-color: $GOLD_BRIGHT; }
QPushButton#orderSold:focus { border-color: $GOLD_BRIGHT; }
QPushButton#orderSold:disabled { border-color: $BORDER_GOLD_DIM; color: $GOLD_DISABLED; }
QPushButton#orderDanger {
    background: transparent; border: 1px solid transparent; border-radius: ${RADIUS}px;
    padding: 2px 6px; min-height: 0px; color: $RED;
    font-family: $STACK_CAPS; font-size: 11px; font-weight: 600; letter-spacing: 1.0px;
}
QPushButton#orderDanger:hover { background: $DANGER_HOVER_BG; border-color: $RED; color: $RED; }
QPushButton#orderDanger:pressed { background: $DANGER_BG_PRESSED; border-color: $RED; }
QPushButton#orderDanger:focus { border-color: $RED; }
QPushButton#orderDanger[armed="true"] {
    background: $DANGER_BG; border-color: $RED; color: $DANGER_TEXT_HOVER;
}
QPushButton#orderDanger:disabled { background: transparent; border-color: transparent; color: $TEXT_FAINT; }

/* ---------- link button (text link in caps) ---------- */
QPushButton#linkBtn {
    background: transparent; border: none; border-bottom: 1px solid transparent;
    border-radius: ${RADIUS}px; padding: 0 2px 2px 2px; min-height: 22px; color: $GOLD;
    font-family: $STACK_CAPS; font-size: 11px; font-weight: 600; letter-spacing: 1.1px;
}
QPushButton#linkBtn:hover { color: $GOLD_BRIGHT; border-bottom: 1px solid $GOLD; }
QPushButton#linkBtn:pressed { color: $GOLD_TEXT_HOVER; }
QPushButton#linkBtn:focus { border-bottom: 1px solid $GOLD_BRIGHT; }
QPushButton#linkBtn:disabled { color: $TEXT_FAINT; border-bottom-color: $BORDER_SOFT; }

/* ---------- toggles: chips / segments / tabs ---------- */
QPushButton#chip {
    background: transparent; border: 1px solid $BORDER; border-bottom: 2px solid transparent;
    border-radius: ${RADIUS}px; padding: 0 10px; min-height: 27px; color: $TEXT_DIM;
    font-family: $STACK_CAPS; font-size: 11px; font-weight: 600; letter-spacing: 1.0px;
}
QPushButton#chip:hover { background: $BG_HOVER; border-color: $BORDER_GOLD; color: $TEXT; }
QPushButton#chip:pressed { color: $GOLD_BRIGHT; }
QPushButton#chip[active="true"], QPushButton#chip:checked {
    background: $GOLD_SURFACE; border: 1px solid $GOLD; border-bottom: 2px solid $GOLD_BRIGHT;
    color: $GOLD_BRIGHT;
}
QPushButton#chip:focus { border-color: $GOLD_BRIGHT; }
QPushButton#chip:disabled { border-color: $BORDER_SOFT; color: $TEXT_FAINT; }

QPushButton#seg {
    background: transparent; border: 1px solid $BORDER; border-radius: ${RADIUS}px;
    padding: 0 12px; min-height: 26px; color: $TEXT_DIM;
    font-family: $STACK_CAPS; font-size: 11px; font-weight: 600; letter-spacing: 0.9px;
}
QPushButton#seg:hover { background: $BG_HOVER; border-color: $BORDER_GOLD; color: $TEXT; }
QPushButton#seg:pressed { color: $GOLD_BRIGHT; }
QPushButton#seg:checked {
    background: $GOLD_SURFACE; color: $GOLD_BRIGHT; border: 1px solid $GOLD;
}
QPushButton#seg:focus { border-color: $GOLD_BRIGHT; }
QPushButton#seg:disabled { border-color: $BORDER_SOFT; color: $TEXT_FAINT; }

QPushButton#tab {
    background: transparent; border: none; border-bottom: 2px solid transparent;
    border-radius: ${RADIUS}px; padding: 10px 14px 9px 14px; min-height: 0px; color: $TEXT_DIM;
    font-family: $STACK_CAPS; font-size: 12px; font-weight: 600; letter-spacing: 1.2px;
}
QPushButton#tab:hover { color: $TEXT; border-bottom: 2px solid $BORDER_GOLD; }
QPushButton#tab:pressed { color: $GOLD_BRIGHT; }
QPushButton#tab:focus { border-bottom: 2px solid $BORDER_GOLD_STRONG; }
QPushButton#tab[active="true"] { color: $GOLD_BRIGHT; border-bottom: 2px solid $GOLD; }
QPushButton#tab:disabled { color: $TEXT_FAINT; border-bottom-color: $BORDER_SOFT; }

/* ---------- inputs: QLineEdit / search / field / combo / spin ---------- */
QLineEdit {
    background: $BG_INPUT; color: $TEXT; border: 1px solid $BORDER; border-radius: ${RADIUS}px;
    padding: 0 10px; min-height: 30px; selection-background-color: $GOLD_SURFACE_HOVER;
    selection-color: $GOLD_BRIGHT; placeholder-text-color: $TEXT_MUTED;
    font-family: $STACK_BODY; font-size: ${TYPE_BODY}px;
}
QLineEdit:hover { border-color: $BORDER_GOLD; }
QLineEdit:focus { border-color: $GOLD_BRIGHT; }
QLineEdit:disabled { color: $TEXT_FAINT; border-color: $BORDER_SOFT; background: $BG_INPUT; }
QLineEdit#field {
    background: $BG_INPUT; color: $TEXT; border: 1px solid $BORDER; border-radius: ${RADIUS}px;
    padding: 0 10px; min-height: 30px; placeholder-text-color: $TEXT_MUTED;
}
QLineEdit#field:hover { border-color: $BORDER_GOLD; }
QLineEdit#field:focus { border-color: $GOLD_BRIGHT; }
QLineEdit#search {
    background: $BG_INPUT; color: $TEXT; border: 1px solid $BORDER_GOLD;
    border-bottom: 2px solid $GOLD; border-radius: ${RADIUS}px; padding: 0 34px 0 12px;
    min-height: 31px; selection-background-color: $GOLD_SURFACE_HOVER;
    selection-color: $GOLD_BRIGHT; placeholder-text-color: $TEXT_MUTED;
}
QLineEdit#search:hover { border-color: $BORDER_GOLD_STRONG; border-bottom: 2px solid $GOLD; }
QLineEdit#search:focus { border-color: $GOLD_BRIGHT; border-bottom: 2px solid $GOLD_BRIGHT; }
QLineEdit#search:disabled { color: $TEXT_FAINT; border-color: $BORDER_SOFT; }

QComboBox {
    background: $BG_INPUT; color: $GOLD; border: 1px solid $BORDER;
    border-bottom: 1px solid $BORDER_GOLD; border-radius: ${RADIUS}px;
    padding: 0 28px 0 10px; min-height: 30px;
    font-family: $STACK_CAPS; font-size: 12px; font-weight: 600; letter-spacing: 1.2px;
}
QComboBox:hover { border-color: $BORDER_GOLD_STRONG; border-bottom-color: $GOLD; }
QComboBox:focus { border-color: $GOLD_BRIGHT; border-bottom-color: $GOLD_BRIGHT; }
QComboBox:disabled { color: $TEXT_FAINT; border-color: $BORDER_SOFT; }
QComboBox::drop-down {
    border: none; width: 26px; subcontrol-origin: padding; subcontrol-position: center right;
}
QComboBox::down-arrow { image: url("$CHEVRON_URL"); width: 10px; height: 10px; }
QComboBox QAbstractItemView {
    background: $BG_CARD; color: $TEXT; border: 1px solid $BORDER_GOLD;
    border-radius: ${RADIUS}px; selection-background-color: $GOLD_SURFACE;
    selection-color: $GOLD_BRIGHT; outline: none; padding: 4px;
    font-family: $STACK_BODY; font-size: 12px;
}
QComboBox QAbstractItemView::item { padding: 7px 10px; min-height: 22px; }
QComboBox QAbstractItemView::item:hover { background: $BG_HOVER; color: $TEXT; }
QComboBox QAbstractItemView::item:selected { background: $GOLD_SURFACE; color: $GOLD_BRIGHT; }
QComboBox#sort { min-width: 170px; padding: 0 28px 0 10px; }

QSpinBox {
    background: $BG_INPUT; color: $TEXT; border: 1px solid $BORDER; border-radius: ${RADIUS}px;
    padding: 0 8px 0 10px; min-height: 30px; min-width: 90px;
    font-family: $STACK_BODY; font-size: ${TYPE_BODY}px;
    selection-background-color: $GOLD_SURFACE_HOVER; selection-color: $GOLD_BRIGHT;
}
QSpinBox:hover { border-color: $BORDER_GOLD; }
QSpinBox:focus { border-color: $GOLD_BRIGHT; }
QSpinBox:disabled { color: $TEXT_FAINT; border-color: $BORDER_SOFT; }
QSpinBox::up-button, QSpinBox::down-button { width: 0px; height: 0px; border: none; background: transparent; }
QSpinBox::up-arrow, QSpinBox::down-arrow { width: 0px; height: 0px; image: none; }

QCheckBox {
    color: $TEXT_DIM; spacing: 8px; font-family: $STACK_BODY; font-size: 12.5px;
}
QCheckBox:hover { color: $TEXT; }
QCheckBox:disabled { color: $TEXT_FAINT; }
QCheckBox::indicator {
    width: 16px; height: 16px; border: 1px solid $TEXT_MUTED;
    border-radius: ${RADIUS}px; background: $BG_INPUT;
}
QCheckBox::indicator:hover { border-color: $GOLD; }
QCheckBox::indicator:checked { background: $BG_INPUT; border: 1px solid $GOLD; image: url("$CHECK_URL"); }
QCheckBox:focus::indicator, QCheckBox::indicator:focus { border-color: $GOLD_BRIGHT; }
QCheckBox::indicator:disabled { border-color: $BORDER_SOFT; background: $BG_INPUT; }
QCheckBox::indicator:checked:disabled { border-color: $BORDER_SOFT; image: url("$CHECK_URL"); }

QSlider::groove:horizontal { height: 2px; background: $BORDER_STRONG; border-radius: ${RADIUS}px; }
QSlider::sub-page:horizontal { background: $GOLD; height: 2px; border-radius: ${RADIUS}px; }
QSlider::add-page:horizontal { background: $BORDER_STRONG; height: 2px; border-radius: ${RADIUS}px; }
QSlider::handle:horizontal {
    background: $BG_CARD; width: 10px; height: 10px; margin: -4px 0;
    border: 1px solid $GOLD_BRIGHT; border-radius: ${RADIUS}px;
}
QSlider::handle:horizontal:hover { background: $GOLD_BRIGHT; }
QSlider::handle:horizontal:pressed { background: $GOLD_BRIGHT; border-color: $GOLD_TEXT_HOVER; }
QSlider::handle:horizontal:disabled { background: $BG_PANEL; border-color: $BORDER_STRONG; }
QSlider::groove:horizontal:disabled { background: $BORDER; }
QSlider::sub-page:horizontal:disabled { background: $BORDER; }

QProgressBar {
    background: $BORDER_SOFT; border: none; border-radius: ${RADIUS}px;
    min-height: 4px; max-height: 4px; height: 4px; text-align: center; color: transparent;
}
QProgressBar::chunk { background: $GOLD; border-radius: ${RADIUS}px; }

/* ---------- panels: hero / rail / card / tile / rows ---------- */
#hero { background: $BG_PANEL; border: 1px solid $BORDER_GOLD; border-radius: ${RADIUS}px; }
#rail { background: $BG_PANEL; border: 1px solid $BORDER_GOLD; border-radius: ${RADIUS}px; }
#statTile { background: $BG_PANEL; border: 1px solid $BORDER; border-radius: ${RADIUS}px; }

QFrame#card { background: $BG_PANEL; border: 1px solid $BORDER; border-radius: ${RADIUS}px; }
QFrame#card[clickable="true"]:hover { background: $BG_PANEL; border-color: $BORDER_STRONG; }
QFrame#card[listed="true"] { background: $LISTED_BG; border: 1px solid $LISTED_BORDER; }
QFrame#card[selected="true"] { background: $GOLD_SURFACE; border: 1px solid $GOLD_BRIGHT; }
QFrame#card[listed="true"][selected="true"] { background: $GOLD_SURFACE; border: 1px solid $GOLD_BRIGHT; }

QFrame#tile { background: $BG_PANEL; border: 1px solid $BORDER_SOFT; border-radius: ${RADIUS}px; }
/* round 2 final: hover must be readable on the gradient page — one step lighter + a gold frame */
QFrame#tile:hover { background: $BG_CARD_HOVER; border-color: $BORDER_GOLD; }
QFrame#tile:focus { border-color: $GOLD_BRIGHT; }
QFrame#tile[listed="true"] {
    background: $LISTED_BG; border: 1px solid $LISTED_BORDER; border-left: 2px solid $LISTED_ACCENT;
}
QFrame#tile[listed="true"]:hover { background: $LISTED_BG_HOVER; border-color: $LISTED_BORDER; }
QFrame#tile[selected="true"] { background: $GOLD_SURFACE; border: 1px solid $GOLD_BRIGHT; }
QFrame#tile[selected="true"]:hover {
    background: $GOLD_SURFACE_HOVER; border-color: $GOLD_BRIGHT;
}
QFrame#tile[listed="true"][selected="true"] {
    background: $GOLD_SURFACE; border: 1px solid $GOLD_BRIGHT; border-left: 2px solid $GOLD_BRIGHT;
}
QFrame#tile[listed="true"][selected="true"]:hover {
    background: $GOLD_SURFACE_HOVER; border-color: $GOLD_BRIGHT; border-left: 2px solid $GOLD_BRIGHT;
}

QFrame#orderRow {
    background: transparent; border: none; border-bottom: 1px solid $BORDER_SOFT;
    border-radius: ${RADIUS}px;
}
QFrame#orderRow:hover { background: $BG_HOVER; }
QFrame#orderRow[state="hidden"] { background: $ROW_HIDDEN_BG; }
QFrame#orderRow[state="hidden"]:hover { background: $BG_HOVER; }

QFrame#row {
    background: transparent; border: none; border-bottom: 1px solid $BORDER_SOFT;
    border-radius: ${RADIUS}px;
}
QFrame#row:hover { background: $BG_HOVER; }
QFrame#row[listed="true"] { background: $LISTED_BG; border-left: 2px solid $LISTED_ACCENT; }
QFrame#row[listed="true"]:hover { background: $LISTED_BG_HOVER; }
QFrame#row[selected="true"] { background: $GOLD_SURFACE; border-left: 2px solid $GOLD_BRIGHT; }
QFrame#row[selected="true"]:hover { background: $GOLD_SURFACE_HOVER; }
QFrame#row[listed="true"][selected="true"] { background: $GOLD_SURFACE; border-left: 2px solid $GOLD_BRIGHT; }

#tableRow {
    background: transparent; border: none; border-bottom: 1px solid $BORDER_SOFT;
    border-radius: ${RADIUS}px;
}
#tableRow:hover { background: $BG_HOVER; }
#tableRow[listed="true"] { background: $LISTED_BG; border-left: 2px solid $LISTED_ACCENT; }
#tableRow[selected="true"] { background: $GOLD_SURFACE; border-left: 2px solid $GOLD_BRIGHT; }
#tableRow[listed="true"][selected="true"] { background: $GOLD_SURFACE; border-left: 2px solid $GOLD_BRIGHT; }

/* ---------- labels: display / caps / body / states ---------- */
QLabel#pageTitle {
    font-family: $STACK_DISPLAY; color: $GOLD_BRIGHT; font-size: ${TYPE_H1}px; font-weight: 400;
    letter-spacing: ${TRACK_H1}px;
}
QLabel#dialogTitle {
    font-family: $STACK_DISPLAY; color: $GOLD_BRIGHT; font-size: 22px; font-weight: 400;
    letter-spacing: 1.8px;
}
QLabel#title {
    font-family: $STACK_DISPLAY; color: $GOLD_BRIGHT; font-size: 22px; font-weight: 400;
    letter-spacing: 1.8px;
}
QLabel#pageSub { color: $TEXT_DIM; font-size: 12px; font-weight: 400; }
QLabel#subtitle { color: $TEXT_DIM; font-size: 12px; font-weight: 400; }
QLabel#field { color: $TEXT_DIM; font-size: 12px; font-weight: 400; }
QLabel#hint { color: $TEXT_MUTED; font-size: ${TYPE_CAPTION}px; font-weight: 400; }
QLabel#muted { color: $TEXT_MUTED; font-size: ${TYPE_CAPTION}px; font-weight: 400; }
QLabel#safety { color: $TEXT_MUTED; font-size: ${TYPE_CAPTION}px; font-weight: 400; }
QLabel#dim { color: $TEXT_DIM; font-size: 12px; }
QLabel#gold { color: $GOLD_BRIGHT; font-weight: 600; }
QLabel#notice { color: $GREEN; font-size: 12px; font-weight: 500; }
QLabel#error { color: $RED; font-size: 12px; font-weight: 500; }
QLabel#summary { color: $TEXT; font-size: ${TYPE_BODY}px; font-weight: 600; }
QLabel#status { color: $TEXT; font-size: ${TYPE_BODY}px; font-weight: 400; }

/* section caps: pages use #sectionCap (GOLD); #section — admin; #navSection — sidebar only */
/* #kicker — the small GOLD CAPS line above H1 / dialog title (chrome.kicker(), 10/600/+2.0) */
QLabel#kicker {
    font-family: $STACK_CAPS; color: $GOLD; font-size: 10px; font-weight: 600;
    letter-spacing: 2.0px;
}
QLabel#sectionCap, QLabel#section {
    font-family: $STACK_CAPS; color: $GOLD; font-size: 12px; font-weight: 600;
    letter-spacing: 1.7px;
}
#tableHead {
    background: transparent; color: $TEXT_DIM; border: none; border-bottom: 1px solid $BORDER;
    padding: 0 12px; min-height: 26px;
    font-family: $STACK_CAPS; font-size: 11px; font-weight: 600; letter-spacing: ${TRACK_MICRO}px;
}
QLabel#tileCaption {
    font-family: $STACK_CAPS; color: $TEXT_MUTED; font-size: 11px; font-weight: 600;
    letter-spacing: 1.5px;
}
QLabel#tileValue {
    font-family: $FONT_BODY; color: $TEXT; font-size: 22px; font-weight: 600; letter-spacing: 0px;
}
QLabel#tileUnit { font-family: $FONT_BODY; color: $TEXT_DIM; font-size: 13px; font-weight: 500; }
QLabel#heroValue {
    font-family: $FONT_BODY; color: $TEXT; font-size: ${TYPE_HERO}px; font-weight: 600;
    letter-spacing: 0px;
}
QLabel#heroUnit { font-family: $FONT_BODY; color: $TEXT_DIM; font-size: ${TYPE_LEAD}px; font-weight: 500; }
QLabel#metricValue {
    font-family: $FONT_BODY; color: $TEXT; font-size: ${TYPE_HERO_SM}px; font-weight: 600;
}

/* badge: прямоугольник 18–19 px, 1 px border, CAPS 10.5/600/+1.1; tone — dynamic property */
QLabel#badge {
    background: transparent; color: $TEXT_DIM; border: 1px solid $BORDER;
    border-radius: ${RADIUS}px; padding: 1px 6px;
    font-family: $STACK_CAPS; font-size: 11px; font-weight: 600; letter-spacing: 1.1px;
}
QLabel#badge[tone="muted"] { background: transparent; color: $TEXT_MUTED; border-color: $BORDER_SOFT; }
QLabel#badge[tone="listed"] { background: $LISTED_BG; color: $LISTED_ACCENT; border-color: $LISTED_BORDER; }
QLabel#badge[tone="success"] { background: $SUCCESS_BG; color: $GREEN; border-color: $SUCCESS_BORDER; }
QLabel#badge[tone="warning"] { background: $WARNING_BG; color: $AMBER; border-color: $WARNING_BORDER; }
QLabel#badge[tone="danger"] { background: $DANGER_BG; color: $RED; border-color: $DANGER_BORDER; }
QLabel#badge[tone="gold"] { background: $GOLD_SURFACE; color: $GOLD_BRIGHT; border-color: $BORDER_GOLD_STRONG; }

/* ---------- scrollbars: 8 px, handle 2–3 px GOLD_DIM, no arrows ---------- */
QScrollBar:vertical { background: transparent; width: 8px; margin: 0px; }
QScrollBar::handle:vertical {
    background: $GOLD_DIM; border-radius: ${RADIUS}px; min-height: 28px; margin: 0px 3px 0px 3px;
}
QScrollBar::handle:vertical:hover { background: $GOLD; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; border: none; background: none; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 8px; margin: 0px; }
QScrollBar::handle:horizontal {
    background: $GOLD_DIM; border-radius: ${RADIUS}px; min-width: 28px; margin: 3px 0px 3px 0px;
}
QScrollBar::handle:horizontal:hover { background: $GOLD; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; border: none; background: none; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }

/* ---------- tooltip / menu / popup ---------- */
QToolTip {
    background: $TOOLTIP_BG; color: $TEXT; border: 1px solid $BORDER_GOLD;
    border-radius: ${RADIUS}px; padding: 6px 9px;
    font-family: $STACK_BODY; font-size: 12px; font-weight: 400;
}
QMenu {
    background: $BG_CARD; color: $TEXT; border: 1px solid $BORDER_GOLD;
    border-radius: ${RADIUS}px; padding: 4px;
    font-family: $STACK_BODY; font-size: 12px;
}
QMenu::item { padding: 7px 12px; background: transparent; }
QMenu::item:selected { background: $GOLD_SURFACE; color: $GOLD_BRIGHT; }
QMenu::item:disabled { color: $TEXT_FAINT; }
QMenu::separator { height: 1px; background: $BORDER_SOFT; margin: 4px 6px; }
"""

QSS = Template(_QSS_TEMPLATE).substitute(_tokens())

# --------------------------------------------------------------------------- dialog / admin styles
# DIALOG_QSS = QSS + диалоговая панель. Заголовки/подписи/кнопки уже описаны в QSS;
# #priceBtn теперь общий inline-стиль (раньше дублировался здесь).
_DIALOG_EXTRA = r"""
QDialog { background: $BG_PANEL; border: 1px solid $BORDER_GOLD; }
QDialog QWidget#page, QDialog QWidget#root { background: transparent; }
QDialog QScrollArea > QWidget > QWidget { background: transparent; }
"""
DIALOG_QSS = QSS + Template(_DIALOG_EXTRA).substitute(_tokens())

# ADMIN_QSS = QSS + фон админ-окна (QWidget-окно без objectName; как в 0.7.x).
_ADMIN_EXTRA = r"""
QWidget { background: $BG; color: $TEXT; font-size: ${TYPE_BODY}px; }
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
