"""Settings page, About page and the profile popover (0.8.0 Warframe UI).

Оформление — по ``research/wf_ui_refs/ANALYSIS.md`` §5.5–5.6 и критике раунда 1 (B1/B4/B5/W1):
chrome.kicker / chrome.GoldRule / chrome.ChamferPanel (с локальным fallback), Forum CAPS H1,
табы ``#tab`` (CAPS, активный — золотой underline), плоские панели ``#card``, секции
``#sectionCap``, ghost/secondary/primary/danger-кнопки из ``theme.QSS``. Локальные роли
(``#aboutBrand``, ``#aboutVersion``, ``#popupName``, ``#journalBox``) объявлены в этом файле —
в ``theme.py`` их нет.

КАПС у кнопок/табов включается через ``QFont.Capitalization.AllUppercase`` (``_caps``), а не
заменой текста: тесты сверяют исходные ``.text()`` (``set_tab``, «Применить», «Инвентарь и учёт»,
«РАСХОЖДЕНИЯ (2)» и т.п.).
"""
from __future__ import annotations

import html
import re
import time
from typing import Any, Mapping, Optional

from PySide6.QtCore import QPointF, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core.config import HUD_OFFSET_MAX, HUD_OFFSET_MIN
from ..core.links import RELEASES_URL
from ..core.paths import app_data_dir, logs_dir
from . import theme
from .data import ERA_RU, prime_collection
from .stack_reconcile_dialog import stack_reconcile_status_text
from .upgrade_reconcile_dialog import upgrade_reconcile_status_text
from .equip_reconcile_dialog import equip_reconcile_status_text
from .profile_reconcile_dialog import profile_reconcile_status_text
from .foundry_reconcile_dialog import foundry_reconcile_status_text
from .retention_dialog import LedgerRetentionDialog, history_retention_status_text
from .ledger_details_dialog import LedgerDetailsDialog
from .theme import fmt_compact, fmt_int

#: Human descriptions of the wallet_v1 conflict reasons (shared with the report page).
WALLET_CONFLICT_RU = {
    "mismatch": "снимок не совпал с ожидаемым балансом",
    "ambiguous": "невозможно однозначно подтвердить операции",
    "no_anchor": "операции до первого снимка не подтверждены",
    "invalid_wallet": "запись кошелька повреждена — нужен новый снимок",
}


def wallet_conflict_text(reason: str) -> str:
    """Visible amber badge text for a wallet_v1 conflict (profile popup + report)."""
    reason = str(reason or "") or "unknown"
    return (
        f"Баланс платины не сверён · {reason}: "
        f"{WALLET_CONFLICT_RU.get(reason, 'нужна сверка снимка')}"
    )


def _card() -> QFrame:
    f = QFrame()
    f.setObjectName("card")
    return f


def _section_title(text: str) -> QLabel:
    """Секция страницы: Exo 2 12/600/+1.7 GOLD (``#sectionCap``).

    Раньше здесь стоял ``navSection`` (роль сайдбара, 11 px TEXT_MUTED). На ``#sectionCap``
    завязаны только визуальные ожидания; тесты ``objectName`` секций не проверяют
    (``navSection`` ищется лишь в сайдбаре).
    """
    lab = QLabel(text)
    lab.setObjectName("sectionCap")
    return lab


def _caps(widget: Any) -> Any:
    """Показать подпись КАПСОМ, не меняя ``.text()`` (на нём держатся тесты)."""
    try:
        font = widget.font()
        font.setCapitalization(QFont.Capitalization.AllUppercase)
        widget.setFont(font)
    except Exception:  # noqa: BLE001
        pass
    return widget


def _hairline(color: str = theme.BORDER_SOFT, height: int = 1) -> QFrame:
    """1 px разделитель/линейка цветом из темы (без локальных hex)."""
    line = QFrame()
    line.setFixedHeight(height)
    line.setStyleSheet(f"background: {color}; border: none;")
    return line


def _tone(label: QLabel, color: str, weight: int = 600) -> None:
    """Статусный цвет (GREEN/RED/AMBER/TEXT_DIM) — токен темы, задаётся состоянием."""
    label.setStyleSheet(f"color: {color}; font-weight: {weight};")


def _card_layout(
    margins: tuple[int, int, int, int] = (18, 16, 18, 16), spacing: int = 10
) -> tuple[QFrame, QVBoxLayout]:
    """Плоская панель ``#card`` (BG_PANEL + 1 px BORDER, radius 0) с типовыми полями."""
    card = _card()
    lay = QVBoxLayout(card)
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    return card, lay


def _kicker(text: str) -> QLabel:
    """Gold-CAPS kicker над H1 (0.8.0 round 2): общий ``chrome.kicker`` или локальный fallback."""
    try:
        from .chrome import kicker as _chrome_kicker

        lab = _chrome_kicker(text)
        if lab is not None:
            return lab
    except Exception:  # noqa: BLE001 - chrome.py появляется параллельно; fallback не должен падать
        pass
    lab = QLabel(theme.caps(text))
    lab.setObjectName("pageKicker")
    lab.setStyleSheet(
        f"color: {theme.GOLD}; font-family: {theme.STACK_CAPS}; font-size: 10px;"
        " font-weight: 600; letter-spacing: 2.0px;"
    )
    return lab


class _LocalGoldRule(QWidget):
    """Fallback для ``chrome.GoldRule``: 1 px BORDER_GOLD + 5 px ромб GOLD справа."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, ev: Any) -> None:  # noqa: N802
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            y = self.height() / 2.0
            w = self.width()
            p.setPen(QPen(QColor(theme.BORDER_GOLD), 1))
            p.drawLine(QPointF(0.0, y), QPointF(max(0.0, w - 9.0), y))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.GOLD))
            cx = w - 5.0
            r = 3.0
            p.drawPolygon(
                QPolygonF(
                    [QPointF(cx, y - r), QPointF(cx + r, y), QPointF(cx, y + r), QPointF(cx - r, y)]
                )
            )
        finally:
            p.end()


def _gold_rule() -> QWidget:
    """1 px золотая линейка под шапкой: ``chrome.GoldRule``, иначе локальная."""
    try:
        from .chrome import GoldRule as _ChromeGoldRule

        rule = _ChromeGoldRule()
        if rule is not None:
            return rule
    except Exception:  # noqa: BLE001
        pass
    return _LocalGoldRule()


def _gold_panel() -> QFrame:
    """Ведущая панель «О программе»: ``chrome.ChamferPanel`` (срез 8 px), иначе ``#hero``."""
    try:
        from .chrome import ChamferPanel as _ChamferPanel

        panel = _ChamferPanel()
        if panel is not None:
            return panel
    except Exception:  # noqa: BLE001
        pass
    hero = QFrame()
    hero.setObjectName("hero")
    return hero


def _add_page_header(
    root: QVBoxLayout,
    title: str,
    sub: str = "",
    *,
    sub_role: str = "pageSub",
    kicker_text: str = "Система",
) -> None:
    """Kicker → H1 (Forum CAPS) → sub → 1 px золотая линейка — как на других страницах."""
    if kicker_text:
        root.addWidget(_kicker(kicker_text))
        root.addSpacing(2)
    h1 = QLabel(theme.caps(title))
    h1.setObjectName("pageTitle")
    root.addWidget(h1)
    if sub:
        root.addSpacing(1)
        lab = QLabel(sub)
        lab.setObjectName(sub_role)
        lab.setWordWrap(True)
        root.addWidget(lab)
    root.addSpacing(5)
    root.addWidget(_gold_rule())
    root.addSpacing(3)


def _updates_text() -> str:
    """Честная строка про обновления (B4): без «Проверяю…» и «появится позже»."""
    return (
        f"Установлена версия {__version__}. Обновления ставятся вручную — "
        "скачай новый выпуск с GitHub Releases."
    )


def _link_button(title: str, url: str) -> QPushButton:
    """Кнопка-ссылка ``#linkBtn``: GOLD CAPS, курсор-рука, открывает *url* в браузере."""
    btn = _caps(QPushButton(title))
    btn.setObjectName("linkBtn")
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setToolTip(url)
    btn.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
    return btn


def _plural(n: int, one: str, few: str, many: str) -> str:
    """Русская форма числительного: 1 предмет / 2 предмета / 5 предметов."""
    try:
        k = abs(int(n)) % 100
    except (TypeError, ValueError):
        return many
    if 11 <= k <= 14:
        return many
    k %= 10
    if k == 1:
        return one
    if 2 <= k <= 4:
        return few
    return many


# ============================================================ 0.8.2 round 4 — журнал учёта (B1)
#: Частые ресурсы/валюты, которых нет в каталоге ``items`` (они не торгуются, поэтому
#: ``find_item_by_game_ref`` их не знает), но они регулярно попадают в журнал изменений.
#: Ключ — последний сегмент game ref'а; значения — названия из русской локализации игры.
_RESOURCE_NAMES_RU: dict[str, str] = {
    "OrokinCatalyst": "Катализатор Орокин",
    "OrokinReactor": "Реактор Орокин",
    "OrokinCatalystBlueprint": "Чертёж: Катализатор Орокин",
    "OrokinReactorBlueprint": "Чертёж: Реактор Орокин",
    "Tellurium": "Теллурий",
    "ArgonCrystal": "Аргон",
    "CodaWeaponBucks": "Жетоны Coda",
    "WeaponPrimaryArcaneUnlocker": "Разблокировщик арканов (основное оружие)",
    "WeaponSecondaryArcaneUnlocker": "Разблокировщик арканов (вторичное оружие)",
    "WeaponMeleeArcaneUnlocker": "Разблокировщик арканов (оружие ближнего боя)",
    "Forma": "Форма",
    "FormaStance": "Форма стойки",
    "FormaUmbra": "Форма Умбра",
    "Kuva": "Кува",
    "OrokinCell": "Ячейка Орокин",
    "Neurodes": "Нейроды",
    "Neurode": "Нейроды",
    "NeuralSensors": "Нейронные датчики",
    "NeuralSensor": "Нейронный датчик",
    "Morphics": "Морфиды",
    "Morphic": "Морфиды",
    "Nanospores": "Наноспоры",
    "Gallium": "Галлий",
    "Plastids": "Пластиды",
    "Plastid": "Пластиды",
    "PolymerBundle": "Полимерный пучок",
    "Ferrite": "Феррит",
    "Rubedo": "Рубедо",
    "Circuits": "Схемы",
    "AlloyPlate": "Пластины сплава",
    "Salvage": "Обломки",
    "ControlModule": "Модуль управления",
    "Fieldron": "Филдрон",
    "DetoniteInjector": "Инъектор детонита",
    "MutagenMass": "Масса мутагена",
    "SteelEssence": "Стальная эссенция",
    "RivenSplicer": "Ривен-сплайсер",
    "RivenIdentifier": "Идентификатор ривена",
    "NavCode": "Навигационный код",
    "DistillPoints": "Очки дистилляции",
}
_RESOURCE_NAMES_RU_CF = {k.casefold(): v for k, v in _RESOURCE_NAMES_RU.items()}

_CAMEL_LOWER_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z][a-z])")  # Coda|Pathocyst, 1999|Inf
_CAMEL_ACRONYM_RE = re.compile(r"(?<=[A-Z])(?=[A-Z][a-z])")  # CoH|Resource
_CAMEL_TAIL_CAPS_RE = re.compile(r"(?<=[a-z])(?=[A-Z]{1,4}$)")  # Item|A, Glyph|VIII
_CAMEL_TAIL_RE = re.compile(r"(?<=[a-z])(?=(?:I{1,3}|IV|V|VI{0,3}|IX|X)$)")  # Glyph|VI
_INTERNAL_PROJECTION_RE = re.compile(r"^T\d+VoidProjection", re.IGNORECASE)


def _split_camel(text: str) -> list[str]:
    """«CodaBubonicoCannon» → ['Coda', 'Bubonico', 'Cannon']; «CoHResource…» → CoH + слова."""
    s = _CAMEL_ACRONYM_RE.sub(" ", text)
    s = _CAMEL_LOWER_RE.sub(" ", s)
    s = _CAMEL_TAIL_CAPS_RE.sub(" ", s)
    s = _CAMEL_TAIL_RE.sub(" ", s)
    return [part for part in s.split() if part]


def _humanize_game_ref(ref: Any) -> str:
    """Fallback B1: человекочитаемое имя из последнего сегмента game ref'а.

    Вызывается только когда предмет не найден в ``items`` / ``relics`` / ``recipe_products``.
    ``CodaPathocyst`` → «Coda Pathocyst», ``1999InfShotgunWeapon`` → «1999 Inf Shotgun»,
    ``AvatarImageConqueraGlyphVI`` → «Аватар: Conquera VI», ``…/ConqueraBackground`` →
    «Фон: Conquera». Для совсем нечитаемых кодов (``T1VoidProjection…``, ``ZXQ_000``)
    возвращает ``''`` — вызывающий покажет «Неизвестный предмет», сырой ref останется в tooltip.
    """
    raw = str(ref or "").strip().replace("\\", "/")
    if not raw:
        return ""
    clean_raw = raw.split("?", 1)[0].split("#", 1)[0]
    if clean_raw.endswith("/"):
        return ""
    base = clean_raw.rsplit("/", 1)[-1]
    if not base or "_" in base or base.isdigit():
        return ""
    # Проекции реликов (T1VoidProjection…) без каталога реликвий не назвать — это код, не имя.
    if _INTERNAL_PROJECTION_RE.match(base):
        return ""
    ru = _RESOURCE_NAMES_RU_CF.get(base.casefold())
    if ru:
        return ru
    if base.startswith("AvatarImage"):
        rest = base[len("AvatarImage"):]
        words = [w for w in _split_camel(rest) if w not in ("Glyph", "Updated")]
        return f"Аватар: {' '.join(words)}" if words else "Аватар"
    if "/Backgrounds/" in raw or base.endswith("Background"):
        words = _split_camel(base)
        if len(words) > 1 and words[-1] == "Background":
            words = words[:-1]
        return f"Фон: {' '.join(words)}" if words else "Фон"
    if base.startswith("Title") and len(base) > 5 and base[5].isupper():
        words = _split_camel(base[5:])
        return f"Титул: {' '.join(words)}" if words else ""
    words = _split_camel(base)
    # хвосты-уточнения: «…Blueprint» → имя без Blueprint; «…Weapon» в конце можно отбросить
    if len(words) > 1 and words[-1] == "Blueprint":
        words = words[:-1]
    if len(words) > 2 and words[-1] == "Weapon":
        words = words[:-1]
    # «совсем нечитаемые»: одиночное слово без CamelCase (Foo, ZXQ, abc) — это код/заглушка,
    # а не имя; словарь ресурсов и Аватар/Фон обработаны выше. Имя = ≥2 слова CamelCase.
    if len(words) < 2:
        return ""
    return " ".join(words)


def _check_row(cb: QCheckBox) -> QWidget:
    """Строка настройки: чекбокс (15 px квадрат из QSS) + hairline под строкой."""
    row = QWidget()
    lay = QVBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(cb)
    lay.addSpacing(8)
    lay.addWidget(_hairline(theme.BORDER_SOFT))
    return row


