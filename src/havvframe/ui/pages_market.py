"""Warframe.Market page (0.8.0 «Warframe UI»; 0.8.2 — поиск, сортировка, массовые действия).

Экран построен как строгая таблица на холодном графите (ANALYSIS §5.2 + ревью раунда 1):
  * шапка как у остальных экранов: ``chrome.kicker`` «ТОРГОВЛЯ · WARFRAME.MARKET» →
    Forum CAPS H1 «МОИ ОРДЕРА» → обычный подзаголовок Fira 12 TEXT_DIM →
    ``chrome.GoldRule`` (1 px BORDER_GOLD + ромб); ширина контента 912 px;
  * account-strip — плоская панель BG_PANEL + 1 px BORDER (#statTile): WFM-знак,
    CAPS «АККАУНТ» + бейдж-состояние «В СЕТИ» / «НЕ В СЕТИ» (не команда!),
    статус «Вход выполнен: … · подтверждён · ордеров на продажу: N», поля входа/токена,
    одна строка hint + ссылка-тултип «Подробнее о входе»; ghost «Выйти» — только при входе;
  * сводка + чипы-фильтры ВСЕ/ВИДИМЫЕ/СКРЫТЫЕ (#chip) и таблица: шапка #tableHead
    (ПРЕДМЕТ / ЦЕНА / КОЛ-ВО / СТАТУС / ДЕЙСТВИЯ, зазор 12–16 px), группы #sectionCap
    с hairline, строки #orderRow 56 px, низ 1 px BORDER_SOFT, hover BG_HOVER,
    скрытые — ROW_HIDDEN_BG; цена — Fira 15/600 GOLD_BRIGHT (tabular), статус —
    #badge[tone=success|muted]; в строке одна обрамлённая #orderSold «ПРОДАНО»,
    остальные действия — ghost-текст #orderBtn / #orderDanger (hover — золото/красный);
  * таб-полоса показывается только при 2+ вкладках (сейчас одна — не дублируем H1);
    кнопки _tab_buttons/_panels всё равно созданы (set_tab и тест-хуки живы);
  * пустые состояния: компактная панель сразу под сводкой (без 233 px пустоты и
    огромной рамки); без входа — одна muted-строка сразу под формой;
  * адаптив: 1130–1200+ px — таблица с #tableHead; уже ~1110 px (до 1000 px min) —
    двухстрочные строки по схеме ANALYSIS (имя во всю ширину, meta-строка под ним)
    и компактная шапка «ПРЕДМЕТ … ДЕЙСТВИЯ», чтобы имя не сжималось до пары букв.

0.8.2 (фидбек владельца) — тулбар над таблицей, виден только при входе и наличии ордеров:
  * поиск ``#search`` (QLineEdit с clear-button): подстрока по всем словам запроса в
    ru_name + en_name + slug/item_id; casefold, «ё»→«е», пунктуация/«_»/«-» = пробел.
    Например «arg»/«bronco» находят русские строки через en_name/slug. Строки не
    пересоздаются (setVisible) → найденный ордер сразу доступен для Скрыть/Продано/…
    Работает вместе с чипами ВСЕ/ВИДИМЫЕ/СКРЫТЫЕ и сортировкой.
  * сортировка ``#sort`` (QComboBox): «Как на WFM» (исходный порядок ответа, новые
    сверху; по умолчанию), «Цена: дешевле → дороже», «Цена: дороже → дешевле»,
    «Сначала старые», «Сначала новые». Сортировка действует ВНУТРИ групп «ПРАЙМ ХЛАМ»
    и «ДРУГОЕ» (порядок групп не меняется). «Старые/новые» — по ``createdAt`` (WFM v2);
    если timestamp нет ни у одного ордера — fallback по порядку списка WFM (новые
    первыми, поэтому «сначала старые» = reversed). Выбор сохраняется при обновлении.
  * массовые действия в строке сводки: «Скрыть всё» (#orderBtn) и «Отменить всё»
    (#orderDanger). MF1 (UX-раунд 4): действуют на ПОКАЗАННЫЕ строки (поиск + фильтр):
    ``_bulk_targets("hide")`` = видимые среди показанных; ``_bulk_targets("cancel")`` =
    все показанные; ``_order_rows``/``isHidden`` — источник истины. Кнопки disabled,
    если по показанным нечего делать (пустой фильтр/поиск → обе; «СКРЫТЫЕ» без
    видимых → hide disabled). Оба действия в два клика: armed-текст адаптивный —
    без поиска/фильтра «Точно скрыть все N?» / «Точно отменить все N?», с активным
    поиском/фильтром «Точно скрыть N видимый/видимых?» / «Точно отменить N
    показанный/показанных?» (авто-сброс через 4 с). Tooltip явно говорит область
    («среди показанных (поиск/фильтр)») и необратимость cancel («сняты с
    Warframe.Market необратимо»). На время работы кнопки disabled, в сводке прогресс
    «Скрываю ордера… 2 из 3» (total = число показанных целей). Контроллер:
    ``market_hide_all_orders(ids)`` / ``market_cancel_all_orders(ids)`` (batch-воркер
    ~3 записи/с, прогресс ``batch_progress``, итог ``orders_bulk_done`` + notice/error
    + refresh); если batch-метода нет — fallback на одиночные ``market_update_order`` /
    ``market_delete_order``; если нет и их — спокойное сообщение, без падения.
  * сводка (MF2 + MF3 раунда 4b): при активном поиске/фильтре базовая часть НЕ
    показывается (иначе не влезала на 1000/1130) — только релевантное: поиск +
    фильтр ≠ all → «найдено во всех: N · показано: M» (совпадения по всем ордерам
    без фильтра); поиск при фильтре all → «найдено: N»; только фильтр →
    «показано: M». Базовые счётчики «ордеров на продажу: T · видимых: V · скрытых: H»
    — только без поиска/фильтра (как раньше). Полный разбор (база + показано/
    найдено + запрос + имя фильтра) — в tooltip `_orders_summary`. Измерено на
    1000×660 и 1130×780: idle/search/filter/search+filter × idle/hide-armed/
    cancel-armed — summary.width()==sizeHint(), кнопки не обрезаны, gap > 0,
    правый край = контент; скрывать базу на armed не понадобилось.
  * пустое состояние (MF2): нет совпадений по всем → «Ничего не найдено по запросу
    «…»» + «Сбросить поиск»; совпадения есть, но фильтр их скрыл → «В этом фильтре
    совпадений нет» + «Искать во всех» (снимает фильтр, запрос сохраняет) +
    «Сбросить поиск»; фильтр без поиска пуст → «В ЭТОМ ФИЛЬТРЕ ОРДЕРОВ НЕТ» +
    «Показать все». Шапка таблицы и заголовки групп при нуле результатов скрываются.
  * свойства строки для тестов: ``orderId``, ``orderPrice``, ``orderHidden``,
    ``searchText`` (нормализованный haystack), ``groupKey``; хуки: ``_search``,
    ``_sort_combo``, ``_order_sort``, ``_btn_hide_all``, ``_btn_cancel_all``,
    ``_bulk_busy``, ``_bulk_armed``, ``_no_results_label``, ``_no_results_btn``,
    ``_no_results_all_btn``, ``_no_results_mode``, ``_order_counts``,
    ``_bulk_targets``, ``_bulk_scope_active``, ``_bulk_armed_label``,
    ``_apply_order_filter``, ``_no_results_action``, ``_no_results_all_action``.
    ``_no_results_btn`` — основная кнопка как раньше («Сбросить поиск» в поисковых
    случаях, «Показать все» у пустого фильтра); ``_no_results_all_btn`` — новая
    «Искать во всех» (видна только в случае «совпадения скрыты фильтром»).
    При поиске/фильтре `_orders_summary.toolTip()` содержит полный разбор
    (базовые счётчики + «Показано: M из T» + найдено/запрос/фильтр).

Логика 0.4.x сохранена: только GET /v2/orders/my; «Продано» открывает
``SoldDialog``, «Изменить» — ``SellDialog``, «Отменить» — подтверждение inline
(второй клик, авто-сброс через 4 с), «Скрыть/Показать» — ``market_update_order``.

Тест-хуки (``_status``, ``_login_row``, ``_token_row``, ``_logged_row``,
``_email``, ``_password``, ``_btn_login``, ``_token_edit``, ``_btn_token``,
``_btn_refresh``, ``_btn_logout``, ``_tab_buttons``, ``_panels``, ``_orders_summary``,
``_orders_body``, ``_order_rows``, ``_sold_dialog``, ``_sell_dialog``) и тексты
кнопок/статусов («Продано», «Изменить», «Скрыть»/«Показать», «Отменить»,
«видимый»/«скрыт», «ПРАЙМ ХЛАМ — N») сохранены.  QSS не умеет text-transform,
поэтому CAPS для этих подписей рисуется через ``QFont.setCapitalization`` —
``.text()`` остаётся прежним.

Локальные роли (нет в theme.QSS, определены в ``_LOCAL_QSS``): #marketSub,
#marketSummary, #tableHeadCell, #orderName, #orderRank, #orderPrice, #orderQty,
#orderIcon, #orderRule, #marketEmptyHint + fallback #marketKicker (только если
chrome.py недоступен) + минимальный override #tableHead (padding 0: отступы
раскладывает строка) и ``#orderBtn[armed="true"]`` (armed-вид «Скрыть всё»).
Стили кнопок строки (#orderSold/#orderBtn/#orderDanger), их hover и armed-состояние
«Точно отменить?» — целиком из theme.QSS (round 2), локально не дублируются.
``chrome.kicker`` / ``chrome.GoldRule`` используются, если chrome.py доступен;
иначе — локальный fallback.
"""
from __future__ import annotations

import html
import time
from datetime import datetime, timezone
from string import Template
from typing import Any, Callable, Optional, Sequence

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QCursor, QFont, QFontMetrics, QPainter, QPalette
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .icons import wfm_logo_pixmap
from .item_icons import preferred_path as preferred_icon_path

try:  # 0.8.0 round 2: общий chrome (kicker/GoldRule) — появляется параллельно с темой
    from . import chrome as _chrome
except Exception:  # noqa: BLE001 - fall back to local kicker/rule until chrome.py lands
    _chrome = None

__all__ = ["MarketPage", "format_orders_html"]

#: Warframe.Market order categories that belong to the «Прайм хлам» tab.
_PRIME_CATEGORIES = ("prime_blueprint", "prime_part")

#: Tabs of the page: «Мои ордера» now; future: продажа, массовая продажа, …
_MARKET_TABS: list[tuple[str, str]] = [("orders", "МОИ ОРДЕРА")]

# ---- table layout (0.8.0 §5.2): one strict 56 px row -------------------------
_ROW_PAD_X = 12
_ICON_COL = 34
#: S8: 12 px между колонками + правые края цен/кол-ва дают 12–16 px между словами
#: шапки (ЦЕНА → КОЛ-ВО = 14 px, КОЛ-ВО → СТАТУС = 12 px).
_COL_GAP = 12
_PRICE_COL = 64  # хватает «9999 пл.» (58 px) с запасом; «ВИДИМЫЙ» badge = 78 px
_QTY_COL = 50  # «×100 шт.» = 48 px
_STATUS_COL = 80
#: W2: после перехода #orderBtn/#orderDanger на ghost-текст (тема round 2) блок действий
#: — 81 (ПРОДАНО) + 80 + 76 (ПОКАЗАТЬ) + 83 + 3×2 = 326 px; скрытая строка — самая
#: широкая, по ней выравнивается колонка ДЕЙСТВИЯ и шапка.
_ACTIONS_MIN = 326
#: W2: ghost-кнопки имеют по 6 px внутреннего padding → spacing 2 даёт 14–15 px между
#: подписями (СКРЫТЬ/ИЗМЕНИТЬ/ОТМЕНИТЬ) без «фермы» обрамлённых боксов.
_ACTIONS_GAP = 2
_ROW_H = theme.ROW_H_TALL  # 56
_ARM_RESET_MS = 4000
#: Ниже этой ширины страницы (окно ≲ 1110 px) таблица перестраивается в двухстрочные
#: строки по ANALYSIS §5.2 (имя во всю ширину, meta-строка под ним): на 1000 px имя
#: не сжимается до «Зефир П…».  При 1130–1200 px — строгая таблица с #tableHead.
_COMPACT_BELOW = 880