def _bullet(text: str) -> QWidget:
    """Пункт списка: 4 px золотой квадрат + body 13 px TEXT (ANALYSIS §5.6)."""
    row = QWidget()
    h = QHBoxLayout(row)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(10)
    box = QWidget()
    bl = QVBoxLayout(box)
    bl.setContentsMargins(0, 7, 0, 0)
    bl.setSpacing(0)
    dot = QFrame()
    dot.setFixedSize(4, 4)
    dot.setStyleSheet(f"background: {theme.GOLD}; border: none;")
    bl.addWidget(dot)
    bl.addStretch(1)
    h.addWidget(box)
    lab = QLabel(text)
    lab.setWordWrap(True)
    h.addWidget(lab, 1)
    return row


_JOURNAL_EMPTY_HTML = (
    f'<span style="color: {theme.TEXT_MUTED}; font-size: 12px;">— пока пусто</span>'
)


def _journal_html(rows: list[tuple[str, str, str]]) -> str:
    """Журнал учёта компактной rich-text таблицей: ВРЕМЯ / ИЗМЕНЕНИЕ / ПРИЧИНА.

    ``rows`` — (время, html-изменение, html-причина); имена экранирует вызывающий.
    QLabel с таблицей нельзя включать wordWrap (иначе высота считается неверно).
    """
    # W4: шапка таблицы — 11 px TEXT_DIM (было 10.5 TEXT_MUTED — «пыль» на 1200 px)
    hd = (
        f"color: {theme.TEXT_DIM}; font-family: '{theme.FONT_CAPS}'; font-size: 11px;"
        " font-weight: 600; letter-spacing: 1.3px; padding: 0 14px 6px 0;"
    )
    td_time = f"color: {theme.TEXT_DIM}; font-size: 12px; padding: 4px 14px 4px 0;"
    td_change = f"color: {theme.TEXT}; font-size: 12px; padding: 4px 14px 4px 0;"
    td_why = f"color: {theme.TEXT_DIM}; font-size: 12px; padding: 4px 0;"
    out = [
        '<table width="100%" cellspacing="0" cellpadding="0">',
        "<tr>"
        f'<td width="60" style="{hd}">ВРЕМЯ</td>'
        f'<td style="{hd}">ИЗМЕНЕНИЕ</td>'
        f'<td width="210" style="{hd}">ПРИЧИНА</td>'
        "</tr>",
    ]
    for clock, change, why in rows:
        out.append(
            "<tr>"
            f'<td style="{td_time}">{clock}</td>'
            f'<td style="{td_change}">{change}</td>'
            f'<td style="{td_why}">{why}</td>'
            "</tr>"
        )
    out.append("</table>")
    return "".join(out)


# Локальные роли, которых нет в theme.py (отмечены в отчёте): бренд/версия в hero «О программе»
# (Forum 27 / Exo 10.5 CAPS) и компактные значения/подписи в узком ProfilePopup (360 px).
_ABOUT_QSS = (
    f"QLabel#aboutBrand {{ font-family: {theme.STACK_DISPLAY}; color: {theme.GOLD_BRIGHT};"
    " font-size: 27px; font-weight: 400; letter-spacing: 2.0px; }"
    f"QLabel#aboutVersion {{ font-family: {theme.STACK_CAPS}; color: {theme.GOLD};"
    " font-size: 10.5px; font-weight: 600; letter-spacing: 1.4px; }"
)

_POPUP_QSS = (
    f"QFrame#profilePopup QLabel#popupName {{ color: {theme.TEXT}; font-size: 17px; font-weight: 600; }}"
    "QFrame#profilePopup QLabel#tileValue { font-size: 18px; }"
    "QFrame#profilePopup QLabel#tileCaption { font-size: 10.5px; letter-spacing: 1.3px; }"
)


# --------------------------------------------------------------------------- profile popup
class ProfilePopup(QFrame):
    """Small panel under the user chip: nickname, MR, currencies, collection."""

    def __init__(self, window: Any, controller: Any) -> None:
        super().__init__(window, Qt.WindowType.Popup)
        self.setObjectName("profilePopup")
        # Каркас (#profilePopup: BG_CARD + 1 px BORDER_GOLD, radius 0) — из theme.QSS.
        # Локально только компактные роли для узкого поповера 360 px (18 px значения, 10.5 CAPS).
        self.setStyleSheet(_POPUP_QSS)
        self.setFixedWidth(360)
        self._controller = controller
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        self._name = QLabel("")
        self._name.setObjectName("popupName")
        head.addWidget(self._name)
        self._mr = QLabel("")
        self._mr.setObjectName("badge")
        self._mr.setProperty("tone", "gold")
        self._mr.setToolTip("Ранг мастерства аккаунта (PlayerLevel из AlecaFrame)")
        head.addWidget(self._mr, 0, Qt.AlignmentFlag.AlignVCenter)
        # 0.8.0 round 2: MR показываем один раз — бейджем у ника. _pc — алиас на тот же
        # QLabel (тесты читают pop._pc.text()); отдельной строки «РАНГ МАСТЕРСТВА ... MR 17» нет.
        self._pc = self._mr
        head.addStretch(1)
        lay.addLayout(head)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        self._vals: dict[str, QLabel] = {}
        tiles = [
            ("platinum", "Платина"),
            ("credits", "Кредиты"),
            ("ducats", "Дукаты"),
            ("endo", "Эндо"),
        ]
        for i, (key, title) in enumerate(tiles):
            tile = QFrame()
            tile.setObjectName("statTile")
            row = QHBoxLayout(tile)
            row.setContentsMargins(10, 8, 10, 8)
            row.setSpacing(8)
            ico = QLabel()
            ico.setFixedSize(26, 26)
            ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ico.setStyleSheet("background: transparent;")
            try:
                from .icons import currency_pixmap

                pm = currency_pixmap(key, 26)
                if pm is not None and not pm.isNull():
                    ico.setPixmap(pm)
            except Exception:
                pass
            row.addWidget(ico, 0, Qt.AlignmentFlag.AlignVCenter)
            tv = QVBoxLayout()
            tv.setSpacing(0)
            cap = QLabel(theme.caps(title))
            cap.setObjectName("tileCaption")
            val = QLabel("—")
            val.setObjectName("tileValue")
            tv.addWidget(cap)
            tv.addWidget(val)
            row.addLayout(tv, 1)
            self._vals[key] = val
            grid.addWidget(tile, i // 2, i % 2)
        lay.addLayout(grid)
        # Stage 7: visible amber wallet-reconciliation badge + explicit acknowledgement.
        self._wallet_warn = QLabel("")
        self._wallet_warn.setObjectName("walletWarn")
        self._wallet_warn.setWordWrap(True)
        self._wallet_warn.setTextFormat(Qt.TextFormat.RichText)
        self._wallet_warn.setStyleSheet(
            f"color: {theme.AMBER}; font-weight: 600; background: transparent;"
        )
        self._wallet_warn.setVisible(False)
        lay.addWidget(self._wallet_warn)
        self._btn_wallet_ack = QPushButton("Принять текущий баланс как новый якорь")
        self._btn_wallet_ack.setObjectName("linkBtn")
        self._btn_wallet_ack.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_wallet_ack.setStyleSheet(f"color: {theme.AMBER};")
        self._btn_wallet_ack.setVisible(False)
        self._btn_wallet_ack.clicked.connect(self._ack_wallet_conflict)
        lay.addWidget(self._btn_wallet_ack, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(_hairline(theme.BORDER_SOFT))

        self._prime_line = QLabel("")
        self._prime_line.setObjectName("hint")
        lay.addWidget(self._prime_line)

        self._stamp = QLabel("")
        self._stamp.setObjectName("hint")
        lay.addWidget(self._stamp)
        self._scalars_note = QLabel("")
        self._scalars_note.setObjectName("hint")
        self._scalars_note.setWordWrap(True)
        lay.addWidget(self._scalars_note)

    def _ack_wallet_conflict(self) -> None:
        fn = getattr(self._controller, "acknowledge_wallet_conflict", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.refresh()
        except Exception:  # noqa: BLE001
            pass

    def refresh(self) -> None:
        try:
            st = self._controller.status()
        except Exception:
            st = {}
        inv = st.get("inventory") or {}
        snap = getattr(self._controller, "snapshot", None)
        name = ""
        try:
            from .data import player_name

            name = player_name()
        except Exception:
            name = ""
        self._name.setText(name or "Игрок")
        lvl = inv.get("player_level")
        self._mr.setText(f"MR {int(lvl)}" if lvl else "MR —")
        self._vals["platinum"].setText(fmt_int(inv.get("platinum")))
        # 0.9.x: платина — живой кошелёк (снимок + операции), остальные валюты — снимок.
        try:
            p_src = str(inv.get("platinum_source") or "")
            p_conf = str(inv.get("platinum_confidence") or "")
            p_as_of = inv.get("platinum_as_of")
            p_when = (
                time.strftime("%d.%m %H:%M", time.localtime(int(p_as_of))) if p_as_of else ""
            )
            if p_src == "snapshot+pending":
                p_tip = "Платина: снимок инвентаря + операции после него"
            elif p_src == "manual_reconcile":
                p_tip = "Платина: подтверждена вручную (новый якорь на момент сверки)"
            elif p_src == "manual_reconcile+pending":
                p_tip = "Платина: ручной якорь + операции после него"
            elif p_src == "snapshot":
                p_tip = "Платина по последнему снимку инвентаря"
            elif p_src == "pending":
                p_tip = "Платина: снимок ещё не получен"
            else:
                p_tip = "Платина"
            if p_conf == "derived":
                p_tip += " (расчёт по операциям)"
            if p_when:
                p_tip += f" · на {p_when}"
            self._vals["platinum"].setToolTip(p_tip)
        except Exception:  # noqa: BLE001
            pass
        self._vals["credits"].setText(fmt_compact(inv.get("credits")))
        self._vals["ducats"].setText(fmt_int(inv.get("ducats")))
        endo = inv.get("endo")
        self._vals["endo"].setText(fmt_compact(endo))
        # Stage 7: credits/endo/ducats/MR are snapshot-only (not live) — label/tooltip
        # carry the snapshot time (scalars_as_of); platinum has its own live wallet
        # metadata (platinum_as_of/confidence).
        s_as_of = inv.get("scalars_as_of")
        try:
            s_ts = int(s_as_of) if s_as_of else 0
        except (TypeError, ValueError):
            s_ts = 0
        if s_ts > 0:
            s_when = time.strftime("%d.%m.%Y %H:%M", time.localtime(s_ts))
            scalar_note = f"из снимка от {s_when}"
        else:
            scalar_note = "дата снимка неизвестна"
        # Stage 11: per-field provenance may differ after a manual reconcile of one
        # field; use scalars_v1 when present, else the legacy common watermark.
        scalars_v1 = inv.get("scalars_v1")
        if not isinstance(scalars_v1, Mapping):
            scalars_v1 = {}

        def _field_note(field: str) -> str:
            entry = scalars_v1.get(field)
            if not isinstance(entry, Mapping):
                return scalar_note
            src = str(entry.get("source") or "")
            a = entry.get("as_of")
            try:
                a_ts = int(a) if a else 0
            except (TypeError, ValueError):
                a_ts = 0
            when = time.strftime("%d.%m.%Y %H:%M", time.localtime(a_ts)) if a_ts > 0 else ""
            if src == "manual_reconcile":
                return f"сверено вручную от {when}" if when else "сверено вручную"
            if when:
                return f"из снимка от {when}"
            return "дата снимка неизвестна"

        note_credits = _field_note("credits")
        note_ducats = _field_note("ducats")
        note_endo = _field_note("endo")
        note_level = _field_note("player_level")
        self._vals["credits"].setToolTip(f"Кредиты — {note_credits} (не live)")
        self._vals["ducats"].setToolTip(f"Дукаты — {note_ducats} (не live)")
        self._vals["endo"].setToolTip(
            (f"Эндо: {fmt_int(endo)} — " if endo is not None else "Эндо — ")
            + f"{note_endo} (FusionPoints, не live)"
        )
        self._mr.setToolTip(f"Ранг мастерства (PlayerLevel) — {note_level} (не live)")
        manual_any = any(
            isinstance(scalars_v1.get(f), Mapping)
            and str((scalars_v1.get(f) or {}).get("source") or "") == "manual_reconcile"
            for f in ("credits", "ducats", "endo", "player_level")
        )
        if manual_any:
            self._scalars_note.setText(
                f"Кредиты — {note_credits}; дукаты — {note_ducats}; эндо — {note_endo}; "
                f"MR — {note_level} (значения не live, только на момент); "
                "платина — по кошельку LedgerX."
            )
        else:
            self._scalars_note.setText(
                f"Кредиты, эндо, дукаты и MR — {scalar_note} (не live); "
                "платина — по кошельку LedgerX."
            )
        try:
            self._wallet_warn.setVisible(False)
            self._btn_wallet_ack.setVisible(False)
            conflict = bool(inv.get("wallet_conflict"))
            reason = str(inv.get("wallet_conflict_reason") or "")
            if conflict or reason:
                reason = reason or "unknown"
                self._wallet_warn.setText(wallet_conflict_text(reason))
                self._wallet_warn.setToolTip(
                    "Платина в снимке не сходится с кошельком. Подтверди текущий баланс "
                    "или дождись нового полного снимка инвентаря."
                )
                self._wallet_warn.setVisible(True)
                if "wallet_conflict_can_ack" in inv:
                    can_ack = bool(inv.get("wallet_conflict_can_ack"))
                else:
                    can_ack = reason != "invalid_wallet"
                self._btn_wallet_ack.setVisible(True)
                self._btn_wallet_ack.setEnabled(can_ack)
                self._btn_wallet_ack.setToolTip(
                    "Снять конфликт, сохранив текущий якорь, операции и историю."
                    if can_ack
                    else "Нужен новый полный снимок инвентаря: нет валидного якоря."
                )
        except Exception:  # noqa: BLE001
            pass
        self._pc.setText(f"MR {int(lvl)}" if lvl else "MR —")
        try:
            done, total = prime_collection(getattr(self._controller, "db", None), inv)
        except Exception:
            done, total = 0, 0
        self._prime_line.setText(f"Прайм-сетов собрано: {done} из {total}")
        ts = inv.get("fetched_at")
        stamp = time.strftime("%d.%m.%Y %H:%M", time.localtime(int(ts))) if ts else "—"
        p_source_now = inv.get("platinum_source")
        live_note = (
            " · платина с операциями" if p_source_now == "snapshot+pending" else ""
        )
        if p_source_now == "manual_reconcile":
            live_note = " · платина сверена вручную"
        self._stamp.setText(f"Снимок инвентаря · обновлено {stamp}{live_note}")

    def showEvent(self, ev: Any) -> None:  # noqa: N802
        super().showEvent(ev)
        self.refresh()


# --------------------------------------------------------------------------- settings page
class SettingsPage(QWidget):
    """All app settings + service actions (moved from the old window)."""

    def __init__(self, controller: Any, window: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._window = window
        self._selfcheck_dialog: Optional[Any] = None
        # 0.5.0: settings tabs + Tesseract management state
        self._tab = "main"
        self._tab_buttons: dict[str, QPushButton] = {}
        self._panels: dict[str, QWidget] = {}
        self._tess_confirm = False
        self._tess_downloading = False
        # Stage 13: manual history retention dialog/worker state.
        self._retention_dialog: Optional[Any] = None
        self._retention_busy = False
        self._retention_error = ""
        # Stage 14: read-only LedgerX data dialog (operations/jobs/instances).
        self._ledger_details_dialog: Optional[Any] = None
        # 0.8.2: скроллится ТОЛЬКО тело вкладки (см. _build), а шапка, табы и футер —
        # фиксированная рамка страницы: табы не уезжают за скроллом и не сжимаются.
        self._build()
        try:
            sig = getattr(controller, "tesseract_done", None)
            if sig is not None:
                sig.connect(self._on_tesseract_done)
        except Exception:
            pass
        try:
            sig = getattr(controller, "db_maintenance_done", None)
            if sig is not None:
                sig.connect(self._on_db_maintenance_done)
        except Exception:
            pass
        try:
            sig = getattr(controller, "ledger_retention_done", None)
            if sig is not None:
                sig.connect(self._on_ledger_retention_done)
        except Exception:
            pass
        try:
            sig = getattr(controller, "ledger_retention_preview_done", None)
            if sig is not None:
                sig.connect(self._on_ledger_retention_preview_done)
        except Exception:
            pass
        try:
            sig = getattr(controller, "inventory_changed", None)
            if sig is not None:
                sig.connect(self._on_controller_inventory_changed)
        except Exception:
            pass
        self.sync_from_config()

    #: 0.5.0: settings sections
    _TABS = [
        ("main", "Основные"),
        ("overlay", "Оверлей"),
        ("notify", "Оповещения"),
        ("ledger", "Инвентарь и учёт"),
        ("system", "Система"),
    ]

    @staticmethod
    def _hint(text: str) -> QLabel:
        lab = QLabel(text)
        lab.setObjectName("hint")
        lab.setWordWrap(True)
        return lab

    def _build(self, host: Optional[QWidget] = None) -> None:
        root = QVBoxLayout(host if host is not None else self)
        root.setContentsMargins(theme.PAGE_PAD_X, 18, theme.PAGE_PAD_X, 16)
        root.setSpacing(0)

        # 0.8.2: шапка, табы и футер — фиксированная рамка страницы (вне скролла); скроллится
        # только тело вкладки. Так табы не уезжают вверх при прокрутке и не сжимаются на
        # минимальном окне 1000×660, даже когда открыта самая высокая вкладка «Система».
        # Одна колонка на всю ширину контента 912 px (W11: как на других страницах).
        column = QWidget()
        column.setMaximumWidth(912)
        col = QVBoxLayout(column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        root.addWidget(column, 1)

        # Kicker → H1 «НАСТРОЙКИ» (Forum CAPS) → пояснение → золотая линейка с ромбом.
        # NB: test_page_subtitles_removed запрещает objectName "pageSub" в настройках,
        # поэтому подпись — #dim (тот же 12 px TEXT_DIM).
        _add_page_header(
            col,
            "Настройки",
            "Быстрые переключатели, оверлей, оповещения, учёт и система.",
            sub_role="dim",
            kicker_text="Система",
        )

        # 0.5.0: «нормальные настройки» — разделы вместо одной простыни.
        # 0.8.2: отдельный контейнер фиксированной высоты + fixed-height кнопки — layout
        # не может сжать/выдавить ряд табов (раньше #tab имел min-height: 0 из QSS).
        tab_bar = QWidget()
        tab_bar.setObjectName("settingsTabBar")
        tab_bar.setFixedHeight(35)
        tab_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        tab_row = QHBoxLayout(tab_bar)
        tab_row.setContentsMargins(0, 0, 0, 0)
        tab_row.setSpacing(2)
        for key, label in self._TABS:
            b = QPushButton(label)
            b.setObjectName("tab")
            _caps(b)  # КАПС без смены .text(): тесты сверяют исходные подписи
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(35)
            b.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            b.setProperty("active", key == self._tab)
            b.clicked.connect(lambda _=False, k=key: self.set_tab(k))
            self._tab_buttons[key] = b
            tab_row.addWidget(b)
        tab_row.addStretch(1)
        col.addWidget(tab_bar)
        col.addWidget(_hairline(theme.BORDER))  # hairline под рядом табов

        # Тело вкладок — единственная скроллируемая часть страницы (QScrollArea вокруг body).
        self._body_scroll = QScrollArea(self)
        self._body_scroll.setWidgetResizable(True)
        self._body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        body = QWidget()
        body.setObjectName("page")
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 12, 0, 0)
        bl.setSpacing(0)
        for key, _label in self._TABS:
            panel = QWidget()
            panel.setObjectName("page")
            pl = QVBoxLayout(panel)
            pl.setContentsMargins(0, 0, 0, 0)
            pl.setSpacing(12)
            self._panels[key] = panel
            self._build_panel(key, pl)
            panel.setVisible(key == self._tab)
            bl.addWidget(panel)
        self._body_scroll.setWidget(body)
        col.addWidget(self._body_scroll, 1)

        # Футер — фиксированная строка внизу страницы (всегда виден, не налезает на контент).
        col.addSpacing(8)
        ttl = getattr(controller_cfg(self._controller), "market_ttl_seconds", 45)
        self._version_label = QLabel(
            f"v{__version__} · цены обновляются раз в {ttl} с"
        )
        self._version_label.setObjectName("muted")
        col.addWidget(self._version_label)

    def _build_panel(self, key: str, pl: QVBoxLayout) -> None:
        if key == "main":
            self._build_main_panel(pl)
        elif key == "overlay":
            self._build_overlay_panel(pl)
        elif key == "notify":
            self._build_notify_panel(pl)
        elif key == "ledger":
            self._build_ledger_panel(pl)
        else:
            self._build_system_panel(pl)

    # ---- Основные -----------------------------------------------------------
    def _build_main_panel(self, pl: QVBoxLayout) -> None:
        cfg = controller_cfg(self._controller)
        c, l = _card_layout()
        l.addWidget(_section_title("БЫСТРЫЕ НАСТРОЙКИ"))
        self._autostart_cb = QCheckBox("Автозапуск HavvFrame при входе в Windows")
        self._autostart_cb.setChecked(bool(getattr(cfg, "autostart", False)))
        self._autostart_cb.toggled.connect(self._on_autostart_toggled)
        l.addWidget(_check_row(self._autostart_cb))
        self._quick_overlay_cb = QCheckBox("Оверлей реликвий на экране наград")
        self._quick_overlay_cb.setChecked(bool(getattr(cfg, "overlay_enabled", True)))
        self._quick_overlay_cb.toggled.connect(self._on_overlay_toggled)
        l.addWidget(_check_row(self._quick_overlay_cb))
        self._quick_notif_cb = QCheckBox("Оповещения")
        self._quick_notif_cb.setChecked(bool(getattr(cfg, "notifications_enabled", True)))
        self._quick_notif_cb.toggled.connect(self._on_notif_toggled)
        l.addWidget(_check_row(self._quick_notif_cb))
        self._quick_crossplay_cb = QCheckBox("Crossplay (консоли/мобильные — цены Warframe.Market)")
        self._quick_crossplay_cb.setChecked(bool(getattr(cfg, "crossplay", False)))
        self._quick_crossplay_cb.toggled.connect(self._on_crossplay_toggled)
        l.addWidget(_check_row(self._quick_crossplay_cb))
        l.addWidget(
            self._hint(
                "Быстрые переключатели дублируют настройки из разделов «Оверлей», «Оповещения» и "
                "«Система» — меняй где удобнее, они синхронизированы."
            )
        )
        pl.addWidget(c)

        # 0.8.0 round 2 (W1): «Состояние» — версия, режим учёта, путь данных/логов и быстрые действия,
        # чтобы вкладка не заканчивалась пустотой на пол-экрана.
        cs, ls = _card_layout()
        ls.addWidget(_section_title("СОСТОЯНИЕ"))
        self._state_version_label = QLabel(f"v{__version__}")
        self._state_version_label.setObjectName("summary")
        self._state_mode_label = QLabel("—")
        self._state_data_label = QLabel("—")
        self._state_logs_label = QLabel("—")
        state_rows = (
            ("Версия", self._state_version_label),
            ("Источник инвентаря", self._state_mode_label),
            ("Данные", self._state_data_label),
            ("Логи", self._state_logs_label),
        )
        for caption, value in state_rows:
            rw = QWidget()
            rv = QVBoxLayout(rw)
            rv.setContentsMargins(0, 0, 0, 0)
            rv.setSpacing(7)
            row = QHBoxLayout()
            row.setSpacing(12)
            cl = QLabel(caption)
            cl.setObjectName("field")
            cl.setFixedWidth(170)
            row.addWidget(cl)
            value.setObjectName(value.objectName() or "dim")
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row.addWidget(value, 1)
            rv.addLayout(row)
            rv.addWidget(_hairline(theme.BORDER_SOFT))
            ls.addWidget(rw)
        br = QHBoxLayout()
        br.setSpacing(8)
        self._btn_state_check = _caps(QPushButton("Проверить готовность"))
        self._btn_state_check.setObjectName("secondary")
        self._btn_state_check.clicked.connect(self.open_selfcheck_dialog)
        br.addWidget(self._btn_state_check)
        self._btn_state_logs = _caps(QPushButton("Открыть папку логов"))
        self._btn_state_logs.setObjectName("ghost")
        self._btn_state_logs.clicked.connect(self._open_logs)
        br.addWidget(self._btn_state_logs)
        br.addStretch(1)
        ls.addLayout(br)
        ls.addWidget(
            self._hint("Готовность проверит игру, распознавание экрана, учёт и Warframe.Market.")
        )
        pl.addWidget(cs)

        pl.addStretch(1)
        self._refresh_state_panel()

    # ---- Оверлей -------------------------------------------------------------
    def _build_overlay_panel(self, pl: QVBoxLayout) -> None:
        cfg = controller_cfg(self._controller)
        c1, l1 = _card_layout()
        l1.addWidget(_section_title("ОВЕРЛЕЙ"))
        self._overlay_cb = QCheckBox("Оверлей реликвий на экране наград")
        self._overlay_cb.setChecked(bool(getattr(cfg, "overlay_enabled", True)))
        self._overlay_cb.toggled.connect(self._on_overlay_toggled)
        l1.addWidget(_check_row(self._overlay_cb))
        self._overlay_state_label = QLabel("")
        self._overlay_state_label.setObjectName("hint")
        self._overlay_state_label.setWordWrap(True)
        l1.addWidget(self._overlay_state_label)
        l1.addWidget(
            self._hint(
                "Выключишь — плашки исчезнут, а награды перестанут записываться в журнал. "
                "Остальные разделы продолжат работать."
            )
        )
        pl.addWidget(c1)

        # 0.8.0 round 2 (W1): коротко о том, что именно появится на экране наград.
        ci, li = _card_layout(spacing=8)
        li.addWidget(_section_title("ЧТО ПОКАЗЫВАЕТ ОВЕРЛЕЙ"))
        for text in (
            "Цену каждой награды в платине — самый дешёвый онлайн-ордер Warframe.Market.",
            "Дукаты и подсказку, каких деталей не хватает для прайм-сета.",
            "Плашки видны только на экране наград и не перехватывают управление игрой.",
        ):
            li.addWidget(_bullet(text))
        pl.addWidget(ci)

        c2, l2 = _card_layout()
        l2.addWidget(_section_title("СДВИГ HUD"))
        h = QHBoxLayout()
        h.setSpacing(8)
        hl = QLabel("Сдвиг плашек:")
        hl.setObjectName("field")
        h.addWidget(hl)
        self._hud_x_spin = QSpinBox()
        self._hud_x_spin.setObjectName("hudOffsetX")
        self._hud_x_spin.setRange(HUD_OFFSET_MIN, HUD_OFFSET_MAX)
        self._hud_x_spin.setSingleStep(5)
        self._hud_x_spin.setSuffix(" px")
        self._hud_x_spin.setPrefix("X: ")
        self._hud_y_spin = QSpinBox()
        self._hud_y_spin.setObjectName("hudOffsetY")
        self._hud_y_spin.setRange(HUD_OFFSET_MIN, HUD_OFFSET_MAX)
        self._hud_y_spin.setSingleStep(5)
        self._hud_y_spin.setSuffix(" px")
        self._hud_y_spin.setPrefix("Y: ")
        self._hud_x_spin.setValue(int(getattr(cfg, "hud_offset_x", 0) or 0))
        self._hud_y_spin.setValue(int(getattr(cfg, "hud_offset_y", 0) or 0))
        self._hud_x_spin.valueChanged.connect(self._on_hud_offset_changed)
        self._hud_y_spin.valueChanged.connect(self._on_hud_offset_changed)
        h.addWidget(self._hud_x_spin)
        h.addWidget(self._hud_y_spin)
        self._btn_hud_reset = _caps(QPushButton("Сбросить"))
        self._btn_hud_reset.setObjectName("ghost")
        self._btn_hud_reset.clicked.connect(self._reset_hud_offset)
        h.addWidget(self._btn_hud_reset)
        h.addStretch(1)
        l2.addLayout(h)
        l2.addWidget(
            self._hint("Эталонные px 2560×1440; на твоём разрешении масштабируется автоматически.")
        )
        pl.addWidget(c2)
        pl.addStretch(1)

    # ---- Оповещения ----------------------------------------------------------
    def _build_notify_panel(self, pl: QVBoxLayout) -> None:
        cfg = controller_cfg(self._controller)
        c, l = _card_layout()
        l.addWidget(_section_title("ОПОВЕЩЕНИЯ"))
        self._notif_cb = QCheckBox("Оповещения HavvFrame")
        self._notif_cb.setChecked(bool(getattr(cfg, "notifications_enabled", True)))
        self._notif_cb.toggled.connect(self._on_notif_toggled)
        l.addWidget(_check_row(self._notif_cb))
        self._notif_state_label = QLabel("")
        self._notif_state_label.setObjectName("hint")
        self._notif_state_label.setWordWrap(True)
        l.addWidget(self._notif_state_label)
        l.addWidget(
            self._hint(
                "Информационные сообщения о том, что произошло в HavvFrame. Ошибки показываются "
                "всегда, даже когда оповещения выключены."
            )
        )
        pl.addWidget(c)

        # 0.8.0 round 2 (W1): что именно приходит в оповещениях и что показывается всегда.
        cn, ln = _card_layout(spacing=8)
        ln.addWidget(_section_title("ЧТО ПРИХОДИТ В ОПОВЕЩЕНИЯХ"))
        for text in (
            "Инвентарь обновлён, ордер на Warframe.Market выставлен или продан.",
            "Достигнута цель по платине за день, неделю или месяц.",
            "Ошибки и предупреждения — они показываются всегда, даже когда оповещения выключены.",
        ):
            ln.addWidget(_bullet(text))
        pl.addWidget(cn)

        # 0.8.0 round 2 (W1): где видно сообщения и на что не влияет выключатель.
        cg, lg = _card_layout(spacing=8)
        lg.addWidget(_section_title("ГДЕ ВИДНЫ ОПОВЕЩЕНИЯ"))
        for text in (
            "В сайдбаре под кнопкой «Запустить Warframe»: последнее сообщение заменяет предыдущее.",
            "Поверх игры оповещения не всплывают — HUD показывает только цены наград.",
            "Выключатель скрывает только информационные сообщения: инвентарь, учёт и цены "
            "продолжают обновляться.",
        ):
            lg.addWidget(_bullet(text))
        pl.addWidget(cg)

        pl.addStretch(1)

    # ---- Система -------------------------------------------------------------
    def _build_system_panel(self, pl: QVBoxLayout) -> None:
        cfg = controller_cfg(self._controller)

        # updates (0.8.0 round 2, B4): без фиктивной «проверки» — обновления ставятся вручную.
        cu, lu = _card_layout()
        lu.addWidget(_section_title("ОБНОВЛЕНИЯ"))
        self._updates_label = QLabel(_updates_text())
        self._updates_label.setObjectName("dim")
        self._updates_label.setWordWrap(True)
        self._updates_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lu.addWidget(self._updates_label)
        # M1: «GitHub Releases» в строке — теперь кликабельная ссылка (не _btn_updates).
        self._btn_releases = _link_button("GitHub Releases", RELEASES_URL)
        lu.addWidget(self._btn_releases, 0, Qt.AlignmentFlag.AlignLeft)
        pl.addWidget(cu)

        # OCR / Tesseract
        co, lo = _card_layout()
        lo.addWidget(_section_title("OCR И TESSERACT"))
        self._winocr_label = QLabel("")
        self._winocr_label.setObjectName("status")
        self._winocr_label.setWordWrap(True)
        lo.addWidget(self._winocr_label)
        self._tess_label = QLabel("")
        self._tess_label.setObjectName("status")
        self._tess_label.setWordWrap(True)
        lo.addWidget(self._tess_label)
        self._ocr_warn = QLabel("")
        self._ocr_warn.setObjectName("error")
        self._ocr_warn.setWordWrap(True)
        # длинная ошибка — блок с левой красной кромкой 2 px (ANALYSIS §5.5), без заливки-плашки
        self._ocr_warn.setStyleSheet(
            f"background: {theme.DANGER_BG}; border: none; border-left: 2px solid {theme.RED};"
            " padding: 8px 10px;"
        )
        self._ocr_warn.setVisible(False)
        lo.addWidget(self._ocr_warn)
        self._tess_cb = QCheckBox("Использовать Tesseract (запасной OCR)")
        self._tess_cb.setChecked(bool(getattr(cfg, "tesseract_enabled", True)))
        self._tess_cb.toggled.connect(self._on_tess_toggled)
        lo.addWidget(_check_row(self._tess_cb))
        tr = QHBoxLayout()
        tr.setSpacing(8)
        self._btn_tess_download = _caps(QPushButton("Скачать Tesseract (~48 МБ)"))
        self._btn_tess_download.setObjectName("secondary")
        self._btn_tess_download.setToolTip(
            "Скачает установщик Tesseract 5.4.0 (UB-Mannheim) и русскую модель (tessdata_fast)"
        )
        self._btn_tess_download.clicked.connect(self._tess_download_clicked)
        tr.addWidget(self._btn_tess_download)
        self._btn_tess_remove = _caps(QPushButton("Удалить Tesseract (~120 МБ)"))
        self._btn_tess_remove.setObjectName("danger")
        self._btn_tess_remove.setToolTip("Освободит ≈120 МБ; скачать обратно можно этой же кнопкой")
        self._btn_tess_remove.clicked.connect(self._tess_remove_clicked)
        tr.addWidget(self._btn_tess_remove)
        tr.addStretch(1)
        lo.addLayout(tr)
        self._tess_note = QLabel("")
        self._tess_note.setObjectName("hint")
        self._tess_note.setWordWrap(True)
        lo.addWidget(self._tess_note)
        lo.addWidget(
            self._hint(
                "Tesseract — запасной OCR, если в Windows нет русского языка OCR (ru-RU). Он вшит в "
                "сборку (~120 МБ). Можно удалить (место освободится) и скачать обратно: установщик "
                "UB-Mannheim 5.4.0 + rus.traineddata ставятся в папку данных HavvFrame. Выключатель "
                "Tesseract имеет смысл, только если Windows OCR найден."
            )
        )
        pl.addWidget(co)

        # game / crossplay
        cg, lg = _card_layout()
        lg.addWidget(_section_title("ИГРА"))
        g = QHBoxLayout()
        g.setSpacing(8)
        gl = QLabel("Папка Warframe:")
        gl.setObjectName("field")
        g.addWidget(gl)
        self._game_dir_edit = QLineEdit()
        self._game_dir_edit.setObjectName("field")
        self._game_dir_edit.setPlaceholderText("Путь к папке Warframe…")
        self._game_dir_edit.setText(str(getattr(cfg, "game_dir", "") or ""))
        self._game_dir_edit.editingFinished.connect(self._on_game_dir_edited)
        g.addWidget(self._game_dir_edit, 1)
        self._btn_game_browse = _caps(QPushButton("Обзор…"))
        self._btn_game_browse.setObjectName("secondary")
        self._btn_game_browse.clicked.connect(self._browse_game_dir)
        g.addWidget(self._btn_game_browse)
        self._btn_game_autodetect = _caps(QPushButton("Автоопределить"))
        self._btn_game_autodetect.setObjectName("ghost")
        self._btn_game_autodetect.clicked.connect(self._autodetect_game_dir)
        g.addWidget(self._btn_game_autodetect)
        lg.addLayout(g)
        lg.addWidget(
            self._hint(
                "Пусто — HavvFrame найдёт папку игры сам. Где лежит Warframe.x64.exe; "
                "применяется к кнопке «Запустить Warframe»."
            )
        )
        lg.addWidget(_hairline(theme.BORDER_SOFT))
        self._crossplay_cb = QCheckBox("Crossplay (консоли/мобильные — цены Warframe.Market)")
        self._crossplay_cb.setChecked(bool(getattr(cfg, "crossplay", False)))
        self._crossplay_cb.toggled.connect(self._on_crossplay_toggled)
        lg.addWidget(_check_row(self._crossplay_cb))
        pl.addWidget(cg)

        # service actions
        c3, l3 = _card_layout()
        l3.addWidget(_section_title("СЕРВИС"))
        a1 = QHBoxLayout()
        a1.setSpacing(8)
        self._btn_selfcheck = _caps(QPushButton("Проверить готовность"))
        self._btn_selfcheck.setObjectName("secondary")
        self._btn_selfcheck.clicked.connect(self.open_selfcheck_dialog)
        a1.addWidget(self._btn_selfcheck)
        self._btn_demo = _caps(QPushButton("Демо HUD"))
        self._btn_demo.setObjectName("ghost")
        self._btn_demo.clicked.connect(lambda: self._controller.run_demo())
        a1.addWidget(self._btn_demo)
        self._btn_logs = _caps(QPushButton("Открыть папку логов"))
        self._btn_logs.setObjectName("ghost")
        self._btn_logs.clicked.connect(self._open_logs)
        a1.addWidget(self._btn_logs)
        a1.addStretch(1)
        l3.addLayout(a1)
        a2 = QHBoxLayout()
        a2.setSpacing(8)
        self._btn_refresh = _caps(QPushButton("Обновить инвентарь"))
        self._btn_refresh.setObjectName("secondary")
        self._btn_refresh.clicked.connect(self._controller.refresh_inventory)
        a2.addWidget(self._btn_refresh)
        self._btn_import = _caps(QPushButton("Импорт JSON…"))
        self._btn_import.setObjectName("ghost")
        self._btn_import.clicked.connect(self._import_inventory)
        a2.addWidget(self._btn_import)
        a2.addStretch(1)
        l3.addLayout(a2)
        # Stage 7: online backup + full integrity check run in controller workers.
        a3 = QHBoxLayout()
        a3.setSpacing(8)
        self._btn_db_backup = _caps(QPushButton("Сохранить резервную копию…"))
        self._btn_db_backup.setObjectName("secondary")
        self._btn_db_backup.setToolTip(
            "Online-копия базы SQLite (включая незачекпоинченный WAL) в backups или выбранный файл"
        )
        self._btn_db_backup.clicked.connect(self._backup_database)
        a3.addWidget(self._btn_db_backup)
        self._btn_db_check = _caps(QPushButton("Проверить базу"))
        self._btn_db_check.setObjectName("ghost")
        self._btn_db_check.setToolTip(
            "Полная проверка целостности SQLite на временной копии; база не изменяется"
        )
        self._btn_db_check.clicked.connect(self._check_database)
        a3.addWidget(self._btn_db_check)
        a3.addStretch(1)
        l3.addLayout(a3)
        self._db_ops_label = QLabel("")
        self._db_ops_label.setObjectName("hint")
        self._db_ops_label.setWordWrap(True)
        self._db_ops_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        l3.addWidget(self._db_ops_label)
        pl.addWidget(c3)

        # dev
        c4, l4 = _card_layout(spacing=8)
        l4.addWidget(_section_title("ДЛЯ РАЗРАБОТКИ"))
        dev_row = QHBoxLayout()
        self._btn_admin = _caps(QPushButton("Админ-панель (для разработки)"))
        self._btn_admin.setObjectName("ghost")
        self._btn_admin.setToolTip("Старое окно статуса/настроек: Ctrl+Shift+A")
        self._btn_admin.clicked.connect(self._open_admin)
        dev_row.addWidget(self._btn_admin)
        dev_row.addStretch(1)
        l4.addLayout(dev_row)
        l4.addWidget(
            self._hint("Админ-панель открывается также по Ctrl+Shift+A из любого места окна.")
        )
        pl.addWidget(c4)

        pl.addStretch(1)
        self.refresh_system_status()

    # ------------------------------------------------------------------ 0.5.0 handlers
    def set_tab(self, key: str) -> None:
        if key not in self._panels:
            return
        self._reset_ledger_clear_confirm()
        self._close_retention_dialog()
        self._close_ledger_details_dialog()
        self._tab = key
        for k, panel in self._panels.items():
            panel.setVisible(k == key)
        for k, b in self._tab_buttons.items():
            b.setProperty("active", k == key)
            b.style().unpolish(b)
            b.style().polish(b)
        # 0.8.2: каждая вкладка открывается с начала — не наследуем чужой scroll-offset
        # (иначе шапка/табы могли остаться за верхней кромкой, а контент — с середины).
        try:
            self._body_scroll.verticalScrollBar().setValue(0)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _set_cb(cb: Any, value: bool) -> None:
        try:
            if cb.isChecked() != bool(value):
                cb.blockSignals(True)
                cb.setChecked(bool(value))
                cb.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass

    def _refresh_toggles_from_config(self) -> None:
        cfg = controller_cfg(self._controller)
        fn = getattr(self._controller, "autostart_enabled", None)
        try:
            auto = bool(fn()) if callable(fn) else bool(getattr(cfg, "autostart", False))
        except Exception:  # noqa: BLE001
            auto = bool(getattr(cfg, "autostart", False))
        self._set_cb(self._autostart_cb, auto)
        ov = bool(getattr(cfg, "overlay_enabled", True))
        self._set_cb(self._overlay_cb, ov)
        self._set_cb(self._quick_overlay_cb, ov)
        nt = bool(getattr(cfg, "notifications_enabled", True))
        self._set_cb(self._notif_cb, nt)
        self._set_cb(self._quick_notif_cb, nt)
        cp = bool(getattr(cfg, "crossplay", False))
        self._set_cb(self._crossplay_cb, cp)
        self._set_cb(self._quick_crossplay_cb, cp)
        # 0.8.0 round 2: статус-строки «что сейчас» в «Оверлее» и «Оповещениях».
        try:
            self._overlay_state_label.setText(
                "Сейчас: оверлей включён — плашки появятся на экране наград."
                if ov
                else "Сейчас: оверлей выключен — плашек на экране наград не будет."
            )
            _tone(self._overlay_state_label, theme.GREEN if ov else theme.TEXT_DIM)
            self._notif_state_label.setText(
                "Сейчас: оповещения включены."
                if nt
                else "Сейчас: оповещения выключены — останутся только ошибки."
            )
            _tone(self._notif_state_label, theme.GREEN if nt else theme.TEXT_DIM)
        except Exception:  # noqa: BLE001
            pass
        self._refresh_state_panel()

    def _refresh_state_panel(self) -> None:
        """Обновить панель «СОСТОЯНИЕ» в «Основных»: режим учёта + пути данных/логов."""
        try:
            cfg = controller_cfg(self._controller)
            mode = ""
            fn = getattr(self._controller, "inventory_mode", None)
            if callable(fn):
                mode = str(fn() or "")
            if not mode:
                mode = str(getattr(cfg, "inventory_mode", "alecaframe") or "alecaframe")
            self._state_mode_label.setText(
                "Встроенный учёт (LedgerX)" if mode == "ledgerx" else "AlecaFrame"
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            data = str(app_data_dir())
            logs = str(logs_dir())
            self._state_data_label.setText(data)
            self._state_data_label.setToolTip(data)
            self._state_logs_label.setText(logs)
            self._state_logs_label.setToolTip(logs)
        except Exception:  # noqa: BLE001
            pass

    def _on_autostart_toggled(self, checked: bool) -> None:
        fn = getattr(self._controller, "set_autostart", None)
        if callable(fn):
            try:
                fn(bool(checked))
            except Exception:  # noqa: BLE001
                pass
        self._refresh_toggles_from_config()

    def _on_overlay_toggled(self, checked: bool) -> None:
        cfg = controller_cfg(self._controller)
        if bool(getattr(cfg, "overlay_enabled", True)) != bool(checked):
            fn = getattr(self._controller, "set_overlay_enabled", None)
            if callable(fn):
                try:
                    fn(bool(checked))
                except Exception:  # noqa: BLE001
                    pass
        self._refresh_toggles_from_config()

    def _on_crossplay_toggled(self, checked: bool) -> None:
        cfg = controller_cfg(self._controller)
        if bool(getattr(cfg, "crossplay", False)) != bool(checked):
            fn = getattr(self._controller, "set_crossplay", None)
            if callable(fn):
                try:
                    fn(bool(checked))
                except Exception:  # noqa: BLE001
                    pass
        self._refresh_toggles_from_config()

    def _on_notif_toggled(self, checked: bool) -> None:
        cfg = controller_cfg(self._controller)
        if bool(getattr(cfg, "notifications_enabled", True)) != bool(checked):
            fn = getattr(self._controller, "set_notifications_enabled", None)
            if callable(fn):
                try:
                    fn(bool(checked))
                except Exception:  # noqa: BLE001
                    pass
        self._refresh_toggles_from_config()

    def _on_tess_toggled(self, checked: bool) -> None:
        fn = getattr(self._controller, "set_tesseract_enabled", None)
        if callable(fn):
            try:
                fn(bool(checked))
            except Exception:  # noqa: BLE001
                pass
        self.refresh_system_status()

    # ---- Инвентарь и учёт (0.6.0 LedgerX) --------------------------------------
    def _build_ledger_panel(self, pl: QVBoxLayout) -> None:
        c, l = _card_layout()
        l.addWidget(_section_title("ИНВЕНТАРЬ И УЧЁТ"))

        row = QHBoxLayout()
        row.setSpacing(10)
        cap = QLabel("Источник инвентаря:")
        cap.setObjectName("field")
        row.addWidget(cap)
        self._inv_mode_box = QComboBox()
        self._inv_mode_box.addItem("AlecaFrame (рекомендуется)", "alecaframe")
        self._inv_mode_box.addItem("Встроенный учёт (LedgerX)", "ledgerx")
        self._inv_mode_box.setMinimumWidth(280)
        self._inv_mode_box.setToolTip(
            "Откуда брать инвентарь: из кэша AlecaFrame или из встроенного учёта HavvFrame (LedgerX)."
        )
        _caps(self._inv_mode_box)
        self._inv_mode_box.currentIndexChanged.connect(self._on_inv_mode_changed)
        row.addWidget(self._inv_mode_box)
        row.addStretch(1)
        l.addLayout(row)
        l.addWidget(_hairline(theme.BORDER_SOFT))

        self._ledger_cb = QCheckBox("Вести учёт изменений в фоне (рекомендуется)")
        self._ledger_cb.setChecked(True)
        self._ledger_cb.setToolTip(
            "Учёт ведётся всегда, даже когда активна AlecaFrame — чтобы переключение источника "
            "было мгновенным и без устаревших данных."
        )
        self._ledger_cb.toggled.connect(self._on_ledger_toggled)
        l.addWidget(_check_row(self._ledger_cb))

        # Stage 19B: opt-in automatic background OCR monitor for LedgerX stacks
        # (off by default; only meaningful while LedgerX is the active source).
        self._ocr_auto_monitor_cb = QCheckBox(
            "Автоматически отслеживать инвентарь (OCR)"
        )
        self._ocr_auto_monitor_cb.setChecked(False)
        self._ocr_auto_monitor_cb.setToolTip(
            "Фоновый OCR-монитор стеков и реликвий LedgerX: при открытии инвентаря "
            "или экрана реликвий Warframe снимает только изменившиеся кадры и копит "
            "наблюдения. Надёжные наблюдения (две разные сессии, правдоподобное "
            "количество) и надёжные новые известные Prime-чертежи и части могут "
            "применяться автоматически; спорные, неоднозначные и остальные новые "
            "позиции — вручную в «Сверить стеки». Нераспознанные OCR-тексты тоже "
            "собираются там для ручного поиска по каталогу. Работает только в LedgerX."
        )
        self._ocr_auto_monitor_cb.toggled.connect(self._on_ocr_auto_monitor_toggled)
        l.addWidget(_check_row(self._ocr_auto_monitor_cb))
        self._ocr_auto_monitor_hint = QLabel("")
        self._ocr_auto_monitor_hint.setObjectName("hint")
        self._ocr_auto_monitor_hint.setWordWrap(True)
        l.addWidget(self._ocr_auto_monitor_hint)

        # Stage 21: apply only reliable OCR observations automatically (on by
        # default; meaningful only while the monitor is enabled in LedgerX).
        self._ocr_auto_apply_cb = QCheckBox(
            "Автоматически применять надёжные OCR-наблюдения"
        )
        self._ocr_auto_apply_cb.setChecked(True)
        self._ocr_auto_apply_cb.setToolTip(
            "После обычного закрытия экрана инвентаря или реликвий применяет к LedgerX "
            "только наблюдения, подтверждённые минимум в двух разных сессиях и "
            "правдоподобные по количеству (не более чем в 3 раза + 10). Спорные и "
            "неоднозначные строки не применяются — их можно сверить в «Сверить стеки». "
            "Надёжные новые известные Prime-чертежи и части, распознанные OCR в двух "
            "разных сессиях, тоже добавляются автоматически; остальные новые позиции "
            "ждут ручного подтверждения."
        )
        self._ocr_auto_apply_cb.toggled.connect(self._on_ocr_auto_apply_toggled)
        l.addWidget(_check_row(self._ocr_auto_apply_cb))
        self._ocr_auto_apply_hint = QLabel("")
        self._ocr_auto_apply_hint.setObjectName("hint")
        self._ocr_auto_apply_hint.setWordWrap(True)
        l.addWidget(self._ocr_auto_apply_hint)

        self._aleca_status_label = QLabel("")
        self._aleca_status_label.setObjectName("hint")
        self._aleca_status_label.setWordWrap(True)
        l.addWidget(self._aleca_status_label)
        self._ledger_status_label = QLabel("")
        self._ledger_status_label.setObjectName("hint")
        self._ledger_status_label.setWordWrap(True)
        l.addWidget(self._ledger_status_label)
        # Stage 8: last manual stack confirmation — with the explicit «только стеки»
        # coverage caveat (never presented as a full inventory check).
        self._stack_reconcile_label = QLabel("Стеки вручную не сверялись.")
        self._stack_reconcile_label.setObjectName("hint")
        self._stack_reconcile_label.setWordWrap(True)
        l.addWidget(self._stack_reconcile_label)
        # Stage 9: last manual upgrade/ranks confirmation — only upgrade-ranks
        # (no rivens); never presented as a full inventory check.
        self._upgrade_reconcile_label = QLabel("Моды и ранги вручную не сверялись.")
        self._upgrade_reconcile_label.setObjectName("hint")
        self._upgrade_reconcile_label.setWordWrap(True)
        l.addWidget(self._upgrade_reconcile_label)
        # Stage 10: last manual equipment confirmation — only aggregate built-instance
        # counts (no XP/instances/mods/foundry); never a full inventory check.
        self._equip_reconcile_label = QLabel("Оборудование вручную не сверялось.")
        self._equip_reconcile_label.setObjectName("hint")
        self._equip_reconcile_label.setWordWrap(True)
        l.addWidget(self._equip_reconcile_label)
        # Stage 11: last manual currency/profile confirmation — numeric fields only.
        self._profile_reconcile_label = QLabel("Валюты и профиль вручную не сверялись.")
        self._profile_reconcile_label.setObjectName("hint")
        self._profile_reconcile_label.setWordWrap(True)
        l.addWidget(self._profile_reconcile_label)
        # Stage 12: last manual foundry/pending confirmation — aggregated blueprint
        # orders only (no job ids/ItemIds, no ingredients/results); never a full check.
        self._foundry_reconcile_label = QLabel("Кузница вручную не сверялась.")
        self._foundry_reconcile_label.setObjectName("hint")
        self._foundry_reconcile_label.setWordWrap(True)
        l.addWidget(self._foundry_reconcile_label)
        pl.addWidget(c)

        # 0.8.0 round 2 (W1/B5): 2–3 строки по-человечески + «Подробнее (LedgerX)» с деталями.
        c2, l2 = _card_layout(spacing=8)
        l2.addWidget(_section_title("ЧТО ТАКОЕ LEDGERX"))
        short = QLabel(
            "LedgerX — встроенный учёт HavvFrame: он ведёт историю изменений инвентаря и "
            "продолжает работать, даже если AlecaFrame недоступен. Награды за релики, сверка "
            "и ручные правки попадают в журнал."
        )
        short.setWordWrap(True)
        short.setObjectName("dim")
        l2.addWidget(short)
        self._ledger_details_open = False
        self._ledger_details = QWidget()
        dl = QVBoxLayout(self._ledger_details)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(8)
        for text in (
            "Зачем: если AlecaFrame сломается или перестанет отвечать, переключаешься на встроенный "
            "учёт и продолжаешь работать. Крафт, трейды и покупки пока не учитываются, поэтому "
            "данные могут быть неполными.",
            "Как это работает: награды за релики берутся из журнала игры (EE.log), инвентарь — из "
            "кэша AlecaFrame или импорта. Сверка сравнивает последнее сохранение с учётом; если "
            "AlecaFrame не отвечает, вверху окна появится баннер с кнопкой «Перейти на LedgerX».",
        ):
            lab = QLabel(text)
            lab.setWordWrap(True)
            lab.setObjectName("hint")
            dl.addWidget(lab)
        self._ledger_details.setVisible(False)
        l2.addWidget(self._ledger_details)
        self._btn_ledger_more = _caps(QPushButton("Подробнее (LedgerX)"))
        self._btn_ledger_more.setObjectName("linkBtn")
        self._btn_ledger_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ledger_more.setToolTip("Как устроен встроенный учёт и что он пока не умеет")
        self._btn_ledger_more.clicked.connect(self._toggle_ledger_details)
        more_row = QHBoxLayout()
        more_row.setContentsMargins(0, 0, 0, 0)
        more_row.addWidget(self._btn_ledger_more)
        more_row.addStretch(1)
        l2.addLayout(more_row)
        pl.addWidget(c2)

        c3, l3 = _card_layout(spacing=8)
        l3.addWidget(_section_title("ЖУРНАЛ ИЗМЕНЕНИЙ"))
        # Контейнер лога: BG_INPUT + 1 px BORDER_SOFT, radius 0 (локальная роль #journalBox).
        self._journal_box = QFrame()
        self._journal_box.setObjectName("journalBox")
        self._journal_box.setStyleSheet(
            f"QFrame#journalBox {{ background: {theme.BG_INPUT}; border: 1px solid {theme.BORDER_SOFT};"
            " border-radius: 0; }"
        )
        jl = QVBoxLayout(self._journal_box)
        jl.setContentsMargins(12, 8, 12, 8)
        jl.setSpacing(0)
        self._ledger_events_label = QLabel(_JOURNAL_EMPTY_HTML)
        self._ledger_events_label.setTextFormat(Qt.TextFormat.RichText)
        self._ledger_events_label.setWordWrap(False)  # таблица сама тянется на 100% ширины
        jl.addWidget(self._ledger_events_label)
        l3.addWidget(self._journal_box)
        data_row = QHBoxLayout()
        data_row.setContentsMargins(0, 0, 0, 0)
        self._btn_ledger_data = _caps(QPushButton("Данные LedgerX…"))
        self._btn_ledger_data.setObjectName("ghost")
        self._btn_ledger_data.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ledger_data.setToolTip(
            "Операции, заказы кузницы и экземпляры оборудования LedgerX — только чтение"
        )
        self._btn_ledger_data.setVisible(False)
        self._btn_ledger_data.setEnabled(False)
        self._btn_ledger_data.clicked.connect(self._open_ledger_details)
        data_row.addWidget(self._btn_ledger_data)
        data_row.addStretch(1)
        l3.addLayout(data_row)
        pl.addWidget(c3)

        # 0.7.0: «Сверка» — необъяснённые расхождения с инвентарём
        c4, l4 = _card_layout(spacing=8)
        self._reconcile_title = _section_title("РАСХОЖДЕНИЯ")
        l4.addWidget(self._reconcile_title)
        l4.addWidget(
            self._hint(
                "Предметов в инвентаре меньше, чем по учёту — например, крафт, продажа или трейд, "
                "которые пока не отслеживаются. Выбери причину и нажми «Применить» — строка уйдёт "
                "из списка, причина останется в журнале. Приход (лут и награды миссий) сюда не "
                "попадает."
            )
        )
        self._reconcile_box = QVBoxLayout()
        self._reconcile_box.setSpacing(0)
        l4.addLayout(self._reconcile_box)
        pl.addWidget(c4)

        # 0.7.0: ручная правка количества (stage 8: это НЕ сверка и не подтверждает покрытие)
        c5, l5 = _card_layout(spacing=8)
        l5.addWidget(_section_title("РУЧНАЯ ПРАВКА (НЕ СВЕРКА)"))
        l5.addWidget(
            self._hint(
                "Найди предмет и задай фактическое количество — учёт запишет это как ручную "
                "правку. Это быстрая правка одной позиции, а не сверка стеков: подтверждение "
                "«Стеки сверены вручную» она не создаёт."
            )
        )
        mrow = QHBoxLayout()
        mrow.setSpacing(8)
        self._manual_search = QLineEdit()
        self._manual_search.setObjectName("search")
        self._manual_search.setPlaceholderText("Поиск предмета: начни вводить название…")
        self._manual_search.setClearButtonEnabled(True)
        self._manual_search.textChanged.connect(self._on_manual_search_changed)
        mrow.addWidget(self._manual_search, 1)
        self._manual_qty = QSpinBox()
        self._manual_qty.setRange(0, 999999)
        self._manual_qty.setPrefix("Кол-во: ")
        self._manual_qty.setMinimumWidth(150)
        mrow.addWidget(self._manual_qty)
        self._btn_manual_apply = _caps(QPushButton("Задать количество"))
        self._btn_manual_apply.setObjectName("primary")
        self._btn_manual_apply.clicked.connect(self._on_manual_apply)
        mrow.addWidget(self._btn_manual_apply)
        l5.addLayout(mrow)
        self._manual_results = QComboBox()
        self._manual_results.setMaximumWidth(480)
        self._manual_results.setVisible(False)
        self._manual_results.currentIndexChanged.connect(self._on_manual_pick)
        l5.addWidget(self._manual_results)
        pl.addWidget(c5)

        # Stage 7: full LedgerX reset (two-step confirmation + explicit warning).
        c6r, l6r = _card_layout(spacing=8)
        l6r.addWidget(_section_title("ОЧИСТКА СТАРОЙ ИСТОРИИ"))
        l6r.addWidget(
            self._hint(
                "Ручная очистка старой истории LedgerX — автоматически по расписанию ничего "
                "не удаляется. Удаляются только старые resolved-события, старые платиновые "
                "операции вне активных/неподтверждённых и старые снимки баланса (кроме "
                "последнего якоря до отсечки), а также старые терминальные наблюдения WFM "
                "(wf_sale_observations) и старые пустые gone-ордера wf_orders_seen без "
                "pending-наблюдения. Unresolved-расхождения, ожидающие и неподтверждённые "
                "операции, инвентарь, кузница, ранги, настройки, pending-наблюдения WFM, "
                "ордера WFM с положительным baseline, active-ордера и tombstone-надгробия, "
                "журнал wf_sale_applied и маркеры wf_order_accounts сохраняются. Перед "
                "удалением автоматически создаётся полный backup базы в папке backups; путь "
                "показывается в результате."
            )
        )
        self._btn_ledger_retention = _caps(QPushButton("Очистить старую историю…"))
        self._btn_ledger_retention.setObjectName("ghost")
        self._btn_ledger_retention.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ledger_retention.setToolTip(
            "Выбрать срок и удалить старую безопасную историю после полного backup базы"
        )
        self._btn_ledger_retention.clicked.connect(self._open_ledger_retention)
        l6r.addWidget(self._btn_ledger_retention, 0, Qt.AlignmentFlag.AlignLeft)
        self._retention_label = QLabel("Старая история LedgerX вручную не очищалась.")
        self._retention_label.setObjectName("hint")
        self._retention_label.setWordWrap(True)
        self._retention_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        l6r.addWidget(self._retention_label)
        pl.addWidget(c6r)

        # Stage 7: full LedgerX reset (two-step confirmation + explicit warning).
        c6, l6 = _card_layout(spacing=8)
        l6.addWidget(_section_title("СБРОС УЧЁТА LEDGERX"))
        l6.addWidget(
            self._hint(
                "Полный сброс удалит инвентарь LedgerX, журнал изменений, платиновые операции, "
                "историю баланса и кошелёк (якорь и ожидающие операции). Сырой архив AlecaFrame "
                "(inventory_*) и наблюдения Warframe.Market (wf_*) сохранятся. Вернуть данные "
                "нельзя; в режиме AlecaFrame книга может снова заполниться из архива при "
                "следующем запуске."
            )
        )
        self._ledger_clear_confirm = False
        self._btn_ledger_clear = _caps(QPushButton("Сбросить учёт LedgerX…"))
        self._btn_ledger_clear.setObjectName("danger")
        self._btn_ledger_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ledger_clear.setToolTip(
            "Удалить все таблицы ledger_* без возможности восстановления"
        )
        self._btn_ledger_clear.clicked.connect(self._on_ledger_clear_clicked)
        l6.addWidget(self._btn_ledger_clear, 0, Qt.AlignmentFlag.AlignLeft)
        pl.addWidget(c6)

        pl.addStretch(1)
        self._refresh_ledger_status()

    def _on_ledger_clear_clicked(self) -> None:
        if not getattr(self, "_ledger_clear_confirm", False):
            self._ledger_clear_confirm = True
            self._btn_ledger_clear.setText("Точно сбросить всё? Нажми ещё раз для подтверждения")
            return
        self._ledger_clear_confirm = False
        self._btn_ledger_clear.setText("Сбросить учёт LedgerX…")
        fn = getattr(self._controller, "clear_ledger", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        self._reconcile_sig = None
        self._refresh_ledger_status()

    def _reset_ledger_clear_confirm(self) -> None:
        """Drop a pending two-step clear confirmation (tab switch / page hidden)."""
        if not getattr(self, "_ledger_clear_confirm", False):
            return
        self._ledger_clear_confirm = False
        try:
            self._btn_ledger_clear.setText("Сбросить учёт LedgerX…")
        except Exception:  # noqa: BLE001
            pass

    # ---- Stage 13: manual history retention (dialog → controller worker) ----
    def _open_ledger_retention(self) -> None:
        """Open the retention dialog; it only collects period + two-step confirm."""
        if getattr(self, "_retention_busy", False):
            return
        existing = getattr(self, "_retention_dialog", None)
        if existing is not None:
            try:
                existing.show()
                existing.raise_()
                existing.activateWindow()
            except Exception:  # noqa: BLE001
                pass
            return
        self._cancel_retention_preview()
        dialog = LedgerRetentionDialog(self)
        dialog.preview_requested.connect(self._on_retention_preview_requested)
        dialog.accepted.connect(lambda d=dialog: self._start_ledger_retention(d.days()))
        dialog.finished.connect(lambda _r, d=dialog: self._on_retention_dialog_finished(d))
        self._retention_dialog = dialog
        dialog.open()

    def _cancel_retention_preview(self) -> None:
        try:
            fn = getattr(self._controller, "cancel_ledger_history_retention_preview", None)
            if callable(fn):
                fn()
        except Exception:  # noqa: BLE001
            pass

    def _on_retention_preview_requested(self, days: int) -> None:
        """Enqueue the async preview worker (never scan the ledger on the UI thread)."""
        dialog = getattr(self, "_retention_dialog", None)
        if dialog is None:
            return
        fn = getattr(self._controller, "request_ledger_history_retention_preview", None)
        if callable(fn):
            try:
                fn(int(days))
                return
            except Exception as exc:  # noqa: BLE001
                dialog.set_preview(
                    {"ok": False, "error": str(exc) or type(exc).__name__, "days": int(days)}
                )
                return
        # Fake/test controllers without the async API: no worker exists there.
        sync_fn = getattr(self._controller, "ledger_history_retention_preview", None)
        if callable(sync_fn):
            try:
                result = dict(sync_fn(int(days)) or {})
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "error": str(exc) or type(exc).__name__}
            result["days"] = int(days)
            dialog.set_preview(result)
            return
        dialog.set_preview(
            {
                "ok": False,
                "error": "оценка объёма недоступна в этом режиме",
                "days": int(days),
            }
        )

    def _on_ledger_retention_preview_done(self, _token: Any, payload: Any) -> None:
        dialog = getattr(self, "_retention_dialog", None)
        if dialog is None:
            return
        try:
            dialog.set_preview(payload)
        except Exception:  # noqa: BLE001
            pass

    def _on_retention_dialog_finished(self, dialog: Any) -> None:
        if getattr(self, "_retention_dialog", None) is dialog:
            self._retention_dialog = None
        self._cancel_retention_preview()
        try:
            dialog.deleteLater()
        except Exception:  # noqa: BLE001
            pass

    def _close_retention_dialog(self) -> None:
        dialog = getattr(self, "_retention_dialog", None)
        if dialog is None:
            return
        self._retention_dialog = None
        try:
            dialog.reject()
        except Exception:  # noqa: BLE001
            pass

    # ---- Stage 14: read-only LedgerX data dialog ----------------------------
    def _on_controller_inventory_changed(self, *_args: Any) -> None:
        """Only the mode gate updates here; the dialog reads its own data."""
        try:
            self._sync_ledger_details_button()
        except Exception:  # noqa: BLE001
            pass

    def _sync_ledger_details_button(self) -> bool:
        """Show the data button only in LedgerX mode (never by shadow-ledger rows)."""
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        ledgerx = mode == "ledgerx"
        btn = getattr(self, "_btn_ledger_data", None)
        if btn is not None:
            try:
                btn.setVisible(ledgerx)
                btn.setEnabled(ledgerx)
            except Exception:  # noqa: BLE001
                pass
        if not ledgerx:
            self._close_ledger_details_dialog()
        return ledgerx

    def _open_ledger_details(self) -> None:
        if not self._sync_ledger_details_button():
            return
        existing = getattr(self, "_ledger_details_dialog", None)
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return
            except Exception:  # noqa: BLE001
                pass
            self._close_ledger_details_dialog()
        dialog = LedgerDetailsDialog(self._controller, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._ledger_details_dialog = dialog
        dialog.finished.connect(self._on_ledger_details_dialog_finished)
        dialog.show()

    def _on_ledger_details_dialog_finished(self, _result: int = 0) -> None:
        dialog = self.sender()
        if dialog is None:
            dialog = getattr(self, "_ledger_details_dialog", None)
        if getattr(self, "_ledger_details_dialog", None) is dialog:
            self._ledger_details_dialog = None
        if dialog is not None:
            try:
                dialog.deleteLater()
            except Exception:  # noqa: BLE001
                pass

    def _close_ledger_details_dialog(self) -> None:
        dialog = getattr(self, "_ledger_details_dialog", None)
        if dialog is None:
            return
        self._ledger_details_dialog = None
        try:
            dialog.reject()
        except Exception:  # noqa: BLE001
            pass

    def _set_retention_status(self, text: str, ok: Optional[bool] = None) -> None:
        try:
            self._retention_label.setText(str(text))
            _tone(
                self._retention_label,
                theme.GREEN if ok is True else theme.RED if ok is False else theme.TEXT_DIM,
                400,
            )
        except Exception:  # noqa: BLE001
            pass

    def _start_ledger_retention(self, days: int) -> None:
        if getattr(self, "_retention_busy", False):
            return
        fn = getattr(self._controller, "start_ledger_history_prune", None)
        if not callable(fn):
            message = "Очистка старой истории недоступна в этом режиме."
            self._retention_error = message
            self._set_retention_status(message, False)
            return
        try:
            started = bool(fn(int(days)))
        except Exception as exc:  # noqa: BLE001
            message = f"Не удалось запустить очистку: {exc}"
            self._retention_error = message
            self._set_retention_status(message, False)
            return
        if not started:
            message = "Очистка или другое обслуживание базы уже выполняется."
            self._retention_error = message
            self._set_retention_status(message, False)
            return
        self._retention_error = ""
        self._retention_busy = True
        try:
            self._btn_ledger_retention.setEnabled(False)
        except Exception:  # noqa: BLE001
            pass
        self._set_retention_status(
            "Создаю резервную копию и очищаю старую историю…", None
        )

    def _on_ledger_retention_done(self, ok: Any, payload: Any) -> None:
        self._retention_busy = False
        try:
            self._btn_ledger_retention.setEnabled(True)
        except Exception:  # noqa: BLE001
            pass
        data = payload if isinstance(payload, Mapping) else {}
        if bool(ok):
            self._retention_error = ""
            try:
                self._refresh_ledger_status()
            except Exception:  # noqa: BLE001
                pass
            self._set_retention_status(history_retention_status_text(data), True)
        else:
            message = (
                "Не удалось очистить старую историю: "
                + str(data.get("error") or "неизвестная ошибка")
            )
            self._retention_error = message
            self._set_retention_status(message, False)

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self._reset_ledger_clear_confirm()
        self._close_retention_dialog()
        self._close_ledger_details_dialog()
        super().hideEvent(event)

    @staticmethod
    def _fmt_age(seconds: Any) -> str:
        try:
            s = float(seconds)
        except (TypeError, ValueError):
            return "?"
        if s < 60:
            return "только что"
        if s < 3600:
            return f"{int(s // 60)} мин назад"
        if s < 86400:
            return f"{int(s // 3600)} ч назад"
        return f"{int(s // 86400)} дн назад"

    def _refresh_ledger_status(self) -> None:
        # 0.8.0 round 2: режим учёта мог измениться — обновить и панель «СОСТОЯНИЕ».
        try:
            self._sync_ledger_details_button()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._refresh_state_panel()
        except Exception:  # noqa: BLE001
            pass
        try:
            fn = getattr(self._controller, "inventory_health", None)
            health = dict(fn() or {}) if callable(fn) else {}
        except Exception:  # noqa: BLE001
            health = {}
        mode = str(health.get("mode") or "alecaframe")
        try:
            idx = self._inv_mode_box.findData(mode)
            if idx >= 0 and idx != self._inv_mode_box.currentIndex():
                self._inv_mode_box.blockSignals(True)
                self._inv_mode_box.setCurrentIndex(idx)
                self._inv_mode_box.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass
        cfg = controller_cfg(self._controller)
        self._set_cb(self._ledger_cb, bool(getattr(cfg, "ledger_enabled", True)))
        monitor_on = bool(getattr(cfg, "ocr_auto_monitor", False))
        monitor_fn = getattr(self._controller, "ocr_auto_monitor_enabled", None)
        if callable(monitor_fn):
            try:
                monitor_on = bool(monitor_fn())
            except Exception:  # noqa: BLE001
                pass
        monitor_cb = getattr(self, "_ocr_auto_monitor_cb", None)
        if monitor_cb is not None:
            self._set_cb(monitor_cb, monitor_on)
            monitor_cb.setEnabled(mode == "ledgerx")
        monitor_hint = getattr(self, "_ocr_auto_monitor_hint", None)
        if monitor_hint is not None:
            monitor_hint.setText(
                "LedgerX: стеки и реликвии; отслеживание работает только при открытом "
                "инвентаре или экране реликвий Warframe; надёжные наблюдения за две "
                "сессии применяются автоматически (если включено), спорные — вручную "
                "через «Сверить стеки». Надёжные новые известные Prime-чертежи и "
                "части тоже добавляются автоматически после двух разных сессий. "
                "Нераспознанные OCR-тексты собираются в «Сверить стеки» для ручного "
                "поиска по каталогу."
                if mode == "ledgerx"
                else "Доступно только в режиме встроенного учёта LedgerX."
            )
        auto_apply_on = bool(getattr(cfg, "ocr_auto_apply", True))
        auto_apply_fn = getattr(self._controller, "ocr_auto_apply_enabled", None)
        if callable(auto_apply_fn):
            try:
                auto_apply_on = bool(auto_apply_fn())
            except Exception:  # noqa: BLE001
                pass
        auto_apply_cb = getattr(self, "_ocr_auto_apply_cb", None)
        if auto_apply_cb is not None:
            self._set_cb(auto_apply_cb, auto_apply_on)
            auto_apply_cb.setEnabled(mode == "ledgerx" and monitor_on)
        auto_apply_hint = getattr(self, "_ocr_auto_apply_hint", None)
        if auto_apply_hint is not None:
            if mode != "ledgerx":
                auto_apply_hint.setText(
                    "Доступно только в режиме встроенного учёта LedgerX."
                )
            elif not monitor_on:
                auto_apply_hint.setText(
                    "Доступно при включённом автоматическом OCR-мониторе."
                )
            else:
                auto_apply_hint.setText("")

        aleca = health.get("alecaframe") or {}
        st = str(aleca.get("state") or "")
        age = aleca.get("age_s")
        if st == "ok":
            self._aleca_status_label.setText(
                f"AlecaFrame: свежая (обновлена {self._fmt_age(age)})"
            )
            _tone(self._aleca_status_label, theme.GREEN)
        elif st == "missing":
            self._aleca_status_label.setText(
                "AlecaFrame: не найдена — установи её или выбери встроенный учёт"
            )
            _tone(self._aleca_status_label, theme.RED)
        elif st == "error":
            self._aleca_status_label.setText(
                "AlecaFrame: не удалось прочитать данные (возможно, сменился формат)"
            )
            _tone(self._aleca_status_label, theme.RED)
        elif st == "stale":
            self._aleca_status_label.setText(
                f"AlecaFrame: не отвечает — данные старше {self._fmt_age(age)}"
            )
            _tone(self._aleca_status_label, theme.RED)
        else:
            self._aleca_status_label.setText("AlecaFrame: состояние неизвестно")
            _tone(self._aleca_status_label, theme.TEXT_DIM)

        # журнал/статусы сверок читаем ДО строки «Учёт: …», чтобы подтверждённая
        # ручная сверка кузницы не пряталась за «данных пока нет» (pending не
        # входит в COUNT_SECTIONS и не считается предметами).
        st_data: dict[str, Any] = {}
        try:
            lst = getattr(self._controller, "ledger_status", None)
            st_data = dict(lst() or {}) if callable(lst) else {}
            recent = list(st_data.get("recent") or [])
        except Exception:  # noqa: BLE001
            st_data = {}
            recent = []

        ledger = health.get("ledger") or {}
        items = int(ledger.get("items") or 0)
        events = int(ledger.get("events") or 0)
        snap_ts = ledger.get("last_snapshot_ts")
        enabled = bool(getattr(cfg, "ledger_enabled", True))
        if not enabled:
            self._ledger_status_label.setText("Учёт: фоновый сбор выключен")
            _tone(self._ledger_status_label, theme.TEXT_DIM)
        elif items:
            snap_txt = f" · обновлено {self._fmt_ts(snap_ts)}" if snap_ts else ""
            active = " · выбран источником" if mode == "ledgerx" else ""
            self._ledger_status_label.setText(
                f"Учёт: {items} {_plural(items, 'предмет', 'предмета', 'предметов')} · "
                f"{events} {_plural(events, 'запись', 'записи', 'записей')}{snap_txt}{active}"
            )
            _tone(self._ledger_status_label, theme.GREEN if mode == "ledgerx" else theme.TEXT)
        elif isinstance(st_data.get("foundry_reconcile"), Mapping):
            # Pending foundry rows are not COUNT_SECTIONS and do not count as items;
            # a confirmed manual foundry baseline must not be hidden behind «нет данных».
            self._ledger_status_label.setText(
                "Учёт: подтверждена ручная сверка кузницы; заказы по чертежам не входят "
                "в счётчик предметов"
            )
            _tone(self._ledger_status_label, theme.GOLD if mode == "ledgerx" else theme.TEXT_DIM)
        else:
            self._ledger_status_label.setText(
                "Учёт: данных пока нет — появятся после первого обновления AlecaFrame или импорта"
            )
            _tone(self._ledger_status_label, theme.TEXT_DIM)

        # журнал
        try:
            self._stack_reconcile_label.setText(
                stack_reconcile_status_text(st_data.get("stack_reconcile"))
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            self._upgrade_reconcile_label.setText(
                upgrade_reconcile_status_text(st_data.get("upgrade_reconcile"))
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            self._equip_reconcile_label.setText(
                equip_reconcile_status_text(st_data.get("equip_reconcile"))
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            self._profile_reconcile_label.setText(
                profile_reconcile_status_text(st_data.get("profile_reconcile"))
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            self._foundry_reconcile_label.setText(
                foundry_reconcile_status_text(st_data.get("foundry_reconcile"))
            )
        except Exception:  # noqa: BLE001
            pass
        if not getattr(self, "_retention_busy", False) and not getattr(
            self, "_retention_error", ""
        ):
            try:
                self._retention_label.setText(
                    history_retention_status_text(st_data.get("last_retention"))
                )
            except Exception:  # noqa: BLE001
                pass
        if not recent:
            self._ledger_events_label.setText(_JOURNAL_EMPTY_HTML)
            self._ledger_events_label.setToolTip("")
        else:
            rows: list[tuple[str, str, str]] = []
            tips: list[str] = []
            reasons = {
                "reward": "награда релика",
                "drop": "награда за миссию",
                "relic_open": "открытие реликвии",
                "craft_start": "крафт начат",
                "craft_claim": "крафт готов",
                "sale": "продажа на Warframe.Market",
                "snapshot": "сверка с инвентарём",
                "manual": "ручная правка",
                "craft": "крафт",
                "trade": "трейд",
                "other": "прочее",
            }
            for e in recent[:5]:
                try:
                    ts = float(e.get("ts") or 0)
                    clock = time.strftime("%H:%M", time.localtime(ts)) if ts else "--:--"
                    d = int(e.get("delta") or 0)
                    sign = "+" if d > 0 else "−"
                    ref = str(e.get("ref") or "")
                    # B1: ref → русское имя через каталог (реликвии — по uid, Форма — через
                    # чертёж-продукт); сырой id — только в tooltip, не в таблице.
                    name, _resolved = self._resolve_item_name(ref)
                    why = reasons.get(str(e.get("reason") or ""), str(e.get("reason") or ""))
                    tone = theme.GOLD if d > 0 else theme.TEXT
                    change = (
                        f'<span style="color: {tone}; font-weight: 600;">{sign}{abs(d)}</span>'
                        f' <span style="color: {theme.TEXT};">{html.escape(name)}</span>'
                    )
                    rows.append((clock, change, html.escape(why)))
                    tips.append(f"{clock} · {name}: {ref}")
                except Exception:  # noqa: BLE001
                    continue
            self._ledger_events_label.setText(_journal_html(rows) if rows else _JOURNAL_EMPTY_HTML)
            self._ledger_events_label.setToolTip(
                "Внутренние коды предметов (для сверки):\n" + "\n".join(tips) if tips else ""
            )
        try:
            self._refresh_reconcile()
        except Exception:  # noqa: BLE001
            pass

    def _resolve_item_name(self, ref: Any) -> tuple[str, bool]:
        """Имя предмета для журнала: каталог → реликвия → чертёж-продукт → словарь/humanize.

        Возвращает ``(имя, resolved)``: ``resolved=True`` — имя из каталога/реликвий/рецепта;
        ``resolved=False`` — fallback (словарь ресурсов или humanize basename'а; сырой ref
        остаётся в tooltip). «Неизвестный предмет» — только для совсем нечитаемых кодов
        (``T1VoidProjection…``, ``ZXQ_000``). См. ``_humanize_game_ref``.
        """
        raw = str(ref or "").strip()
        if not raw:
            return "Неизвестный предмет", False
        catalog = getattr(self._controller, "catalog", None)
        if catalog is not None:
            try:
                item = catalog.find_item_by_game_ref(raw)
                if item:
                    name = str(item.get("ru_name") or item.get("en_name") or "").strip()
                    if name:
                        return name, True
            except Exception:  # noqa: BLE001
                pass
            try:
                relic = catalog.relic_by_uid(raw)
                if relic:
                    era = ERA_RU.get(str(relic.get("era") or ""), str(relic.get("era") or ""))
                    code = str(relic.get("code") or "")
                    if era and code:
                        return f"Реликвия {era} {code}", True
                    base = str(relic.get("base_name") or relic.get("name") or "").strip()
                    if base:
                        return base, True
            except Exception:  # noqa: BLE001
                pass
            try:
                # «Форма» и другие расходники, которых нет в каталоге как items: у них есть
                # чертёж-продукт в recipe_products — берём имя чертежа без префикса «Чертёж: ».
                bp = catalog.item_for_product(raw) or {}
                bp_name = str(bp.get("ru_name") or bp.get("en_name") or "").strip()
                for prefix in ("Чертёж:", "Чертеж:", "Blueprint:"):
                    if bp_name.startswith(prefix):
                        bp_name = bp_name[len(prefix):].strip()
                        break
                if bp_name:
                    return bp_name, True
            except Exception:  # noqa: BLE001
                pass
        # 0.8.2 round 4: ресурсы/валюта вне каталога и прочие ref'ы — по-человечески.
        human = _humanize_game_ref(raw)
        if human:
            return human, False
        return "Неизвестный предмет", False

    def _toggle_ledger_details(self) -> None:
        """Раскрыть/свернуть «Подробнее (LedgerX)» в карточке про учёт."""
        try:
            show = not bool(getattr(self, "_ledger_details_open", False))
            self._ledger_details_open = show
            self._ledger_details.setVisible(show)
            self._btn_ledger_more.setText("Свернуть" if show else "Подробнее (LedgerX)")
        except Exception:  # noqa: BLE001
            pass

    def _refresh_reconcile(self) -> None:
        rows: list[dict[str, Any]] = []
        fn = getattr(self._controller, "reconcile_list", None)
        if callable(fn):
            try:
                rows = list(fn(limit=8) or [])
            except Exception:  # noqa: BLE001
                rows = []
        total = len(rows)
        try:
            stfn = getattr(self._controller, "ledger_status", None)
            st = dict(stfn() or {}) if callable(stfn) else {}
            if st.get("unresolved") is not None:
                total = int(st.get("unresolved") or 0)
        except Exception:  # noqa: BLE001
            pass
        sig = (total, tuple((r.get("id"), r.get("delta"), r.get("reason")) for r in rows))
        if sig == getattr(self, "_reconcile_sig", None):
            return
        self._reconcile_sig = sig
        try:
            while self._reconcile_box.count():
                it = self._reconcile_box.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.deleteLater()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._reconcile_title.setText(f"РАСХОЖДЕНИЯ ({total})" if total else "РАСХОЖДЕНИЯ")
            # AMBER — только когда расхождения есть; пустое состояние — штатный GOLD (#sectionCap).
            self._reconcile_title.setStyleSheet(f"color: {theme.AMBER};" if total else "")
        except Exception:  # noqa: BLE001
            pass
        if not rows:
            empty = QLabel("— расхождений нет")
            empty.setObjectName("hint")
            empty.setContentsMargins(0, 2, 0, 2)
            self._reconcile_box.addWidget(empty)
            return
        if total > len(rows):
            more = QLabel(f"показаны первые {len(rows)} из {total}")
            more.setObjectName("hint")
            more.setContentsMargins(0, 6, 0, 2)
            self._reconcile_box.addWidget(more)
        neg_opts = [("craft", "крафт"), ("sale", "продажа"), ("trade", "трейд"), ("other", "другое")]
        pos_opts = [("reward", "награда"), ("trade", "трейд/подарок"), ("other", "другое")]
        for e in rows:
            try:
                d = int(e.get("delta") or 0)
                ts = float(e.get("ts") or 0)
                clock = time.strftime("%d.%m %H:%M", time.localtime(ts)) if ts else "?"
                sign = "+" if d > 0 else "−"
                raw_ref = str(e.get("ref") or "")
                name = str(e.get("name") or "").strip()
                base = raw_ref.rsplit("/", 1)[-1] if raw_ref else ""
                # B1: сырой basename (controller fallback) не печатаем в таблице; вместо него —
                # «Неизвестный предмет», внутренний код — в tooltip строки.
                if not name or name == raw_ref or (base and name == base) or "/" in name:
                    # 0.8.2 round 4: fallback теперь тоже человекочитаемый (словарь/humanize);
                    # «Неизвестный предмет» — только для нечитаемых кодов.
                    name, _resolved = self._resolve_item_name(raw_ref)
                # Плоская строка #row: transparent + hairline BORDER_SOFT, hover BG_HOVER.
                rw = QFrame()
                rw.setObjectName("row")
                if raw_ref:
                    rw.setToolTip(f"Внутренний код: {raw_ref}")
                hl = QHBoxLayout(rw)
                hl.setContentsMargins(4, 6, 8, 6)
                hl.setSpacing(8)
                tone = theme.GOLD if d > 0 else theme.TEXT
                lab = QLabel(
                    f'<span style="color: {tone}; font-weight: 600;">{sign}{abs(d)}</span>'
                    f'<span style="color: {theme.TEXT_MUTED};"> · </span>'
                    f'<span style="color: {theme.TEXT};">{html.escape(name)}</span>'
                    f'<span style="color: {theme.TEXT_MUTED};"> · {clock}</span>'
                )
                lab.setTextFormat(Qt.TextFormat.RichText)
                hl.addWidget(lab, 1)
                cb = QComboBox()
                cb.setMinimumWidth(150)
                for code, label in (pos_opts if d > 0 else neg_opts):
                    cb.addItem(label, code)
                _caps(cb)
                hl.addWidget(cb)
                btn = _caps(QPushButton("Применить"))
                btn.setObjectName("ghost")
                btn.clicked.connect(
                    lambda _=False, eid=e.get("id"), box=cb: self._on_reconcile_apply(eid, box)
                )
                hl.addWidget(btn)
                self._reconcile_box.addWidget(rw)
            except Exception:  # noqa: BLE001
                continue

    def _on_reconcile_apply(self, event_id: Any, box: Any) -> None:
        try:
            reason = box.currentData()
        except Exception:  # noqa: BLE001
            reason = "other"
        fn = getattr(self._controller, "resolve_reconcile", None)
        if callable(fn) and event_id is not None:
            try:
                fn(int(event_id), str(reason or "other"))
            except Exception:  # noqa: BLE001
                pass
        self._reconcile_sig = None
        self._refresh_ledger_status()

    def _on_manual_search_changed(self, text: str) -> None:
        fn = getattr(self._controller, "ledger_search_items", None)
        results: list[dict[str, Any]] = []
        if callable(fn) and len(str(text or "").strip()) >= 2:
            try:
                results = list(fn(str(text)) or [])
            except Exception:  # noqa: BLE001
                results = []
        try:
            self._manual_results.blockSignals(True)
            self._manual_results.clear()
            for r in results:
                self._manual_results.addItem(f"{r.get('name')} — сейчас {r.get('qty', 0)}", r.get("ref"))
            self._manual_results.blockSignals(False)
            self._manual_results.setVisible(bool(results))
            if results:
                self._manual_pick(0)
        except Exception:  # noqa: BLE001
            pass

    def _manual_pick(self, index: int) -> None:
        try:
            self._on_manual_pick_index(index)
        except Exception:  # noqa: BLE001
            pass

    def _on_manual_pick_index(self, index: int) -> None:
        try:
            ref = self._manual_results.itemData(index)
            if not ref:
                return
            # текущее количество — из текста «— сейчас N»
            txt = self._manual_results.itemText(index)
            cur = 0
            try:
                cur = int(txt.rsplit("сейчас ", 1)[1])
            except Exception:  # noqa: BLE001
                cur = 0
            self._manual_qty.blockSignals(True)
            self._manual_qty.setValue(cur)
            self._manual_qty.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass

    def _on_manual_pick(self, index: int) -> None:
        self._on_manual_pick_index(index)

    def _on_manual_apply(self) -> None:
        try:
            ref = self._manual_results.currentData()
        except Exception:  # noqa: BLE001
            ref = None
        if not ref:
            return
        fn = getattr(self._controller, "manual_set_qty", None)
        if callable(fn):
            try:
                fn(str(ref), int(self._manual_qty.value()))
            except Exception:  # noqa: BLE001
                pass
        self._manual_search.setText("")
        self._manual_results.setVisible(False)
        self._refresh_ledger_status()

    @staticmethod
    def _fmt_ts(ts: Any) -> str:
        try:
            return time.strftime("%d.%m %H:%M", time.localtime(float(ts)))
        except (TypeError, ValueError):
            return "?"

    def _on_inv_mode_changed(self, index: int) -> None:
        try:
            mode = self._inv_mode_box.itemData(index)
        except Exception:  # noqa: BLE001
            mode = None
        if not mode:
            return
        fn = getattr(self._controller, "set_inventory_mode", None)
        if callable(fn):
            try:
                fn(str(mode))
            except Exception:  # noqa: BLE001
                pass
        self._refresh_ledger_status()

    def _on_ledger_toggled(self, checked: bool) -> None:
        fn = getattr(self._controller, "set_ledger_enabled", None)
        if callable(fn):
            try:
                fn(bool(checked))
            except Exception:  # noqa: BLE001
                pass
        self._refresh_ledger_status()

    def _on_ocr_auto_monitor_toggled(self, checked: bool) -> None:
        fn = getattr(self._controller, "set_ocr_auto_monitor_enabled", None)
        if callable(fn):
            try:
                fn(bool(checked))
            except Exception:  # noqa: BLE001
                pass
        self._refresh_ledger_status()

    def _on_ocr_auto_apply_toggled(self, checked: bool) -> None:
        fn = getattr(self._controller, "set_ocr_auto_apply_enabled", None)
        if callable(fn):
            try:
                fn(bool(checked))
            except Exception:  # noqa: BLE001
                pass
        self._refresh_ledger_status()

    # ---- OCR / Tesseract status ------------------------------------------------
    def refresh_system_status(self) -> None:
        st: dict[str, Any] = {}
        fn = getattr(self._controller, "tesseract_status", None)
        if callable(fn):
            try:
                st = dict(fn() or {})
            except Exception:  # noqa: BLE001
                st = {}
        win_ocr = bool(st.get("windows_ocr"))
        installed = bool(st.get("installed"))
        enabled = bool(st.get("enabled", True))
        try:
            size = float(st.get("size_mb") or 0.0)
        except (TypeError, ValueError):
            size = 0.0
        if win_ocr:
            self._winocr_label.setText("Windows OCR (ru-RU): установлен")
            _tone(self._winocr_label, theme.GREEN)
        else:
            self._winocr_label.setText(
                "Windows OCR (ru-RU): НЕ УСТАНОВЛЕН — русского языка OCR в Windows нет"
            )
            _tone(self._winocr_label, theme.RED, 700)
        size_txt = f"{size:.0f} МБ" if size >= 1 else "≈120 МБ"
        if not installed:
            self._tess_label.setText("Tesseract: не установлен")
            _tone(self._tess_label, theme.RED if not win_ocr else theme.TEXT_DIM)
        elif not enabled:
            self._tess_label.setText(f"Tesseract: установлен ({size_txt}), выключен")
            _tone(self._tess_label, theme.TEXT_DIM)
        else:
            self._tess_label.setText(f"Tesseract: установлен ({size_txt}), включён")
            _tone(self._tess_label, theme.GREEN)
        self._set_cb(self._tess_cb, bool(enabled and installed))
        self._tess_cb.setEnabled(bool(installed))
        self._btn_tess_download.setVisible(not installed)
        self._btn_tess_remove.setVisible(installed)
        if not self._tess_downloading:
            self._btn_tess_download.setEnabled(True)
            self._btn_tess_download.setText("Скачать Tesseract (~48 МБ)")
        # красное предупреждение, если OCR недоступен вовсе
        if not (win_ocr or (installed and enabled)):
            if not win_ocr and not installed:
                warn = (
                    "Распознавание наград недоступно: Windows OCR (ru-RU) не найден, Tesseract не "
                    "установлен. Скачай Tesseract кнопкой ниже или добавь русский язык OCR в Windows."
                )
            else:
                warn = (
                    "Распознавание наград недоступно: Windows OCR (ru-RU) не найден, а Tesseract "
                    "выключен. Включи Tesseract или установи русский язык OCR в Windows."
                )
            self._ocr_warn.setText(warn)
            self._ocr_warn.setVisible(True)
        else:
            self._ocr_warn.setVisible(False)

    def _tess_remove_clicked(self) -> None:
        if not getattr(self, "_tess_confirm", False):
            self._tess_confirm = True
            try:
                self._btn_tess_remove.setText("Точно удалить Tesseract?")
            except Exception:  # noqa: BLE001
                pass
            return
        self._tess_confirm = False
        fn = getattr(self._controller, "remove_tesseract", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        try:
            self._btn_tess_remove.setText("Удалить Tesseract (~120 МБ)")
        except Exception:  # noqa: BLE001
            pass
        self.refresh_system_status()

    # ---- Stage 7: database backup / integrity (workers in the controller) -----
    def _set_db_ops(self, text: str, ok: Optional[bool] = None) -> None:
        try:
            self._db_ops_label.setText(str(text))
            _tone(
                self._db_ops_label,
                theme.GREEN if ok is True else theme.RED if ok is False else theme.TEXT_DIM,
                400,
            )
        except Exception:  # noqa: BLE001
            pass

    def _set_db_buttons_enabled(self, enabled: bool) -> None:
        for name in ("_btn_db_backup", "_btn_db_check", "_btn_ledger_retention"):
            try:
                getattr(self, name).setEnabled(bool(enabled))
            except Exception:  # noqa: BLE001
                pass

    def _backup_database(self) -> None:
        fn = getattr(self._controller, "start_database_backup", None)
        if not callable(fn):
            self._set_db_ops("Резервное копирование недоступно в этом режиме.", False)
            return
        try:
            default_dir = app_data_dir() / "backups"
            default_dir.mkdir(parents=True, exist_ok=True)
            default = default_dir / f"havvframe-backup-{time.strftime('%Y%m%d-%H%M%S')}.sqlite"
            path, _ = QFileDialog.getSaveFileName(
                self,
                "Сохранить резервную копию базы",
                str(default),
                "База SQLite (*.sqlite *.db);;Все файлы (*)",
            )
        except Exception as exc:  # noqa: BLE001
            self._set_db_ops(f"Не удалось выбрать файл: {exc}", False)
            return
        if not path:
            return
        self._set_db_ops("", None)
        try:
            started = bool(fn(str(path)))
        except Exception as exc:  # noqa: BLE001
            self._set_db_ops(f"Не удалось запустить резервное копирование: {exc}", False)
            return
        if not started:
            if not self._db_ops_label.text():
                self._set_db_ops(
                    "Резервное копирование уже выполняется или база недоступна.", False
                )
            return
        self._set_db_buttons_enabled(False)
        self._set_db_ops("Сохраняю резервную копию…", None)

    def _check_database(self) -> None:
        fn = getattr(self._controller, "start_database_check", None)
        if not callable(fn):
            self._set_db_ops("Проверка базы недоступна в этом режиме.", False)
            return
        self._set_db_ops("", None)
        try:
            started = bool(fn())
        except Exception as exc:  # noqa: BLE001
            self._set_db_ops(f"Не удалось запустить проверку: {exc}", False)
            return
        if not started:
            if not self._db_ops_label.text():
                self._set_db_ops("Проверка уже выполняется или база недоступна.", False)
            return
        self._set_db_buttons_enabled(False)
        self._set_db_ops("Проверяю целостность базы…", None)

    def _on_db_maintenance_done(self, action: Any, ok: bool, message: Any) -> None:
        self._set_db_buttons_enabled(True)
        self._set_db_ops(str(message), bool(ok))

    def _tess_download_clicked(self) -> None:
        if getattr(self, "_tess_downloading", False):
            return
        fn = getattr(self._controller, "download_tesseract", None)
        if not callable(fn):
            return
        self._tess_downloading = True
        self._btn_tess_download.setEnabled(False)
        self._btn_tess_download.setText("Скачиваю Tesseract… (~48 МБ)")
        try:
            self._tess_note.setText("Скачиваю и устанавливаю Tesseract — это может занять пару минут…")
        except Exception:  # noqa: BLE001
            pass
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            self._tess_downloading = False
            self._btn_tess_download.setEnabled(True)
            self._btn_tess_download.setText("Скачать Tesseract (~48 МБ)")
            self._tess_note.setText(f"Не удалось запустить загрузку: {exc}")
            return

    def _on_tesseract_done(self, ok: bool) -> None:
        self._tess_downloading = False
        try:
            self._btn_tess_download.setEnabled(True)
            self._btn_tess_download.setText("Скачать Tesseract (~48 МБ)")
        except Exception:  # noqa: BLE001
            pass
        try:
            self._tess_note.setText(
                "Tesseract установлен — скачивание завершено." if ok else
                "Скачать Tesseract не удалось — подробности в сообщении об ошибке."
            )
        except Exception:  # noqa: BLE001
            pass
        self.refresh_system_status()

    # ------------------------------------------------------------------ actions
    def open_selfcheck_dialog(self) -> Any:
        try:
            from .dialogs import SelfCheckDialog
        except Exception:
            return None
        if self._selfcheck_dialog is None:
            self._selfcheck_dialog = SelfCheckDialog(
                self._controller, getattr(self, "_window", None) or self
            )
        self._selfcheck_dialog.show()
        self._selfcheck_dialog.raise_()
        self._selfcheck_dialog.activateWindow()
        self._selfcheck_dialog.start()
        try:
            self._window.selfcheck_requested.emit()
        except Exception:
            pass
        return self._selfcheck_dialog

    def _open_logs(self) -> None:
        try:
            self._controller.open_logs_dir()
        except Exception:
            pass

    def _import_inventory(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Импорт инвентаря", "", "JSON / данные инвентаря (*.json *.dat *.txt);;Все файлы (*)"
        )
        if path:
            try:
                self._controller.import_inventory_file(path)
            except Exception:
                pass

    def _open_admin(self) -> None:
        try:
            self._window.open_admin_panel()
        except Exception:
            pass

    def _on_game_dir_edited(self) -> None:
        try:
            self._controller.set_game_dir(self._game_dir_edit.text().strip())
        except Exception:
            pass

    def _browse_game_dir(self) -> None:
        try:
            path = QFileDialog.getExistingDirectory(self, "Папка Warframe (где лежит Warframe.x64.exe)", self._game_dir_edit.text().strip())
        except Exception:
            path = ""
        if path:
            self._game_dir_edit.setText(path)
            try:
                self._controller.set_game_dir(path)
            except Exception:
                pass

    def _autodetect_game_dir(self) -> None:
        try:
            found = self._controller.autodetect_game_dir()
        except Exception:
            found = None
        if found:
            self._game_dir_edit.setText(str(found))

    def _on_hud_offset_changed(self, *_args: Any) -> None:
        try:
            self._controller.set_hud_offset(self._hud_x_spin.value(), self._hud_y_spin.value())
        except Exception:
            pass

    def _reset_hud_offset(self) -> None:
        self._hud_x_spin.setValue(0)
        self._hud_y_spin.setValue(0)

    def sync_from_config(self) -> None:
        try:
            cfg = controller_cfg(self._controller)
            game_dir = str(getattr(cfg, "game_dir", "") or "")
            if not self._game_dir_edit.hasFocus() and self._game_dir_edit.text() != game_dir:
                self._game_dir_edit.setText(game_dir)
            for spin, key in ((self._hud_x_spin, "hud_offset_x"), (self._hud_y_spin, "hud_offset_y")):
                want = int(getattr(cfg, key, 0) or 0)
                if not spin.hasFocus() and spin.value() != want:
                    spin.blockSignals(True)
                    try:
                        spin.setValue(want)
                    finally:
                        spin.blockSignals(False)
            # 0.5.0: mirrors in «Основные» + OCR/Tesseract state
            self._refresh_toggles_from_config()
            self.refresh_system_status()
            # 0.6.0: LedgerX status + journal
            self._refresh_ledger_status()
        except Exception:
            pass


def controller_cfg(controller: Any) -> Any:
    return getattr(controller, "config", None)


# --------------------------------------------------------------------------- about page
_ABOUT_LINKS = (
    ("GITHUB RELEASES", RELEASES_URL),
    ("WARFRAME.MARKET", "https://warframe.market"),
    ("EULA WARFRAME", "https://www.warframe.com/en/eula"),
    ("ALECAFRAME FAQ", "https://docs.alecaframe.com/faq"),
)


class AboutPage(QWidget):
    def __init__(self, controller: Any, window: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._window = window
        self.setStyleSheet(_ABOUT_QSS)  # локальные роли #aboutBrand / #aboutVersion
        self._build()

    def _build(self) -> None:
        # Страница длиннее окна 780 px — свой скролл, как у «Настроек» (иначе низ обрезается).
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        holder.setObjectName("page")
        scroll.setWidget(holder)
        outer.addWidget(scroll)

        root = QVBoxLayout(holder)
        root.setContentsMargins(theme.PAGE_PAD_X, 18, theme.PAGE_PAD_X, 16)
        root.setSpacing(0)

        # Шапка — на всю ширину контента 912 px, как на других страницах (W11); текстовые
        # карточки — читаемая колонка 800 px внутри (ANALYSIS §5.6).
        column = QWidget()
        column.setMaximumWidth(912)
        col = QVBoxLayout(column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        root.addWidget(column, 1)

        # Kicker → H1 «О ПРОГРАММЕ» (Forum CAPS) → sub (#pageSub — его требует
        # test_page_subtitles_removed) → 1 px золотая линейка с ромбом.
        _add_page_header(
            col,
            "О программе",
            "HavvFrame — цены реликвий и инвентарь Warframe поверх игры",
            kicker_text="Система",
        )

        content = QWidget()
        content.setMaximumWidth(800)
        inner = QVBoxLayout(content)
        inner.setContentsMargins(0, 9, 0, 0)
        inner.setSpacing(12)
        col.addWidget(content)

        # --- верхний блок: знак, wordmark, версия, tagline (ChamferPanel: BG_PANEL +
        # BORDER_GOLD со срезом 8 px; fallback — #hero из темы)
        hero = _gold_panel()
        lay = QVBoxLayout(hero)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        h = QHBoxLayout()
        h.setSpacing(14)
        from .icons import make_app_icon

        icon = QLabel()
        icon.setPixmap(make_app_icon(48).pixmap(48, 48))
        icon.setFixedSize(48, 48)
        h.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        t = QVBoxLayout()
        t.setSpacing(1)
        brand = QLabel("HavvFrame")
        brand.setObjectName("aboutBrand")  # локальная роль: Forum 27 / GOLD_BRIGHT
        ver = QLabel(theme.caps(f"Версия {__version__}"))
        ver.setObjectName("aboutVersion")  # локальная роль: Exo 10.5 / 600 / GOLD
        t.addWidget(brand)
        t.addWidget(ver)
        h.addLayout(t)
        h.addStretch(1)
        lay.addLayout(h)
        tagline = QLabel("Warframe-компаньон: цены наград, инвентарь и учёт платины.")
        tagline.setObjectName("dim")
        tagline.setWordWrap(True)
        lay.addWidget(tagline)
        desc = QLabel(
            "Показывает цены наград реликвий прямо на экране наград Warframe, считает дукаты "
            "и подсказывает, что уже есть в инвентаре и для каких сетов не хватает деталей."
        )
        desc.setWordWrap(True)
        lay.addWidget(desc)
        inner.addWidget(hero)

        # --- обновления (B4): без фиктивной «проверки» — честный текст + логи/проверка готовности
        card3, l3 = _card_layout()
        l3.addWidget(_section_title("ОБНОВЛЕНИЯ"))
        self._updates_label = QLabel(_updates_text())
        self._updates_label.setObjectName("dim")
        self._updates_label.setWordWrap(True)
        self._updates_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        l3.addWidget(self._updates_label)
        self._about_releases_btn = _link_button("GitHub Releases", RELEASES_URL)
        l3.addWidget(self._about_releases_btn, 0, Qt.AlignmentFlag.AlignLeft)
        l3.addWidget(_hairline(theme.BORDER_SOFT))
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        btn_logs = _caps(QPushButton("Открыть папку логов"))
        btn_logs.setObjectName("secondary")
        btn_logs.clicked.connect(lambda: self._controller.open_logs_dir())
        row2.addWidget(btn_logs)
        btn_check = _caps(QPushButton("Проверить готовность"))
        btn_check.setObjectName("ghost")
        btn_check.clicked.connect(lambda: self._window.open_selfcheck_dialog())
        row2.addWidget(btn_check)
        row2.addStretch(1)
        l3.addLayout(row2)
        inner.addWidget(card3)

        # --- что нового (changelog 0.9.0; дословно совпадает с dialogs.ABOUT_CHANGELOG)
        cn, ln = _card_layout(spacing=8)
        ln.addWidget(_section_title("ЧТО НОВОГО"))
        for line in (
            "LedgerX — самостоятельный учёт: целостные транзакции, ручные сверки стеков, рангов, оборудования, валют, профиля и кузницы, живая платина, подтверждаемые WFM-продажи, резервные копии и очистка истории.",
            "LedgerX: типизированные операции, кузница по заказам и XP экземпляров.",
            "OCR: сканер инвентаря и реликвий, калибровка, фоновый монитор, накопление наблюдений и авто-применение надёжных изменений.",
            "Полный реестр предметов: известные новые предметы добавляются после двух чистых OCR-сессий, нераспознанные — в очередь «Сверить стеки».",
            "Интерфейс: вкладка «Моды», «Обновить цены» в режиме AlecaFrame, просмотр операций, кузницы и экземпляров LedgerX.",
            "Надёжность: OCR-монитор возобновляется для уже открытого экрана, выбирает монитор Warframe и убирает временные файлы OCR.",
        ):
            ln.addWidget(_bullet(line))
        inner.addWidget(cn)

        # --- что умеет
        c2, l2 = _card_layout(spacing=8)
        l2.addWidget(_section_title("ЧТО УМЕЕТ"))
        for line in (
            "Показывает цены наград реликвий на экране наград и считает дукаты.",
            "Показывает инвентарь: прайм-хлам, моды, мистификаторы и предметы — с сортировкой по количеству и цене.",
            "Собирает реликвии: все реликвии игры и твой запас, фильтр по эре и сортировка по ценности наград.",
            "Ведёт профиль: платина, кредиты, дукаты и прогресс прайм-коллекции.",
            "Проверка готовности подскажет, что настроить: игру, распознавание экрана, учёт и Warframe.Market.",
        ):
            l2.addWidget(_bullet(line))
        inner.addWidget(c2)

        # --- безопасность, данные и ссылки
        cs, ls = _card_layout(spacing=8)
        ls.addWidget(_section_title("БЕЗОПАСНОСТЬ И ССЫЛКИ"))
        for text in (
            "Игра не изменяется: HavvFrame не читает память, не перехватывает трафик, не меняет "
            "файлы игры и не автоматизирует ввод.",
            "Используются только EE.log, скриншоты экрана наград (OCR), публичный API Warframe.Market "
            "и локальный кэш AlecaFrame.",
            "HavvFrame не связан с Digital Extremes и Warframe.Market. Стороннее ПО в Warframe — "
            "«use at your own risk».",
        ):
            lab = QLabel(text)
            lab.setWordWrap(True)
            lab.setObjectName("dim")
            ls.addWidget(lab)
        links = QHBoxLayout()
        links.setSpacing(18)
        for title, url in _ABOUT_LINKS:
            links.addWidget(_link_button(title, url))
        links.addStretch(1)
        ls.addLayout(links)
        lic = QLabel("Шрифты Forum, Exo 2 и Fira Sans распространяются по лицензии SIL Open Font License.")
        lic.setObjectName("hint")
        lic.setWordWrap(True)
        ls.addWidget(lic)
        inner.addWidget(cs)

        col.addStretch(1)
        foot = QLabel(f"HavvFrame {__version__} · неофициальный компаньон Warframe")
        foot.setObjectName("muted")
        col.addWidget(foot)