# ---- 0.8.2: сортировка, поиск (RU + EN), массовые действия --------------------
#: Пункты #sort. «wf» — исходный порядок ответа WFM (новые сверху), его же отдаёт
#: ``my_sell_orders()``; «oldest/newest» — по ``createdAt`` (WFM v2), а если timestamp
#: не пришёл ни у одного ордера — по порядку списка WFM (новые первыми → oldest = reversed).
_ORDER_SORTS: list[tuple[str, str]] = [
    ("wf", "Как на WFM"),
    ("price_asc", "Цена: дешевле → дороже"),
    ("price_desc", "Цена: дороже → дешевле"),
    ("oldest", "Сначала старые"),
    ("newest", "Сначала новые"),
]
_BULK_ARM_RESET_MS = 4000

#: 0.8.0 — локальные роли экрана «Мои ордера» (и минимальные override'ы ролей темы).
#: Подмешиваются к общему QSS только на этой странице (``self.setStyleSheet``).
_LOCAL_QSS = Template(
    r"""
/* ---------- 0.8.0 local market roles (not in theme.QSS) ---------- */
QLabel#marketSub {
    font-family: $STACK_BODY; color: $TEXT_DIM; font-size: 12px; font-weight: 400;
}
/* fallback, только если chrome.kicker ещё нет (иначе стиль даёт chrome) */
QLabel#marketKicker {
    font-family: $STACK_CAPS; color: $GOLD; font-size: 10px; font-weight: 600;
    letter-spacing: 2.0px;
}
QLabel#marketSummary {
    font-family: $STACK_CAPS; color: $TEXT_DIM; font-size: 11px; font-weight: 600;
    letter-spacing: 1.0px;
}
QLabel#tableHeadCell {
    font-family: $STACK_CAPS; color: $TEXT_DIM; font-size: 11px; font-weight: 600;
    letter-spacing: 1.3px;
}
/* theme #tableHead carries padding 0 12px; the row lays its own 12 px margins out */
QFrame#tableHead { padding: 0px; min-height: 28px; max-height: 28px; }
QLabel#orderName {
    font-family: $STACK_BODY; color: $TEXT; font-size: 13px; font-weight: 500;
}
QLabel#orderName[hidden="true"] { color: $TEXT_DIM; }
QLabel#orderRank {
    font-family: $STACK_CAPS; color: $GOLD_DIM; font-size: 10px; font-weight: 600;
    letter-spacing: 0.9px;
}
QLabel#orderPrice {
    font-family: $STACK_BODY; color: $GOLD_BRIGHT; font-size: 15px; font-weight: 600;
}
QLabel#orderPrice[hidden="true"] { color: $GOLD; }
QLabel#orderQty {
    font-family: $STACK_BODY; color: $TEXT_DIM; font-size: 12px; font-weight: 500;
}
QLabel#orderQty[hidden="true"] { color: $TEXT_MUTED; }
QLabel#orderIcon {
    background: $BG_PANEL; border: 1px solid $BORDER_SOFT; color: $TEXT_MUTED; font-size: 15px;
}
QLabel#marketEmptyHint {
    font-family: $STACK_BODY; color: $TEXT_MUTED; font-size: 12px; font-weight: 400;
}
QFrame#orderRule { background: $BORDER; border: none; }
/* «Точно скрыть все N?» — armed-состояние ghost-кнопки «Скрыть всё» (локальный state;
   для «Отменить всё» armed-вид #orderDanger[armed="true"] уже задан в theme.QSS). */
QPushButton#orderBtn[armed="true"] { background: $GOLD_SURFACE; color: $GOLD_BRIGHT; }
/* Кнопки строки (#orderSold/#orderBtn/#orderDanger), их hover и armed-состояние
   «Точно отменить?» задаёт theme.QSS (0.8.0 round 2) — локально не дублируем. */
"""
).substitute(theme._tokens())


# --------------------------------------------------------------------------- small helpers
def _caps(widget: Any) -> None:
    """Показать подпись виджета в CAPS, не меняя ``widget.text()`` (QSS не умеет text-transform).

    Нужно для кнопок/статусов, чьи строки зафиксированы тестами в обычном регистре:
    «Продано», «Изменить», «Скрыть», «видимый»/«скрыт», «ордеров на продажу: 1».
    """
    try:
        font = widget.font()
        font.setCapitalization(QFont.Capitalization.AllUppercase)
        widget.setFont(font)
    except Exception:  # noqa: BLE001 - never let a font quirk break the page
        pass


def _kicker(text: str) -> QLabel:
    """GOLD-CAPS kicker над H1 (0.8.0 round 2): общий ``chrome.kicker`` или локальный fallback."""
    if _chrome is not None and hasattr(_chrome, "kicker"):
        try:
            return _chrome.kicker(text)
        except Exception:  # noqa: BLE001 - chrome API drift must not break the page
            pass
    lab = QLabel(theme.caps(text))
    lab.setObjectName("marketKicker")
    return lab


def _gold_rule() -> QWidget:
    """1 px BORDER_GOLD под шапкой: общий ``chrome.GoldRule`` или локальная линия."""
    if _chrome is not None and hasattr(_chrome, "GoldRule"):
        try:
            return _chrome.GoldRule()
        except Exception:  # noqa: BLE001
            pass
    line = QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet(f"background: {theme.BORDER_GOLD}; border: none;")
    return line


# --------------------------------------------------------------------------- 0.8.2: search / sort helpers
def _order_price(order: Any) -> int:
    """Цена ордера в платине (int); мусор → 0 (для сортировки)."""
    try:
        return int(order.get("platinum") or 0)
    except (AttributeError, TypeError, ValueError):
        return 0


def _order_created_ts(order: Any) -> Optional[float]:
    """``createdAt`` (WFM v2, ISO-8601) / epoch → секунды; ``None``, если поля нет/не разобрать.

    WFM отдаёт ``createdAt``/``updatedAt`` в ISO с ``Z``; на всякий случай понимаем и
    числовой epoch (секунды или миллисекунды) и имена ``created_at``/``created``.
    """
    if not isinstance(order, dict):
        return None
    for key in ("createdAt", "created_at", "created"):
        raw = order.get(key)
        if raw is None or raw == "":
            continue
        if isinstance(raw, (int, float)):
            value = float(raw)
            return value / 1000.0 if value > 1e11 else value
        text = str(raw).strip()
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:  # noqa: BLE001 - not ISO; maybe numeric string
            try:
                value = float(text)
                return value / 1000.0 if value > 1e11 else value
            except (TypeError, ValueError):
                continue
    return None


def _norm_search(text: Any) -> str:
    """Нормализация для поиска RU/EN: casefold, «ё»→«е», пунктуация/«_»/«-» → пробелы."""
    s = str(text or "").casefold().replace("ё", "е")
    for ch in ("_", "-", ":", "(", ")", "/", "\\", ".", ",", "«", "»", '"', "'", "—", "–"):
        s = s.replace(ch, " ")
    return " ".join(s.split())


def _search_matches(haystack: str, query: str) -> bool:
    """Все слова нормализованного запроса должны встретиться в haystack (AND)."""
    tokens = query.split()
    return bool(tokens) and all(tok in haystack for tok in tokens)


def _ru_plural(n: int, one: str, few: str, many: str) -> str:
    """Русская форма слова для числа N: 1 видимый / 2 видимых / 5 видимых."""
    try:
        n = abs(int(n))
    except (TypeError, ValueError):
        return many
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return few
    return many


class _ElidedLabel(QLabel):
    """QLabel имени предмета: рисует многоточие по фактической ширине, но хранит полный ``.text()``.

    Строка таблицы адаптивна (1130–1200 px): длинное имя поджимается, а тесты/тултип
    по-прежнему видят полное название.  Цвет/шрифт приходят из QSS (``#orderName``).
    """

    def __init__(self, text: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def _text_height(self) -> int:
        return QFontMetrics(self.font()).height()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(40, self._text_height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, self._text_height())

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        try:
            self.ensurePolished()
            painter = QPainter(self)
            painter.setFont(self.font())
            painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
            metrics = QFontMetrics(self.font())
            text = metrics.elidedText(self.text(), Qt.TextElideMode.ElideRight, max(0, self.width()))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text
            )
            painter.end()
        except Exception:  # noqa: BLE001 - fallback to the plain QLabel painting
            super().paintEvent(event)


# --------------------------------------------------------------------------- orders rendering
def _order_item_info(controller: Any, item_id: str) -> dict[str, Any]:
    catalog = getattr(controller, "catalog", None)
    if catalog is None or not item_id:
        return {}
    try:
        info = catalog.get_item(item_id)
    except Exception:  # noqa: BLE001
        info = None
    return dict(info) if isinstance(info, dict) else {}


def format_orders_html(orders: Sequence[dict[str, Any]], controller: Any) -> str:
    """Render own sell orders (read-only) as QLabel-friendly rich text.

    Prime-junk orders («Прайм хлам» — the 0.4.x scope) are listed first, the rest
    after them.  Prices are per trade (WFM ``platinum``), quantity is the stock.
    0.8.0: цвета — токены темы (GOLD/GOLD_BRIGHT/TEXT/TEXT_DIM/TEXT_MUTED).
    """
    sells = [o for o in (orders or []) if isinstance(o, dict) and str(o.get("type") or "") == "sell"]
    if not sells:
        return (
            f"<span style='color:{theme.TEXT_MUTED}'>Своих ордеров на продажу нет. "
            "Здесь появятся ордера, выставленные на Warframe.Market.</span>"
        )

    def _row(o: dict[str, Any]) -> str:
        item_id = str(o.get("itemId") or o.get("item_id") or "")
        info = _order_item_info(controller, item_id)
        name = html.escape(str(info.get("ru_name") or item_id or "—"))
        try:
            price = int(o.get("platinum") or 0)
        except (TypeError, ValueError):
            price = 0
        try:
            qty = int(o.get("quantity") or 0)
        except (TypeError, ValueError):
            qty = 0
        bits = [
            f"<b style='color:{theme.GOLD_BRIGHT}'>{price} пл.</b>",
            f"<span style='color:{theme.TEXT_DIM}'>×{qty} шт.</span>",
        ]
        rank = o.get("rank")
        if rank is not None:
            bits.append(
                f"<span style='color:{theme.TEXT_DIM}'>ранг {html.escape(str(rank))}</span>"
            )
        if o.get("visible") is False:
            bits.append(f"<span style='color:{theme.TEXT_MUTED}'>скрыт</span>")
        return (
            f"<div style='margin:4px 0'><span style='color:{theme.TEXT}'>{name}</span>"
            " — " + " · ".join(bits) + "</div>"
        )

    prime = [
        o
        for o in sells
        if str(
            _order_item_info(controller, str(o.get("itemId") or o.get("item_id") or "")).get("category")
            or ""
        )
        in _PRIME_CATEGORIES
    ]
    other = [o for o in sells if o not in prime]
    parts: list[str] = []
    if prime:
        parts.append(
            f"<div style='color:{theme.GOLD};font-weight:700;letter-spacing:1.4px;margin-top:2px'>"
            f"ПРАЙМ ХЛАМ — {len(prime)}</div>"
        )
        parts.extend(_row(o) for o in prime)
    if other:
        parts.append(
            f"<div style='color:{theme.GOLD};font-weight:700;letter-spacing:1.4px;margin-top:10px'>"
            f"ДРУГОЕ — {len(other)}</div>"
        )
        parts.extend(_row(o) for o in other)
    return "".join(parts)


# --------------------------------------------------------------------------- page
class MarketPage(QWidget):
    """Warframe.Market account page: account strip + tabs («Мои ордера», …)."""

    def __init__(self, controller: Any, window: Any = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._window = window
        self._tab = "orders"
        self._tab_buttons: dict[str, QPushButton] = {}
        self._panels: dict[str, QWidget] = {}
        self._order_rows: list[Any] = []
        self._icon_labels: dict[str, list[Any]] = {}
        self._order_filter = "all"
        self._filter_buttons: dict[str, QPushButton] = {}
        self._group_headers: list[QWidget] = []
        self._table_head: Optional[QWidget] = None
        self._no_results: Optional[QWidget] = None
        self._no_results_label: Optional[QLabel] = None
        self._no_results_btn: Optional[QPushButton] = None
        self._no_results_all_btn: Optional[QPushButton] = None
        self._no_results_mode = ""
        # 0.8.2: поиск (RU/EN), сортировка, массовые действия
        self._search_query = ""
        self._order_sort = "wf"
        self._order_counts: tuple[int, int, int] = (0, 0, 0)
        self._bulk_busy = ""
        self._bulk_armed: Optional[str] = None
        self._bulk_timer = QTimer(self)
        self._bulk_timer.setSingleShot(True)
        self._bulk_timer.timeout.connect(self._reset_bulk_arm)
        self._compact = False
        self._last_state: dict[str, Any] = {}
        self._sell_dialog: Optional[Any] = None
        self._sold_dialog: Optional[Any] = None
        # Stage 6: persisted WFM pending sale observations («Требуют подтверждения»).
        self._pending_box: Optional[QFrame] = None
        self._pending_title: Optional[QLabel] = None
        self._pending_rows_layout: Optional[QVBoxLayout] = None
        self._pending_rows: list[Any] = []
        self._pending_dialog: Optional[Any] = None
        self._delete_armed: Optional[str] = None
        self._sold_armed: Optional[str] = None
        self._delete_btn: Optional[QPushButton] = None
        self._delete_timer = QTimer(self)
        self._delete_timer.setSingleShot(True)
        self._delete_timer.timeout.connect(self._reset_delete_arm)
        self._build()
        self.refresh_account_ui()
        try:
            controller.account_changed.connect(self._on_account_changed)
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signal
            pass
        # 0.8.2: итог/прогресс массовых «Скрыть всё»/«Отменить всё» (у fake-контроллеров
        # этих сигналов может не быть — тогда UI завершает busy сам после вызова).
        for sig_name, slot in (
            ("orders_bulk_done", self._on_bulk_done),
            ("batch_progress", self._on_bulk_progress),
        ):
            sig = getattr(controller, sig_name, None)
            if sig is not None:
                try:
                    sig.connect(slot)
                except Exception:  # noqa: BLE001
                    pass
        icons = getattr(controller, "icons", None)
        if icons is not None:
            try:
                icons.icon_ready.connect(self._on_icon_ready)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        self.setStyleSheet(_LOCAL_QSS)
        root = QVBoxLayout(self)
        root.setContentsMargins(theme.PAGE_PAD_X, theme.PAGE_PAD_TOP, theme.PAGE_PAD_X, 18)
        root.setSpacing(12)

        # --- header: kicker → Forum H1 → Fira sub + actions → 1 px BORDER_GOLD ------
        # (0.8.0 round 2 / W2: та же шапка, что у остальных экранов — kicker, обычный
        #  подзаголовок Fira 12 TEXT_DIM и золотая линейка на всю ширину 912.)
        head_wrap = QVBoxLayout()
        head_wrap.setContentsMargins(0, 0, 0, 0)
        head_wrap.setSpacing(0)
        head_wrap.addWidget(_kicker("Торговля · Warframe.Market"))
        head_wrap.addSpacing(3)
        head = QHBoxLayout()
        head.setSpacing(12)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("МОИ ОРДЕРА")
        title.setObjectName("pageTitle")
        titles.addWidget(title)
        sub = QLabel("Ордера на продажу и вход в аккаунт Warframe.Market")
        # NB: not #pageSub — 0.4.9 test forbids pageSub on this page; local role instead.
        sub.setObjectName("marketSub")
        titles.addWidget(sub)
        head.addLayout(titles, 1)

        self._logged_row = QWidget()
        lg = QHBoxLayout(self._logged_row)
        lg.setContentsMargins(0, 0, 0, 0)
        lg.setSpacing(14)
        self._btn_refresh = QPushButton("Обновить ордера")
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.clicked.connect(self._refresh_clicked)
        _caps(self._btn_refresh)
        lg.addWidget(self._btn_refresh)
        self._btn_logout = QPushButton("Выйти")
        self._btn_logout.setObjectName("ghost")
        self._btn_logout.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_logout.clicked.connect(self._logout_clicked)
        _caps(self._btn_logout)
        lg.addWidget(self._btn_logout)
        head.addWidget(self._logged_row, 0, Qt.AlignmentFlag.AlignBottom)
        head_wrap.addLayout(head)
        head_wrap.addSpacing(8)
        head_wrap.addWidget(_gold_rule())
        root.addLayout(head_wrap)

        # --- account strip: one flat BG_PANEL + 1 px BORDER panel ----------------
        strip = QFrame()
        strip.setObjectName("statTile")
        sa = QVBoxLayout(strip)
        sa.setContentsMargins(16, 12, 16, 12)
        sa.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(12)
        logo = QLabel()
        pm = wfm_logo_pixmap(22)
        if not pm.isNull():
            logo.setPixmap(pm)
        logo.setFixedWidth(28)
        logo.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        top.addWidget(logo, 0, Qt.AlignmentFlag.AlignTop)

        info = QVBoxLayout()
        info.setSpacing(4)
        cap_row = QHBoxLayout()
        cap_row.setSpacing(8)
        tick = QFrame()
        tick.setFixedSize(5, 5)
        tick.setStyleSheet(f"background: {theme.GOLD}; border: none;")
        cap_row.addWidget(tick, 0, Qt.AlignmentFlag.AlignVCenter)
        # S9: без дубля бренда — «WARFRAME.MARKET» уже в kicker и sub; знак WFM слева.
        cap = QLabel("АККАУНТ")
        cap.setObjectName("sectionCap")
        cap_row.addWidget(cap)
        # 0.8.0 round 2 / B6, W7: статус, а не команда — «В СЕТИ» / «НЕ В СЕТИ».
        self._account_badge = QLabel("НЕ В СЕТИ")
        self._account_badge.setObjectName("badge")
        self._account_badge.setProperty("tone", "muted")
        cap_row.addWidget(self._account_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        cap_row.addStretch(1)
        info.addLayout(cap_row)

        self._status = QLabel("")
        self._status.setObjectName("status")
        self._status.setWordWrap(True)
        self._status.setTextFormat(Qt.TextFormat.RichText)
        info.addWidget(self._status)
        top.addLayout(info, 1)
        sa.addLayout(top)

        # login by e-mail + password (logged out only)
        self._login_row = QWidget()
        lr = QHBoxLayout(self._login_row)
        lr.setContentsMargins(0, 0, 0, 0)
        lr.setSpacing(8)
        self._email = QLineEdit()
        self._email.setPlaceholderText("Email Warframe.Market")
        lr.addWidget(self._email, 1)
        self._password = QLineEdit()
        self._password.setPlaceholderText("Пароль")
        self._password.setEchoMode(QLineEdit.EchoMode.Password)
        self._password.returnPressed.connect(self._login_clicked)
        lr.addWidget(self._password, 1)
        self._btn_login = QPushButton("Войти")
        self._btn_login.setObjectName("primary")
        self._btn_login.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_login.clicked.connect(self._login_clicked)
        _caps(self._btn_login)
        lr.addWidget(self._btn_login)
        sa.addWidget(self._login_row)

        # browser-JWT fallback
        self._token_row = QWidget()
        tr = QHBoxLayout(self._token_row)
        tr.setContentsMargins(0, 0, 0, 0)
        tr.setSpacing(8)
        self._token_edit = QLineEdit()
        self._token_edit.setPlaceholderText("Вставить токен из браузера")
        tr.addWidget(self._token_edit, 1)
        self._btn_token = QPushButton("Войти по токену")
        self._btn_token.setObjectName("ghost")
        self._btn_token.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_token.clicked.connect(self._token_clicked)
        _caps(self._btn_token)
        tr.addWidget(self._btn_token)
        sa.addWidget(self._token_row)

        # B5/S9: одна строка вместо стены про DPAPI/verified/Steam; детали — в тултипе ссылки.
        hint_row = QWidget()
        hr = QHBoxLayout(hint_row)
        hr.setContentsMargins(0, 0, 0, 0)
        hr.setSpacing(10)
        hint = QLabel(
            "Токен хранится в защищённом хранилище Windows. "
            "Ордера создаёт только подтверждённый аккаунт."
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        hr.addWidget(hint, 1, Qt.AlignmentFlag.AlignVCenter)
        self._btn_login_help = QPushButton("Подробнее о входе")
        self._btn_login_help.setObjectName("linkBtn")
        self._btn_login_help.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_login_help.setToolTip(
            "Пароль не сохраняется. Токен лежит в защищённом хранилище Windows (DPAPI).\n"
            "Если аккаунт заведён через Steam, Discord или Google — сначала задай пароль "
            "в настройках Warframe.Market."
        )
        _caps(self._btn_login_help)
        self._btn_login_help.clicked.connect(self._show_login_help)
        hr.addWidget(self._btn_login_help, 0, Qt.AlignmentFlag.AlignVCenter)
        sa.addWidget(hint_row)
        root.addWidget(strip)

        # --- tabs: «Мои ордера» now, future tabs are added to _MARKET_TABS ----
        # S9: при одной вкладке полоса не показывается (H1 уже говорит «МОИ ОРДЕРА»);
        # кнопки/панели всё равно создаются — тест-хуки _tab_buttons/_panels и set_tab живы,
        # а вторая вкладка в _MARKET_TABS автоматически включит полосу.
        self._tabs_bar = QWidget()
        tab_block = QVBoxLayout(self._tabs_bar)
        tab_block.setContentsMargins(0, 0, 0, 0)
        tab_block.setSpacing(0)
        tabs = QHBoxLayout()
        tabs.setContentsMargins(0, 0, 0, 0)
        tabs.setSpacing(22)
        for key, label in _MARKET_TABS:
            b = QPushButton(theme.caps(label))
            b.setObjectName("tab")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("active", key == self._tab)
            b.clicked.connect(lambda _=False, k=key: self.set_tab(k))
            self._tab_buttons[key] = b
            tabs.addWidget(b)
        tabs.addStretch(1)
        tab_block.addLayout(tabs)
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {theme.BORDER}; border: none;")
        tab_block.addWidget(line)
        self._tabs_bar.setVisible(len(_MARKET_TABS) > 1)
        root.addWidget(self._tabs_bar)

        # --- orders panel (structured table rows + per-order actions) ----------
        orders_panel = QWidget()
        op = QVBoxLayout(orders_panel)
        op.setContentsMargins(0, 0, 0, 0)
        op.setSpacing(8)

        # --- toolbar (0.8.2): поиск RU/EN (#search + clear-button) · сортировка (#sort)
        #     · чипы видимости (#chip). Скрыта, пока ордеров нет / не вошёл. ------------
        self._toolbar = QWidget()
        tl = QHBoxLayout(self._toolbar)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(8)
        self._search = QLineEdit()
        self._search.setObjectName("search")
        self._search.setClearButtonEnabled(True)
        # короткий placeholder влезает в поле на 1000 px (230 px); полное пояснение — в тултипе
        self._search.setPlaceholderText("Поиск: название (RU/EN)…")
        self._search.setToolTip(
            "Поиск по русскому и английскому названию предмета (и slug); «ё» = «е»"
        )
        self._search.setMinimumWidth(150)
        self._search.textChanged.connect(self._on_search_changed)
        tl.addWidget(self._search, 1)
        self._sort_combo = QComboBox()
        self._sort_combo.setObjectName("sort")
        self._sort_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sort_combo.setToolTip(
            "Сортировка ордеров внутри групп «Прайм хлам» / «Другое». "
            "«Как на WFM» — порядок ответа Warframe.Market (новые сверху)"
        )
        for sort_key, sort_label in _ORDER_SORTS:
            self._sort_combo.addItem(sort_label, sort_key)
        sort_index = self._sort_combo.findData(self._order_sort)
        if sort_index >= 0:
            self._sort_combo.setCurrentIndex(sort_index)
        self._sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        tl.addWidget(self._sort_combo, 0, Qt.AlignmentFlag.AlignVCenter)
        self._chips_bar = QWidget()
        cb = QHBoxLayout(self._chips_bar)
        cb.setContentsMargins(0, 0, 0, 0)
        cb.setSpacing(6)
        for key, label in (("all", "ВСЕ"), ("visible", "ВИДИМЫЕ"), ("hidden", "СКРЫТЫЕ")):
            chip = QPushButton(label)
            chip.setObjectName("chip")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setProperty("active", key == self._order_filter)
            chip.clicked.connect(lambda _=False, k=key: self._set_order_filter(k))
            self._filter_buttons[key] = chip
            cb.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        tl.addWidget(self._chips_bar, 0, Qt.AlignmentFlag.AlignVCenter)
        self._toolbar.setVisible(False)
        op.addWidget(self._toolbar)

        # --- summary line + bulk actions (0.8.2): «Скрыть всё» / «Отменить всё» --------
        self._summary_bar = QWidget()
        sb = QHBoxLayout(self._summary_bar)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(8)
        self._orders_summary = QLabel("")
        self._orders_summary.setObjectName("marketSummary")
        self._orders_summary.setVisible(False)
        _caps(self._orders_summary)
        sb.addWidget(self._orders_summary, 0, Qt.AlignmentFlag.AlignVCenter)
        sb.addStretch(1)
        self._btn_hide_all = QPushButton("Скрыть всё")
        self._btn_hide_all.setObjectName("orderBtn")
        self._btn_hide_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_hide_all.setToolTip(
            "Скрыть все видимые ордера с Warframe.Market (останутся в списке)"
        )
        self._btn_hide_all.clicked.connect(lambda _=False: self._bulk_clicked("hide"))
        _caps(self._btn_hide_all)
        sb.addWidget(self._btn_hide_all, 0, Qt.AlignmentFlag.AlignVCenter)
        self._btn_cancel_all = QPushButton("Отменить всё")
        self._btn_cancel_all.setObjectName("orderDanger")
        self._btn_cancel_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancel_all.setToolTip(
            "Отменить все ордера на продажу — удалить с Warframe.Market (в два клика)"
        )
        self._btn_cancel_all.clicked.connect(lambda _=False: self._bulk_clicked("cancel"))
        _caps(self._btn_cancel_all)
        sb.addWidget(self._btn_cancel_all, 0, Qt.AlignmentFlag.AlignVCenter)
        self._summary_bar.setVisible(False)
        op.addWidget(self._summary_bar)
        # --- stage 6: «Требуют подтверждения (N)» — only when pending exist -------
        self._pending_box = QFrame()
        self._pending_box.setObjectName("pendingSales")
        self._pending_box.setStyleSheet(
            "QFrame#pendingSales { background: transparent; border: 1px solid "
            f"{theme.BORDER_GOLD}; }}"
        )
        pv = QVBoxLayout(self._pending_box)
        pv.setContentsMargins(12, 10, 12, 10)
        pv.setSpacing(6)
        self._pending_title = QLabel("")
        self._pending_title.setObjectName("pendingSalesTitle")
        _caps(self._pending_title)
        pv.addWidget(self._pending_title)
        self._pending_rows_layout = QVBoxLayout()
        self._pending_rows_layout.setContentsMargins(0, 0, 0, 0)
        self._pending_rows_layout.setSpacing(6)
        pv.addLayout(self._pending_rows_layout)
        self._pending_box.setVisible(False)
        # The pending block sits ABOVE the summary/bulk bar (never below the list).
        op.insertWidget(op.indexOf(self._summary_bar), self._pending_box)
        self._orders_scroll = QScrollArea()
        self._orders_scroll.setWidgetResizable(True)
        self._orders_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._orders_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._orders_body = QWidget()
        self._orders_body.setObjectName("ordersBody")
        self._orders_layout = QVBoxLayout(self._orders_body)
        self._orders_layout.setContentsMargins(0, 0, 0, 0)
        self._orders_layout.setSpacing(0)
        self._orders_scroll.setWidget(self._orders_body)
        op.addWidget(self._orders_scroll, 1)
        self._panels["orders"] = orders_panel
        root.addWidget(orders_panel, 1)

    # ------------------------------------------------------------------ responsive
    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        """1000–1110 px (узкое окно) → двухстрочные строки; 1130–1200+ → таблица с #tableHead."""
        super().resizeEvent(event)
        try:
            compact = self.width() < _COMPACT_BELOW
            if compact != self._compact:
                self._compact = compact
                if self._last_state and self._orders_layout is not None:
                    self._render_orders(self._last_state)
        except Exception:  # noqa: BLE001 - never let a resize break the page
            pass

    # ------------------------------------------------------------------ tabs
    def set_tab(self, key: str) -> None:
        if key not in self._panels:
            return
        self._tab = key
        for k, panel in self._panels.items():
            panel.setVisible(k == key)
        for k, b in self._tab_buttons.items():
            b.setProperty("active", k == key)
            b.style().unpolish(b)
            b.style().polish(b)
        # MF1: доступность массовых кнопок зависит от показанных строк — обновляем и при смене вкладки
        try:
            self._update_bulk_buttons()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ actions
    def _show_login_help(self) -> None:
        """«Подробнее о входе»: ссылка-тултип — по клику показываем те же детали, что и hover."""
        try:
            btn = self._btn_login_help
            QToolTip.showText(QCursor.pos(), btn.toolTip(), btn)
        except Exception:  # noqa: BLE001
            pass

    def _login_clicked(self) -> None:
        fn = getattr(self._controller, "market_signin", None)
        if not callable(fn):
            return
        email = self._email.text().strip()
        password = self._password.text()
        try:
            fn(email, password)
        except Exception:  # noqa: BLE001
            pass
        self._password.clear()
        self._status.setText("Выполняю вход…")

    def _token_clicked(self) -> None:
        fn = getattr(self._controller, "market_login_with_token", None)
        if not callable(fn):
            return
        try:
            fn(self._token_edit.text().strip())
        except Exception:  # noqa: BLE001
            pass
        self._token_edit.clear()
        self._status.setText("Проверяю токен…")

    def _logout_clicked(self) -> None:
        fn = getattr(self._controller, "market_logout", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    def _refresh_clicked(self) -> None:
        if self._bulk_busy:
            return  # не перечитываем список посреди массового действия
        fn = getattr(self._controller, "refresh_my_orders", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        self._set_summary("Обновляю список ордеров…")

    # ------------------------------------------------------------------ state
    def _on_account_changed(self) -> None:
        # Страховка для контроллеров без orders_bulk_done: снять busy по общему сигналу.
        if self._bulk_busy and getattr(self._controller, "orders_bulk_done", None) is None:
            self._finish_bulk()
        self.refresh_account_ui()

    def on_show(self) -> None:
        """Called by MainWindow when the page becomes current."""
        self.refresh_account_ui()
        state: dict[str, Any] = {}
        fn = getattr(self._controller, "market_account_status", None)
        if callable(fn):
            try:
                state = dict(fn() or {})
            except Exception:  # noqa: BLE001
                state = {}
        if state.get("logged_in"):
            self._refresh_clicked()

    def _set_account_badge(self, text: str, tone: str) -> None:
        """Status badge of the account strip (tone = success|muted|danger)."""
        self._account_badge.setText(text)
        self._account_badge.setProperty("tone", tone)
        try:
            self._account_badge.style().unpolish(self._account_badge)
            self._account_badge.style().polish(self._account_badge)
        except Exception:  # noqa: BLE001
            pass
        self._account_badge.update()

    def refresh_account_ui(self) -> None:
        state: dict[str, Any] = {}
        fn = getattr(self._controller, "market_account_status", None)
        if callable(fn):
            try:
                state = dict(fn() or {})
            except Exception:  # noqa: BLE001
                state = {}
        available = bool(state.get("available", False))
        logged = bool(state.get("logged_in", False))
        # B6/W7: «Выйти» — только для вошедшего аккаунта (не показываем команду выхода
        # там, где входить некуда). Бейдж — состояние «В СЕТИ» / «НЕ В СЕТИ».
        self._btn_logout.setVisible(False)
        for w in (self._login_row, self._token_row, self._logged_row):
            w.setVisible(False)
        if not available:
            self._status.setText("Аккаунт Warframe.Market недоступен в этой сборке.")
            self._set_account_badge("НЕДОСТУПЕН", "danger")
            # 0.8.2 fix: передаём available=False явно, иначе {} трактовался как «просто не вошёл»
            # и вместо «МОДУЛЬ АККАУНТА НЕДОСТУПЕН» показывалась подсказка входа.
            self._render_orders({"available": False, "logged_in": False})
            self._render_pending_sales(False)
            return
        if logged:
            name = html.escape(str(state.get("name") or "аккаунт"))
            try:
                order_count = int(state.get("orders") or 0)
            except (TypeError, ValueError):
                order_count = 0
            # Rich text keeps «Вход выполнен: <ник>» и «ордеров на продажу: N» целыми
            # подстроками (на них смотрят тесты), расцвечивая только хвост.
            parts = [f"<span style='color:{theme.TEXT}'>Вход выполнен: {name}</span>"]
            if state.get("verified"):
                parts.append(
                    f"<span style='color:{theme.TEXT_MUTED}'> · </span>"
                    f"<span style='color:{theme.GREEN};font-weight:600'>подтверждён</span>"
                )
            parts.append(
                f"<span style='color:{theme.TEXT_MUTED}'> · </span>"
                f"<span style='color:{theme.GOLD_BRIGHT}'>ордеров на продажу: {order_count}</span>"
            )
            self._status.setText("".join(parts))
            self._set_account_badge("В СЕТИ", "success")
            self._logged_row.setVisible(True)
            self._btn_logout.setVisible(True)
        else:
            self._status.setText(
                f"<span style='color:{theme.AMBER}'>Вход не выполнен.</span> "
                "Войди по email и паролю или вставь токен из браузера."
            )
            self._set_account_badge("НЕ В СЕТИ", "muted")
            self._login_row.setVisible(True)
            self._token_row.setVisible(True)
        self._render_orders(state)
        self._render_pending_sales(logged)

    # ---------------------------------------------------------- stage 6: pending WFM sales
    def _clear_pending_sales(self) -> None:
        for w in self._pending_rows:
            try:
                w.setParent(None)
                w.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        self._pending_rows = []
        if self._pending_title is not None:
            self._pending_title.setText("")

    def _render_pending_sales(self, visible: bool = True) -> None:
        """Compact «Требуют подтверждения (N)» block — only while pending exist."""
        self._clear_pending_sales()
        box = self._pending_box
        layout = self._pending_rows_layout
        if box is None or layout is None:
            return
        pending: list[dict[str, Any]] = []
        fn = getattr(self._controller, "market_pending_sales", None)
        if visible and callable(fn):
            try:
                pending = [dict(o) for o in (fn() or []) if isinstance(o, dict)]
            except Exception:  # noqa: BLE001 - never break the page
                pending = []
        if not pending:
            box.setVisible(False)
            return
        if self._pending_title is not None:
            self._pending_title.setText(f"Требуют подтверждения ({len(pending)})")
        for obs in pending:
            row = self._make_pending_row(obs)
            layout.addWidget(row)
            self._pending_rows.append(row)
        box.setVisible(True)

    def _make_pending_row(self, obs: dict[str, Any]) -> QWidget:
        row = QFrame()
        row.setObjectName("pendingSaleRow")
        try:
            obs_id = int(obs.get("id") or 0)
        except (TypeError, ValueError):
            obs_id = 0
        row.setProperty("obsId", obs_id)
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(2)
        name = QLabel(str(obs.get("name") or obs.get("item_id") or "предмет"))
        name.setObjectName("pendingSaleName")
        name.setStyleSheet(f"color: {theme.TEXT}; font-weight: 600; background: transparent;")
        left.addWidget(name)
        try:
            delta = max(0, int(obs.get("delta_qty") or 0))
        except (TypeError, ValueError):
            delta = 0
        try:
            total = int(obs.get("total") or 0)
        except (TypeError, ValueError):
            total = 0
        try:
            ts = float(obs.get("first_detected") or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        when = time.strftime("%d.%m %H:%M", time.localtime(ts)) if ts > 0 else ""
        reason = str(
            obs.get("reason_text")
            or obs.get("reason")
            or ("ордер исчез" if int(obs.get("observed_qty") or 0) == 0 else "количество уменьшилось")
        )
        meta = QLabel(f"×{delta} (Δ)  ·  ≈ {total} пл.  ·  {reason}" + (f"  ·  {when}" if when else ""))
        meta.setObjectName("pendingSaleMeta")
        meta.setStyleSheet(f"color: {theme.TEXT_DIM}; background: transparent;")
        meta.setWordWrap(True)
        left.addWidget(meta)
        lay.addLayout(left, 1)
        btn_sold = QPushButton("Продано")
        btn_sold.setObjectName("orderBtn")
        btn_sold.setProperty("pendingAction", "confirm")
        btn_sold.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_sold.setToolTip("Подтвердить продажу и записать её в LedgerX (без запросов к WFM)")
        _caps(btn_sold)
        btn_sold.clicked.connect(
            lambda _=False, oid=obs_id: self._pending_confirm_clicked(oid)
        )
        lay.addWidget(btn_sold, 0, Qt.AlignmentFlag.AlignVCenter)
        btn_reject = QPushButton("Не продажа")
        btn_reject.setObjectName("orderBtn")
        btn_reject.setProperty("pendingAction", "reject")
        btn_reject.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reject.setToolTip("Ордер исчез или уменьшился не из-за продажи — ничего не записывать")
        _caps(btn_reject)
        btn_reject.clicked.connect(
            lambda _=False, oid=obs_id: self._pending_reject_clicked(oid)
        )
        lay.addWidget(btn_reject, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _pending_confirm_clicked(self, obs_id: int) -> None:
        fn = getattr(self._controller, "market_pending_sales", None)
        obs: Optional[dict[str, Any]] = None
        if callable(fn):
            try:
                for o in fn() or []:
                    if isinstance(o, dict) and int(o.get("id") or 0) == int(obs_id):
                        obs = dict(o)
                        break
            except Exception:  # noqa: BLE001
                obs = None
        if obs is None:
            self.refresh_account_ui()
            return
        try:
            from .sold_dialog import PendingSaleDialog

            dlg = PendingSaleDialog(self._controller, obs, parent=self.window())
            self._pending_dialog = dlg
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
        except Exception:  # noqa: BLE001
            self._pending_dialog = None

    def _pending_reject_clicked(self, obs_id: int) -> None:
        fn = getattr(self._controller, "market_reject_wf_sale", None)
        if callable(fn):
            try:
                fn(int(obs_id))
            except Exception:  # noqa: BLE001
                pass
        self.refresh_account_ui()

    def _set_summary(self, text: str) -> None:
        self._orders_summary.setText(text)
        self._orders_summary.setVisible(bool(text))
        self._summary_bar.setVisible(bool(text))

    # ---- visibility filters (ВСЕ / ВИДИМЫЕ / СКРЫТЫЕ): hide rows only, counts stay total
    def _sync_filter_buttons(self) -> None:
        for key, chip in self._filter_buttons.items():
            chip.setProperty("active", key == self._order_filter)
            try:
                chip.style().unpolish(chip)
                chip.style().polish(chip)
                chip.update()
            except Exception:  # noqa: BLE001
                pass

    def _reset_order_filter(self) -> None:
        self._order_filter = "all"
        self._sync_filter_buttons()

    def _set_order_filter(self, key: str) -> None:
        if key not in ("all", "visible", "hidden"):
            return
        self._order_filter = key
        self._sync_filter_buttons()
        self._apply_order_filter()

    def _apply_order_filter(self) -> None:
        """Видимость строк: поиск (RU/EN) + чипы ВСЕ/ВИДИМЫЕ/СКРЫТЫЕ (0.8.2; MF2 раунда 4).

        Строки не пересоздаются: скрываем/показываем их и заголовки групп, чтобы
        найденный ордер сразу оставался с живыми кнопками «Скрыть/Продано/…».
        Считаем совпадения по ВСЕМ ордерам (``matched_all``, без учёта фильтра) и
        показанные (``shown``): если совпадения есть, но их нет в текущем фильтре —
        пустое состояние «В этом фильтре совпадений нет» + «Искать во всех» (MF2).
        Массовые кнопки и сводка пересчитываются по ПОКАЗАННЫМ строкам (MF1).
        """
        try:
            self._disarm_bulk()  # смена поиска/фильтра сбрасывает armed-подтверждение
        except Exception:  # noqa: BLE001
            pass
        key = self._order_filter
        query = _norm_search(self._search_query)
        shown = 0
        matched_all = 0
        group_counts: dict[str, int] = {}
        for row in self._order_rows:
            try:
                hidden = bool(row.property("orderHidden"))
                vis_ok = key == "all" or (hidden if key == "hidden" else not hidden)
                q_ok = (not query) or _search_matches(
                    str(row.property("searchText") or ""), query
                )
                if q_ok:
                    matched_all += 1  # совпадения по всем ордерам, без учёта фильтра
                show = vis_ok and q_ok
                row.setVisible(show)
                if show:
                    shown += 1
                    gkey = str(row.property("groupKey") or "")
                    group_counts[gkey] = group_counts.get(gkey, 0) + 1
            except Exception:  # noqa: BLE001 - row may be mid-rebuild
                pass
        for header in self._group_headers:
            try:
                gkey = str(header.property("groupKey") or "")
                n = group_counts.get(gkey, 0)
                lab = getattr(header, "_title_label", None)
                title = str(getattr(header, "_group_title", "") or "")
                if lab is not None and title:
                    lab.setText(f"{title} — {n}")  # счётчик = сколько строк показано
                header.setVisible(n > 0)
            except Exception:  # noqa: BLE001
                pass
        try:
            if self._table_head is not None:
                self._table_head.setVisible(shown > 0)
        except Exception:  # noqa: BLE001
            pass
        self._update_no_results(shown, query, key, matched_all)
        self._update_summary(shown, matched_all)
        self._update_bulk_buttons()

    def _update_no_results(self, shown: int, query: str, filter_key: str, matched_all: int) -> None:
        """Пустое состояние поиска/фильтра (MF2): различаем «нет совпадений» и «не в этом фильтре».

        * нет совпадений по всем ордерам → «Ничего не найдено по запросу «…»» + «Сбросить поиск»;
        * совпадения есть, но фильтр их скрыл → «В этом фильтре совпадений нет» +
          «Искать во всех» (снять фильтр, запрос сохранить) + «Сбросить поиск»;
        * фильтр без поиска пуст → «В ЭТОМ ФИЛЬТРЕ ОРДЕРОВ НЕТ» + «Показать все».
        """
        if self._no_results is None or self._no_results_label is None or self._no_results_btn is None:
            return
        all_btn = getattr(self, "_no_results_all_btn", None)
        try:
            for b in (self._no_results_btn, all_btn):
                if b is not None:
                    b.setVisible(False)
            if shown > 0:
                self._no_results.setVisible(False)
                self._no_results_mode = ""
                return
            if query:
                raw = self._search_query.strip()
                disp = raw if len(raw) <= 32 else raw[:31].rstrip() + "…"
                self._no_results_btn.setText("Сбросить поиск")
                self._no_results_btn.setVisible(True)
                if matched_all > 0 and filter_key != "all":
                    self._no_results_label.setText("В этом фильтре совпадений нет")
                    if all_btn is not None:
                        all_btn.setText("Искать во всех")
                        all_btn.setVisible(True)
                    self._no_results_mode = "search_filter"
                else:
                    self._no_results_label.setText(f"Ничего не найдено по запросу «{disp}»")
                    self._no_results_mode = "search"
            elif filter_key != "all":
                self._no_results_label.setText("В ЭТОМ ФИЛЬТРЕ ОРДЕРОВ НЕТ")
                self._no_results_btn.setText("Показать все")
                self._no_results_btn.setVisible(True)
                self._no_results_mode = "filter"
            else:
                self._no_results.setVisible(False)
                self._no_results_mode = ""
                return
            self._no_results.setVisible(True)
        except Exception:  # noqa: BLE001
            pass

    def _no_results_action(self) -> None:
        """Кнопка пустого состояния: «Сбросить поиск» / «Показать все»."""
        if self._no_results_mode in ("search", "search_filter"):
            self._reset_search(apply=True)
        elif self._no_results_mode == "filter":
            self._set_order_filter("all")

    def _no_results_all_action(self) -> None:
        """«Искать во всех» (MF2): снять фильтр ВСЕ/ВИДИМЫЕ/СКРЫТЫЕ, поисковый запрос сохранить."""
        if self._no_results_mode == "search_filter":
            self._set_order_filter("all")

    # ---- 0.8.2: поиск (RU/EN) + сортировка + массовые действия ---------------------
    def _on_search_changed(self, text: str) -> None:
        self._search_query = str(text or "").strip()
        self._apply_order_filter()

    def _reset_search(self, *, apply: bool = False) -> None:
        """Очистить строку поиска (без сигнала) и запрос; apply=True — сразу перефильтровать."""
        try:
            self._search.blockSignals(True)
            self._search.clear()
            self._search.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass
        self._search_query = ""
        if apply:
            self._apply_order_filter()

    def _on_sort_changed(self, index: int) -> None:
        try:
            key = str(self._sort_combo.itemData(index) or "wf")
        except Exception:  # noqa: BLE001
            key = "wf"
        if key == self._order_sort:
            return
        self._order_sort = key
        if self._last_state and self._order_rows:
            # перестроить строки в новом порядке; поиск/фильтр — из состояния
            self._render_orders(self._last_state)

    def _sorted_group(self, group: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Порядок строк внутри группы; сами группы остаются «ПРАЙМ ХЛАМ» → «ДРУГОЕ»."""
        key = self._order_sort
        if key == "price_asc":
            return sorted(group, key=_order_price)
        if key == "price_desc":
            return sorted(group, key=_order_price, reverse=True)
        if key in ("oldest", "newest"):
            stamps = [_order_created_ts(o) for o in group]
            if group and all(ts is not None for ts in stamps):
                order = sorted(
                    range(len(group)), key=lambda i: stamps[i] or 0.0, reverse=(key == "newest")
                )
                return [group[i] for i in order]
            # createdAt нет (фикстуры/старый ответ): WFM /v2/orders/my отдаёт новые первыми
            return list(group) if key == "newest" else list(reversed(group))
        return list(group)  # "wf": как пришло от WFM (новые сверху)

    def _order_search_haystack(self, order: dict[str, Any]) -> str:
        """Нормализованный текст строки для поиска: ru_name + en_name + slug/item_id."""
        item_id = str(order.get("itemId") or order.get("item_id") or "")
        info = _order_item_info(self._controller, item_id)
        parts = [
            str(info.get(k) or "") for k in ("ru_name", "en_name", "name", "slug", "url_name", "id")
        ]
        parts.append(item_id)
        return _norm_search(" ".join(p for p in parts if p))

    def _update_summary(self, shown: Optional[int] = None, matched_all: Optional[int] = None) -> None:
        """Сводка (0.8.2; MF2 + MF3 раунда 4b).

        MF3: при активном поиске/фильтре базовая часть («ордеров на продажу: N ·
        видимых: … · скрытых: …») НЕ показывается — только релевантное, чтобы строка
        не обрезалась на 1000/1130 px:
          * поиск + фильтр ≠ all → «найдено во всех: N · показано: M»;
          * поиск при фильтре all → «найдено: N»;
          * только фильтр → «показано: M»;
          * без поиска/фильтра → базовая часть, как раньше.
        Полный разбор (база + поиск/фильтр) всегда лежит в tooltip сводки.
        """
        if self._bulk_busy:
            return  # во время массового действия в строке — прогресс
        total, vis, hid = self._order_counts
        if total <= 0:
            self._orders_summary.setToolTip("")
            self._set_summary("")
            return
        if shown is None:
            shown = total
        base = f"ордеров на продажу: {total} · видимых: {vis} · скрытых: {hid}"
        query = _norm_search(self._search_query)
        filter_active = self._order_filter != "all"
        if query:
            matches = shown if matched_all is None else matched_all
            if filter_active:
                text = f"найдено во всех: {matches} · показано: {shown}"
            else:
                text = f"найдено: {matches}"
        elif filter_active:
            text = f"показано: {shown}"
        else:
            text = base
        # tooltip: полный разбор (база + что именно ищется/фильтруется)
        tip = base
        if query or filter_active:
            tip += f"\nПоказано: {shown} из {total}"
            if query:
                raw = self._search_query.strip()
                disp = raw if len(raw) <= 40 else raw[:39].rstrip() + "…"
                match_word = "найдено во всех" if filter_active else "найдено"
                tip += f" · {match_word}: {matches if query else shown} · поиск: «{disp}»"
            if filter_active:
                fname = {"visible": "ВИДИМЫЕ", "hidden": "СКРЫТЫЕ"}.get(self._order_filter, self._order_filter)
                tip += f" · фильтр: {fname}"
        self._orders_summary.setToolTip(tip)
        self._set_summary(text)

    def _bulk_scope_active(self) -> bool:
        """Активен ли поиск/фильтр: тогда массовые действуют на «показанные», а не на все."""
        return bool(_norm_search(self._search_query)) or self._order_filter != "all"

    def _bulk_targets(self, action: str) -> list[str]:
        """id ордеров для массового действия (MF1: только ПОКАЗАННЫЕ — поиск + фильтр).

        Показанные = строки с ``row.isHidden() == False`` (то, что видно в таблице).
        ``hide`` → только видимые среди показанных; ``cancel`` → все показанные.
        """
        rows = [r for r in self._order_rows if not r.isHidden()]
        if action == "hide":
            rows = [r for r in rows if not bool(r.property("orderHidden"))]
        ids = [str(r.property("orderId") or "") for r in rows]
        return [i for i in ids if i]

    def _bulk_armed_label(self, action: str, n: int) -> str:
        """Текст armed-подтверждения: «все N» без поиска/фильтра; «N показанных/видимых» с ними."""
        if action == "hide":
            if self._bulk_scope_active():
                return f"Точно скрыть {n} {_ru_plural(n, 'видимый', 'видимых', 'видимых')}?"
            return f"Точно скрыть все {n}?"
        if self._bulk_scope_active():
            return f"Точно отменить {n} {_ru_plural(n, 'показанный', 'показанных', 'показанных')}?"
        return f"Точно отменить все {n}?"

    def _update_bulk_buttons(self) -> None:
        """Enabled/disabled + tooltips массовых кнопок (MF1: область = показанные)."""
        try:
            hide_n = len(self._bulk_targets("hide"))
            cancel_n = len(self._bulk_targets("cancel"))
            shown_n = sum(1 for r in self._order_rows if not r.isHidden())
            busy = bool(self._bulk_busy)
            scoped = self._bulk_scope_active()
            self._btn_hide_all.setEnabled((not busy) and hide_n > 0)
            self._btn_cancel_all.setEnabled((not busy) and cancel_n > 0)
            if hide_n > 0:
                if scoped:
                    hide_tip = (
                        f"Скрыть {hide_n} {_ru_plural(hide_n, 'видимый', 'видимых', 'видимых')} "
                        "среди показанных (поиск/фильтр) — вернуть можно кнопкой «Показать»."
                    )
                else:
                    hide_tip = (
                        "Скрыть все видимые ордера с Warframe.Market — "
                        "вернуть можно кнопкой «Показать»."
                    )
            elif shown_n == 0:
                hide_tip = "Нет показанных ордеров — измени поиск или фильтр."
            else:
                hide_tip = "Все показанные ордера уже скрыты."
            if cancel_n > 0:
                if scoped:
                    cancel_tip = (
                        f"Отменить {cancel_n} "
                        f"{_ru_plural(cancel_n, 'показанный', 'показанных', 'показанных')} — "
                        "ордера будут сняты с Warframe.Market необратимо; "
                        "действует на показанные (поиск/фильтр)."
                    )
                else:
                    cancel_tip = (
                        "Отменить все ордера на продажу — ордера будут сняты с "
                        "Warframe.Market необратимо."
                    )
            elif shown_n == 0:
                cancel_tip = "Нет показанных ордеров — измени поиск или фильтр."
            else:
                cancel_tip = "Нет ордеров для отмены."
            self._btn_hide_all.setToolTip(hide_tip + (" (в два клика)" if hide_n > 0 else ""))
            self._btn_cancel_all.setToolTip(cancel_tip + (" (в два клика)" if cancel_n > 0 else ""))
        except Exception:  # noqa: BLE001
            pass

    def _disarm_bulk(self) -> None:
        """Снять inline-подтверждение «Точно скрыть/отменить все N?» (вернуть подписи)."""
        if self._bulk_busy:
            return
        self._bulk_armed = None
        try:
            self._bulk_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        for btn, label in ((self._btn_hide_all, "Скрыть всё"), (self._btn_cancel_all, "Отменить всё")):
            self._style_delete_button(btn, False)
            try:
                btn.setText(label)
            except Exception:  # noqa: BLE001
                pass

    def _reset_bulk_arm(self) -> None:
        """QTimer(4 s): авто-сброс подтверждения массового действия."""
        if self._bulk_armed is not None:
            self._disarm_bulk()

    def _finish_bulk(self) -> None:
        """Сбросить busy-состояние массового действия (итог/ошибка/сигнал)."""
        self._bulk_busy = ""
        self._bulk_armed = None
        try:
            self._bulk_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        for btn, label in ((self._btn_hide_all, "Скрыть всё"), (self._btn_cancel_all, "Отменить всё")):
            self._style_delete_button(btn, False)
            try:
                btn.setText(label)
            except Exception:  # noqa: BLE001
                pass
        self._update_bulk_buttons()

    def _bulk_clicked(self, action: str) -> None:
        """«Скрыть всё»/«Отменить всё»: 1-й клик — armed-подтверждение, 2-й — запуск.

        MF1: цели — только ПОКАЗАННЫЕ строки (поиск + фильтр), поэтому и число в
        подтверждении, и ids для контроллера считаются по ``_bulk_targets``.
        """
        if self._bulk_busy or action not in ("hide", "cancel"):
            return
        ids = self._bulk_targets(action)
        btn = self._btn_hide_all if action == "hide" else self._btn_cancel_all
        if not ids:
            self._set_summary("Нет показанных ордеров для этого действия.")
            self._update_bulk_buttons()
            return
        if self._bulk_armed != action:
            # подтверждение: число ПОКАЗАННЫХ целей; «все N» — только без поиска/фильтра
            self._disarm_bulk()
            self._bulk_armed = action
            self._style_delete_button(btn, True)
            btn.setText(self._bulk_armed_label(action, len(ids)))
            try:
                self._bulk_timer.start(_BULK_ARM_RESET_MS)
            except Exception:  # noqa: BLE001
                pass
            return
        self._disarm_bulk()
        self._start_bulk(action, ids)

    def _start_bulk(self, action: str, ids: list[str]) -> None:
        """Запуск массового действия: batch-метод контроллера, иначе fallback по одному."""
        self._bulk_busy = action
        btn = self._btn_hide_all if action == "hide" else self._btn_cancel_all
        btn.setText("Скрываю…" if action == "hide" else "Отменяю…")
        self._update_bulk_buttons()
        self._set_summary("Скрываю ордера…" if action == "hide" else "Отменяю ордера…")
        method = "market_hide_all_orders" if action == "hide" else "market_cancel_all_orders"
        fn = getattr(self._controller, method, None)
        has_done_signal = getattr(self._controller, "orders_bulk_done", None) is not None
        if callable(fn):
            try:
                fn(ids)
            except Exception as exc:  # noqa: BLE001
                self._finish_bulk()
                self.refresh_account_ui()
                self._set_summary(f"Не удалось запустить: {exc}")
                return
            if not has_done_signal:
                # синхронный fake-контроллер без сигнала: вызов уже завершён
                self._finish_bulk()
                self.refresh_account_ui()
            return
        # fallback: контроллер без batch-методов — последовательно через одиночные API
        single = getattr(
            self._controller,
            "market_update_order" if action == "hide" else "market_delete_order",
            None,
        )
        if not callable(single):
            self._finish_bulk()
            self.refresh_account_ui()
            self._set_summary("Массовые действия недоступны в этой сборке.")
            return
        for oid in ids:
            try:
                if action == "hide":
                    single(oid, visible=False)
                else:
                    single(oid)
            except Exception:  # noqa: BLE001
                pass
        self._finish_bulk()
        self.refresh_account_ui()

    def _on_bulk_progress(self, i: int, total: int, name: str = "") -> None:
        """batch_progress контроллера → «Скрываю ордера… 2 из 5» в строке сводки."""
        if not self._bulk_busy:
            return
        try:
            verb = "Скрываю" if self._bulk_busy == "hide" else "Отменяю"
            self._set_summary(f"{verb} ордера… {min(int(i) + 1, int(total))} из {int(total)}")
        except Exception:  # noqa: BLE001
            pass

    def _on_bulk_done(self, payload: Any = None) -> None:
        """orders_bulk_done контроллера: снять busy и перерисовать список/сводку."""
        try:
            self._finish_bulk()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.refresh_account_ui()
        except Exception:  # noqa: BLE001
            pass

    def _render_orders(self, state: dict[str, Any]) -> None:
        """Rebuild the «Мои ордера» table — grouped, sorted rows with per-order actions."""
        self._last_state = dict(state)
        self._clear_orders_list()
        self._order_counts = (0, 0, 0)
        if not state.get("available", True):
            self._set_summary("")
            self._reset_order_filter()
            self._reset_search()
            self._orders_empty_state(
                "МОДУЛЬ АККАУНТА НЕДОСТУПЕН",
                "Модуль аккаунта не загрузился — см. лог приложения.",
            )
            self._update_bulk_buttons()
            return
        if not state.get("logged_in"):
            self._set_summary("")
            self._reset_order_filter()
            self._reset_search()
            # W5/W7/S9: без огромной пустой рамки и 233 px пустоты — одна спокойная
            # строка сразу под формой входа (тест ищет «Зайди в аккаунт»).
            self._orders_login_hint(
                "Зайди в аккаунт Warframe.Market — здесь появятся твои ордера на продажу."
            )
            self._update_bulk_buttons()
            return
        orders: list[dict[str, Any]] = []
        fn = getattr(self._controller, "my_sell_orders", None)
        if callable(fn):
            try:
                orders = list(fn() or [])
            except Exception:  # noqa: BLE001
                orders = []
        hidden_n = sum(1 for o in orders if isinstance(o, dict) and o.get("visible") is False)
        self._order_counts = (len(orders), len(orders) - hidden_n, hidden_n)
        # S9: без повторного «Вошёл как …» — счётчики и фильтры в одной строке.
        # B5: «ордеров на продажу» вместо «sell-ордеров». При нуле ордеров строку
        # счётчика не дублируем (её уже говорит статус аккаунта и панель «ОРДЕРОВ НЕТ»).
        if not orders:
            self._reset_order_filter()
            self._reset_search()
            self._set_summary("")
            self._orders_empty_state(
                "ОРДЕРОВ НЕТ",
                "Своих ордеров на продажу пока нет. Выставь предмет из «Прайм хлама» "
                "кнопкой «Продать» — ордер появится здесь.",
                action=("Открыть «Прайм хлам»", self._open_prime_tab),
            )
            self._update_bulk_buttons()
            return

        # 0.8.2: тулбар (поиск RU/EN + сортировка + чипы) виден только при ордерах;
        # поиск/фильтр сохраняются при обновлении списка (запрос — в self._search_query).
        self._toolbar.setVisible(True)
        for w in (
            self._search,
            self._sort_combo,
            self._chips_bar,
            self._btn_hide_all,
            self._btn_cancel_all,
        ):
            w.setVisible(True)
        if self._compact:
            # S8: на 1000 px шапка не исчезает совсем — «ПРЕДМЕТ … ДЕЙСТВИЯ» над
            # двухстрочными строками (цена/кол-во/статус живут в meta-строке под именем).
            head: QWidget = self._make_compact_head()
        else:
            head = self._make_table_head()
        self._table_head = head
        self._orders_layout.addWidget(head)
        prime = [o for o in orders if self._order_is_prime(o)]
        other = [o for o in orders if o not in prime]
        first = True
        for group_key, title, group in (("prime", "ПРАЙМ ХЛАМ", prime), ("other", "ДРУГОЕ", other)):
            if not group:
                continue
            group = self._sorted_group(group)  # 0.8.2: сортировка внутри группы
            top = 10 if first else 16
            header = self._make_group_header(title, len(group), top)
            header.setProperty("groupKey", group_key)
            self._group_headers.append(header)
            self._orders_layout.addWidget(header)
            first = False
            for o in group:
                row = self._make_order_row(o)
                row.setProperty("groupKey", group_key)
                row.setProperty("orderId", str(o.get("id") or ""))
                row.setProperty("orderHidden", o.get("visible") is False)
                row.setProperty("orderPrice", _order_price(o))
                row.setProperty("searchText", self._order_search_haystack(o))
                self._orders_layout.addWidget(row)
        # пустое состояние поиска/фильтра (0.8.2): «Ничего не найдено по запросу «…»»
        # + кнопка «Сбросить поиск» / «Показать все»; показывается из _apply_order_filter.
        no_results = QWidget()
        nl = QVBoxLayout(no_results)
        nl.setContentsMargins(0, 6, 0, 0)
        nl.setSpacing(8)
        self._no_results_label = QLabel("")
        self._no_results_label.setObjectName("marketEmptyHint")
        self._no_results_label.setTextFormat(Qt.TextFormat.PlainText)  # запрос с «<» не станет HTML
        self._no_results_label.setWordWrap(True)
        self._no_results_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        nl.addWidget(self._no_results_label)
        # MF2: две кнопки в row: «Искать во всех» (только когда совпадения есть, но
        # скрыты фильтром) + «Сбросить поиск»/«Показать все».
        nr_btns = QWidget()
        nrb = QHBoxLayout(nr_btns)
        nrb.setContentsMargins(0, 0, 0, 0)
        nrb.setSpacing(8)
        self._no_results_all_btn = QPushButton("Искать во всех")
        self._no_results_all_btn.setObjectName("secondary")
        self._no_results_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._no_results_all_btn.setToolTip(
            "Снять фильтр ВСЕ/ВИДИМЫЕ/СКРЫТЫЕ и оставить поисковый запрос"
        )
        _caps(self._no_results_all_btn)
        self._no_results_all_btn.clicked.connect(lambda _=False: self._no_results_all_action())
        self._no_results_all_btn.setVisible(False)
        nrb.addWidget(self._no_results_all_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self._no_results_btn = QPushButton("Сбросить поиск")
        self._no_results_btn.setObjectName("secondary")
        self._no_results_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        _caps(self._no_results_btn)
        self._no_results_btn.clicked.connect(lambda _=False: self._no_results_action())
        nrb.addWidget(self._no_results_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        nl.addWidget(nr_btns, 0, Qt.AlignmentFlag.AlignHCenter)
        no_results.setVisible(False)
        self._no_results = no_results
        self._no_results_mode = ""
        self._orders_layout.addWidget(no_results)
        self._orders_layout.addStretch(1)
        self._update_bulk_buttons()
        self._apply_order_filter()

    # ------------------------------------------------------------------ table chrome
    def _make_compact_head(self) -> QFrame:
        """#tableHead для 1000 px (S8): «ПРЕДМЕТ … ДЕЙСТВИЯ» над двухстрочными строками."""
        head = QFrame()
        head.setObjectName("tableHead")
        head.setFixedHeight(28)
        lay = QHBoxLayout(head)
        lay.setContentsMargins(_ROW_PAD_X, 0, _ROW_PAD_X, 0)
        lay.setSpacing(0)
        left = QLabel("ПРЕДМЕТ")
        left.setObjectName("tableHeadCell")
        left.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        lay.addSpacing(_ICON_COL + 10)  # icon + compact gap, as in _make_order_row
        lay.addWidget(left, 1)
        right = QLabel("ДЕЙСТВИЯ")
        right.setObjectName("tableHeadCell")
        right.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(right, 0)
        return head

    def _make_table_head(self) -> QFrame:
        """#tableHead: тонкая шапка таблицы, колонки выровнены со строками."""
        head = QFrame()
        head.setObjectName("tableHead")
        head.setFixedHeight(28)
        lay = QHBoxLayout(head)
        lay.setContentsMargins(_ROW_PAD_X, 0, _ROW_PAD_X, 0)
        lay.setSpacing(0)

        def cell(text: str, width: Optional[int] = None, align: Any = Qt.AlignmentFlag.AlignLeft) -> QLabel:
            lab = QLabel(text)
            lab.setObjectName("tableHeadCell")
            lab.setAlignment(align | Qt.AlignmentFlag.AlignVCenter)
            if width is not None:
                lab.setFixedWidth(width)
            return lab

        lay.addSpacing(_ICON_COL + _COL_GAP)
        lay.addWidget(cell("ПРЕДМЕТ"), 1)
        lay.addSpacing(_COL_GAP)
        lay.addWidget(cell("ЦЕНА", _PRICE_COL, Qt.AlignmentFlag.AlignRight))
        lay.addSpacing(_COL_GAP)
        lay.addWidget(cell("КОЛ-ВО", _QTY_COL, Qt.AlignmentFlag.AlignRight))
        lay.addSpacing(_COL_GAP)
        lay.addWidget(cell("СТАТУС", _STATUS_COL, Qt.AlignmentFlag.AlignLeft))
        lay.addSpacing(_COL_GAP)
        lay.addWidget(cell("ДЕЙСТВИЯ", _ACTIONS_MIN, Qt.AlignmentFlag.AlignRight))
        return head

    def _make_group_header(self, title: str, count: int, top: int) -> QWidget:
        """«ПРАЙМ ХЛАМ — 2» #sectionCap + 1 px hairline до правого края."""
        wrap = QWidget()
        lay = QHBoxLayout(wrap)
        lay.setContentsMargins(_ROW_PAD_X, top, _ROW_PAD_X, 4)
        lay.setSpacing(10)
        lab = QLabel(f"{title} — {count}")
        lab.setObjectName("sectionCap")
        lay.addWidget(lab, 0, Qt.AlignmentFlag.AlignVCenter)
        # 0.8.2: счётчик группы пересчитывается по видимым строкам (поиск/фильтр);
        # без поиска/фильтра он равен общему числу, как раньше.
        wrap._title_label = lab  # type: ignore[attr-defined]
        wrap._group_title = title  # type: ignore[attr-defined]
        rule = QFrame()
        rule.setObjectName("orderRule")
        rule.setFixedHeight(1)
        lay.addWidget(rule, 1, Qt.AlignmentFlag.AlignVCenter)
        return wrap

    def _orders_empty_state(
        self,
        title: str,
        hint: str,
        action: Optional[tuple[str, Callable[[], None]]] = None,
    ) -> None:
        """Компактное пустое состояние сразу под сводкой (W5/S9).

        Без вертикального центрирования в остатке скролла: панель высотой по контенту
        (~100 px) стоит вплотную к строке счётчиков, ниже — свободный фон, не «огромная
        пустая рамка» и не 233 px пустоты.
        """
        panel = QFrame()
        panel.setObjectName("statTile")
        v = QVBoxLayout(panel)
        v.setContentsMargins(24, 18, 24, 18)
        v.setSpacing(6)
        head = QLabel(theme.caps(title))
        head.setObjectName("sectionCap")
        head.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        v.addWidget(head)
        lab = QLabel(hint)
        lab.setObjectName("marketEmptyHint")
        lab.setWordWrap(True)
        lab.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        v.addWidget(lab)
        if action is not None:
            text, slot = action
            btn = QPushButton(text)
            btn.setObjectName("secondary")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            _caps(btn)
            btn.clicked.connect(lambda _=False, fn=slot: fn())
            v.addSpacing(4)
            v.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
        self._orders_layout.addSpacing(2)
        self._orders_layout.addWidget(panel)
        self._orders_layout.addStretch(1)

    def _orders_login_hint(self, text: str) -> None:
        """Logged-out empty state (W5/W7/S9): одна строка TEXT_MUTED сразу под формой входа.

        Никакой панели-«пустышки» и растяжки: форма входа — это и есть содержимое экрана,
        а подсказка лишь говорит, что появится здесь после входа.
        """
        wrap = QWidget()
        wl = QHBoxLayout(wrap)
        wl.setContentsMargins(12, 4, 12, 0)
        wl.setSpacing(0)
        lab = QLabel(text)
        lab.setObjectName("marketEmptyHint")
        lab.setWordWrap(True)
        wl.addWidget(lab, 1)
        self._orders_layout.addWidget(wrap)
        self._orders_layout.addStretch(1)

    # ------------------------------------------------------------------ order rows
    def _order_is_prime(self, order: Any) -> bool:
        if not isinstance(order, dict):
            return False
        item_id = str(order.get("itemId") or order.get("item_id") or "")
        info = _order_item_info(self._controller, item_id)
        return str(info.get("category") or "") in _PRIME_CATEGORIES

    def _clear_orders_list(self) -> None:
        self._order_rows = []
        self._icon_labels = {}
        self._group_headers = []
        self._table_head = None
        self._no_results = None
        self._no_results_label = None
        self._no_results_btn = None
        self._no_results_all_btn = None
        self._no_results_mode = ""
        self._delete_armed = None
        self._sold_armed = None
        self._delete_btn = None
        try:
            self._toolbar.setVisible(False)
        except Exception:  # noqa: BLE001
            pass
        # 0.8.2: поиск/сортировка/чипы/массовые кнопки явно скрыты, пока нет ордеров
        # (isHidden() == True; при ордерах _render_orders снова их показывает).
        for w in (
            self._search,
            self._sort_combo,
            self._chips_bar,
            self._btn_hide_all,
            self._btn_cancel_all,
        ):
            try:
                w.setVisible(False)
            except Exception:  # noqa: BLE001
                pass
        try:
            self._disarm_bulk()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._delete_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        while self._orders_layout.count():
            item = self._orders_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                try:
                    w.deleteLater()
                except Exception:  # noqa: BLE001
                    pass

    def _item_thumb(self, item_id: str) -> str:
        """0.4.5: icon path for an order row — component sub-icon first, then thumb."""
        db = getattr(self._controller, "db", None)
        if db is None or not item_id:
            return ""
        try:
            rows = db.query("SELECT thumb, sub_icon FROM items WHERE id = ?", (str(item_id),))
        except Exception:  # noqa: BLE001
            return ""
        if not rows:
            return ""
        try:
            return preferred_icon_path(rows[0])
        except Exception:  # noqa: BLE001
            return ""

    def _paint_order_icon(self, lab: QLabel, pm: Any) -> None:
        try:
            lab.setText("")
            lab.setPixmap(
                pm.scaled(
                    28,
                    28,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        except Exception:  # noqa: BLE001
            pass

    def _make_order_icon(self, item_id: str) -> QLabel:
        from .item_icons import key_for as icon_key_for

        lab = QLabel("◇")
        lab.setObjectName("orderIcon")
        lab.setFixedSize(_ICON_COL, _ICON_COL)
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icons = getattr(self._controller, "icons", None)
        thumb = self._item_thumb(item_id)
        key = icon_key_for(thumb) if thumb else None
        if icons is not None and key:
            try:
                pm = icons.request(thumb)
            except Exception:  # noqa: BLE001
                pm = None
            if pm is not None and not pm.isNull():
                self._paint_order_icon(lab, pm)
            self._icon_labels.setdefault(key, []).append(lab)
        return lab

    def _on_icon_ready(self, key: str) -> None:
        icons = getattr(self._controller, "icons", None)
        if icons is None:
            return
        try:
            pm = icons.pixmap(key)
        except Exception:  # noqa: BLE001
            pm = None
        if pm is None or pm.isNull():
            return
        for lab in self._icon_labels.get(key, []):
            try:
                self._paint_order_icon(lab, pm)
            except Exception:  # noqa: BLE001
                pass

    def _inline_button(self, text: str, object_name: str, tooltip: str) -> QPushButton:
        """Inline-кнопка строки: text() остаётся Title-case (тесты), пиксели — CAPS."""
        btn = QPushButton(text)
        btn.setObjectName(object_name)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tooltip)
        _caps(btn)
        return btn

    def _make_price_label(self, price: int, hidden_prop: str) -> QLabel:
        """Цена: Fira 15/600 GOLD_BRIGHT (tabular), у скрытой строки — GOLD."""
        lab = QLabel(f"{price} пл.")
        lab.setObjectName("orderPrice")
        lab.setProperty("hidden", hidden_prop)
        lab.setFont(theme.tabular_font(15, 600))
        lab.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return lab

    def _make_qty_label(self, qty: int, hidden_prop: str) -> QLabel:
        lab = QLabel(f"×{qty} шт.")
        lab.setObjectName("orderQty")
        lab.setProperty("hidden", hidden_prop)
        lab.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return lab

    def _make_status_badge(self, hidden: bool) -> QLabel:
        """#badge[tone=success|muted]; .text() остаётся «видимый»/«скрыт» (тесты), пиксели — CAPS."""
        lab = QLabel("скрыт" if hidden else "видимый")
        lab.setObjectName("badge")
        lab.setProperty("tone", "muted" if hidden else "success")
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        _caps(lab)
        return lab

    def _make_rank_label(self, rank: Any) -> QLabel:
        lab = QLabel(f"РАНГ {html.escape(str(rank))}")
        lab.setObjectName("orderRank")
        return lab

    def _make_order_actions(
        self, order: dict[str, Any], item_id: str, name: str, min_width: int
    ) -> QWidget:
        """Действия строки: ПРОДАНО (gold outline) · ИЗМЕНИТЬ · СКРЫТЬ/ПОКАЗАТЬ · ОТМЕНИТЬ."""
        hidden = order.get("visible") is False
        actions = QWidget()
        al = QHBoxLayout(actions)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(_ACTIONS_GAP)
        al.addStretch(1)
        # главное действие — «Продано» (#orderSold), «Отменить» — опасное (#orderDanger).
        btn_sold = self._inline_button(
            "Продано",
            "orderSold",
            "Продано: спросит, сколько штук продано; спишет их из журнала, запишет платину "
            "и уменьшит ордер на Warframe.Market (или снимет, если продано всё)",
        )
        btn_sold.clicked.connect(lambda _=False, o=order, b=btn_sold: self._mark_order_sold(o, b))
        al.addWidget(btn_sold)
        btn_edit = self._inline_button(
            "Изменить", "orderBtn", "Изменить цену / количество / видимость ордера"
        )
        # 0.8.3: передаём конкретный ордер строки — у одного предмета бывают r0/r5
        btn_edit.clicked.connect(
            lambda _=False, o=order, iid=item_id, nm=name: self._edit_order(iid, nm, o)
        )
        al.addWidget(btn_edit)
        btn_vis = self._inline_button(
            "Показать" if hidden else "Скрыть",
            "orderBtn",
            "Показать ордер в списке Warframe.Market"
            if hidden
            else "Скрыть ордер с Warframe.Market (останется в «Моих ордерах»)",
        )
        btn_vis.clicked.connect(lambda _=False, o=order: self._toggle_order_visible(o))
        al.addWidget(btn_vis)
        # «Отменить» — снять ордер без продажи; danger-стиль, подтверждение inline.
        btn_del = self._inline_button(
            "Отменить",
            "orderDanger",
            "Отменить ордер без продажи — удалить с Warframe.Market (в два клика)",
        )
        btn_del.clicked.connect(lambda _=False, o=order, b=btn_del: self._delete_order(o, b))
        al.addWidget(btn_del)
        # В таблице min-width выравнивает колонку ДЕЙСТВИЯ; armed-текст «Точно отменить?»
        # шире и временно забирает место у имени (name-cell сжимается), ничего не обрезая.
        if min_width > 0:
            actions.setMinimumWidth(min_width)
        return actions

    def _make_order_row(self, order: dict[str, Any]) -> QFrame:
        item_id = str(order.get("itemId") or order.get("item_id") or "")
        info = _order_item_info(self._controller, item_id)
        name = str(info.get("ru_name") or item_id or "—")
        hidden = order.get("visible") is False
        hidden_prop = "true" if hidden else "false"
        try:
            price = int(order.get("platinum") or 0)
        except (TypeError, ValueError):
            price = 0
        try:
            qty = int(order.get("quantity") or 0)
        except (TypeError, ValueError):
            qty = 0
        rank = order.get("rank")

        row = QFrame()
        row.setObjectName("orderRow")
        row.setProperty("state", "hidden" if hidden else "visible")
        row.setFixedHeight(_ROW_H)
        lay = QHBoxLayout(row)
        lay.setContentsMargins(_ROW_PAD_X, 0, _ROW_PAD_X, 0)
        lay.setSpacing(0)
        lay.addWidget(self._make_order_icon(item_id), 0, Qt.AlignmentFlag.AlignVCenter)

        name_lbl = _ElidedLabel(name)
        name_lbl.setObjectName("orderName")
        name_lbl.setProperty("hidden", hidden_prop)
        name_lbl.setToolTip(name)
        price_lbl = self._make_price_label(price, hidden_prop)
        qty_lbl = self._make_qty_label(qty, hidden_prop)
        state_lbl = self._make_status_badge(hidden)

        if self._compact:
            # --- narrow window (1000–1110 px): ANALYSIS §5.2 two-line row --------------
            # [icon] Имя предмета                                         [ПРОДАНО][…]
            #        цена 15/600 · ×N шт. · [ВИДИМЫЙ]
            actions = self._make_order_actions(order, item_id, name, 0)
            lay.addSpacing(10)
            texts = QWidget()
            tv = QVBoxLayout(texts)
            tv.setContentsMargins(0, 0, 0, 0)
            tv.setSpacing(2)
            tv.addWidget(name_lbl)
            meta = QHBoxLayout()
            meta.setSpacing(10)
            meta.addWidget(price_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            meta.addWidget(qty_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            if rank is not None:
                meta.addWidget(self._make_rank_label(rank), 0, Qt.AlignmentFlag.AlignVCenter)
            meta.addWidget(state_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            meta.addStretch(1)
            tv.addLayout(meta)
            lay.addWidget(texts, 1, Qt.AlignmentFlag.AlignVCenter)
            lay.addSpacing(10)
            lay.addWidget(actions, 0, Qt.AlignmentFlag.AlignVCenter)
            self._order_rows.append(row)
            return row

        # --- wide window: strict single-line table row aligned with #tableHead ----------
        actions = self._make_order_actions(order, item_id, name, _ACTIONS_MIN)
        lay.addSpacing(_COL_GAP)
        # name (+ optional rank caption under it)
        name_cell = QWidget()
        nv = QVBoxLayout(name_cell)
        nv.setContentsMargins(0, 0, 0, 0)
        nv.setSpacing(0)
        nv.addWidget(name_lbl)
        if rank is not None:
            nv.addWidget(self._make_rank_label(rank))
        lay.addWidget(name_cell, 1, Qt.AlignmentFlag.AlignVCenter)
        lay.addSpacing(_COL_GAP)
        # price: right-aligned column
        price_lbl.setFixedWidth(_PRICE_COL)
        price_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(price_lbl)
        lay.addSpacing(_COL_GAP)
        # qty: right-aligned column
        qty_lbl.setFixedWidth(_QTY_COL)
        qty_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(qty_lbl)
        lay.addSpacing(_COL_GAP)
        # status: fixed column, badge left-aligned
        status_cell = QWidget()
        status_cell.setFixedWidth(_STATUS_COL)
        sh = QHBoxLayout(status_cell)
        sh.setContentsMargins(0, 0, 0, 0)
        sh.setSpacing(0)
        sh.addWidget(state_lbl, 0, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        sh.addStretch(1)
        lay.addWidget(status_cell)
        lay.addSpacing(_COL_GAP)
        lay.addWidget(actions, 0, Qt.AlignmentFlag.AlignVCenter)
        self._order_rows.append(row)
        return row

    # ------------------------------------------------------------------ order actions (0.4.4)
    def _open_prime_tab(self) -> None:
        win = self._window
        try:
            if win is not None and hasattr(win, "show_page"):
                win.show_page("inventory")
                inv = getattr(win, "_inventory_page", None)
                if inv is not None and hasattr(inv, "set_tab"):
                    inv.set_tab("prime")
        except Exception:  # noqa: BLE001
            pass

    def _edit_order(
        self, item_id: str, name: str, order: Optional[dict[str, Any]] = None
    ) -> None:
        """0.8.3: «Изменить» открывает SellDialog для КОНКРЕТНОГО ордера (id/rank)."""
        try:
            from .sell_dialog import SellDialog

            row: dict[str, Any] = {"id": item_id, "ru_name": name}
            if isinstance(order, dict) and order.get("rank") is not None:
                try:
                    row["rank"] = int(order.get("rank"))
                except (TypeError, ValueError):
                    pass
            dlg = SellDialog(
                self._controller,
                row,
                price=None,
                order=dict(order) if isinstance(order, dict) else None,
                parent=self.window(),
            )
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
            self._sell_dialog = dlg
        except Exception:  # noqa: BLE001
            self._sell_dialog = None

    def _toggle_order_visible(self, order: dict[str, Any]) -> None:
        oid = str(order.get("id") or "")
        if not oid:
            return
        fn = getattr(self._controller, "market_update_order", None)
        if not callable(fn):
            return
        target = order.get("visible") is False  # hidden -> show
        self._set_summary("Показываю ордер…" if target else "Скрываю ордер…")
        try:
            fn(oid, visible=bool(target))
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ cancel: inline confirm
    def _style_delete_button(self, btn: Optional[Any], armed: bool) -> None:
        """Переключить inline-состояние «Отменить» → «Точно отменить?» (bg DANGER_BG, border RED)."""
        if btn is None:
            return
        try:
            btn.setProperty("armed", "true" if armed else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            _caps(btn)  # QSS re-polish drops QFont capitalization — put it back
            btn.update()
        except Exception:  # noqa: BLE001
            pass

    def _disarm_delete(self) -> None:
        """Снять inline-подтверждение отмены и вернуть кнопке «Отменить»."""
        self._delete_armed = None
        try:
            self._delete_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        btn, self._delete_btn = self._delete_btn, None
        if btn is not None:
            self._style_delete_button(btn, False)
            try:
                btn.setText("Отменить")
            except Exception:  # noqa: BLE001 - row may already be rebuilt/deleted
                pass

    def _reset_delete_arm(self) -> None:
        """QTimer(4 s): авто-сброс «Точно отменить?» без модалки."""
        if self._delete_armed is not None:
            self._disarm_delete()

    def _delete_order(self, order: dict[str, Any], btn: Optional[Any] = None) -> None:
        oid = str(order.get("id") or "")
        if not oid:
            return
        if self._delete_armed != oid:
            # first click only arms the confirmation (4 c auto-reset)
            self._disarm_delete()
            self._delete_armed = oid
            self._delete_btn = btn
            self._style_delete_button(btn, True)
            if btn is not None:
                try:
                    btn.setText("Точно отменить?")
                except Exception:  # noqa: BLE001
                    pass
            try:
                self._delete_timer.start(_ARM_RESET_MS)
            except Exception:  # noqa: BLE001
                pass
            return
        self._disarm_delete()
        fn = getattr(self._controller, "market_delete_order", None)
        if callable(fn):
            self._set_summary("Отменяю ордер…")
            try:
                fn(oid)
            except Exception:  # noqa: BLE001
                pass

    def _mark_order_sold(self, order: dict[str, Any], btn: Optional[Any] = None) -> None:
        """0.6.5/0.6.10: «Продано» → диалог «сколько штук продано» → market_mark_sold(id, qty)."""
        oid = str(order.get("id") or "")
        if not oid:
            return
        try:
            from .sold_dialog import SoldDialog

            dlg = SoldDialog(self._controller, order, parent=self.window())
            self._sold_dialog = dlg
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
        except Exception:  # noqa: BLE001
            self._sold_dialog = None
