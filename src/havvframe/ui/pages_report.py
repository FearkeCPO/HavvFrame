"""0.8.0: «Платина» — доходы, цели и баланс в стиле Warframe UI (раунд 2).

Холодный графит + сдержанное золото: ``chrome.kicker`` + H1 Forum CAPS + ``chrome.GoldRule``,
один framed-блок ``chrome.ChamferPanel`` (статус баланса + сегодня/неделя/месяц), дальше секции без
рамок — ``#sectionCap`` + 1-px hairline на фоне страницы: «приборный» 14-дневный график
из тонких 2-px рисок (сталь ``CHART_BAR``, сегодня — ``GOLD_BRIGHT``), цели с 4-px
``QProgressBar``, баланс и рекорды, warning-баннер расхождений (2-px AMBER слева),
топ предметов и последние операции. Ручная операция — в диалоге на ``DIALOG_QSS``.
"""
from __future__ import annotations

import html
import time
from typing import Any, Optional

from PySide6.QtCore import QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .chrome import ChamferPanel, GoldRule, kicker
from .icons import currency_pixmap
from .pages_misc import controller_cfg, wallet_conflict_text

__all__ = ["ReportPage", "ManualOpDialog", "DayBarChart"]

_CATEGORY_RU = {
    "prime_junk": "прайм-хлам",
    "trade": "торговля",
    "purchase": "покупки",
    "other": "прочее",
}
_PERIODS = (("today", "СЕГОДНЯ", 1), ("week", "ЗА НЕДЕЛЮ", 7), ("month", "ЗА МЕСЯЦ", 30))

# Локальные правила — только то, чего нет в ролях theme.py (0.8.0, раунд 2):
#   * #heroSep / #heroMark / #sectionRule / #chartTick — тонкие линии и маркеры;
#   * #goalRow / #goalText / #goalProg — строки целей (hairline, «выполнено», chunk);
#   * QFrame#card[tone="warning"] — warning-баннер: холодная панель + 2-px AMBER слева,
#     без общей рамки и без тёплой заливки (тема знает tone только у #badge).
_LOCAL_QSS = f"""
QFrame#heroSep {{ background: {theme.BORDER}; border: none; }}
QFrame#heroMark {{ background: {theme.GOLD}; border: none; }}
QFrame#sectionRule {{ background: {theme.BORDER}; border: none; }}
QFrame#chartTick {{ background: {theme.GOLD_BRIGHT}; border: none; }}
QFrame#goalRow {{ background: transparent; border: none; border-bottom: 1px solid {theme.BORDER_SOFT}; }}
QLabel#goalText {{ color: {theme.TEXT_DIM}; font-family: '{theme.FONT_BODY}'; font-size: 12px; font-weight: 400; background: transparent; }}
QLabel#goalText[done="true"] {{ color: {theme.GREEN}; font-weight: 600; }}
QLabel#goalText[off="true"] {{ color: {theme.TEXT_MUTED}; }}
QProgressBar#goalProg[done="true"]::chunk {{ background: {theme.GOLD_BRIGHT}; border-radius: 0px; }}
QFrame#card[tone="warning"] {{
    background: {theme.WARNING_BG}; border: none; border-left: 2px solid {theme.AMBER};
    border-radius: 0px;
}}
QFrame#card[tone="warning"] QLabel#sectionCap {{ color: {theme.AMBER}; }}
QFrame#card[tone="warning"] QLabel#hint {{ color: {theme.TEXT_DIM}; }}
QLabel#metricValue[empty="true"] {{ color: {theme.TEXT_MUTED}; }}
QLabel#heroBalance {{ color: {theme.TEXT_DIM}; font-family: '{theme.FONT_BODY}'; font-size: 12px; background: transparent; }}
"""

_DIALOG_LOCAL_QSS = f"""
QLabel#dialogKicker {{
    font-family: {theme.STACK_CAPS}; color: {theme.GOLD}; font-size: 11px; font-weight: 600;
    letter-spacing: 1.9px;
}}
QFrame#dialogGoldRule {{ background: {theme.BORDER_GOLD}; border: none; }}
"""


def _fmt_plat(value: Any) -> str:
    try:
        v = int(value or 0)
    except (TypeError, ValueError):
        v = 0
    return f"{v:,}".replace(",", " ")


def _fmt_dec(value: Any) -> str:
    """Десятичное с русской запятой: 59.5 → «59,5» (единый стиль с инвентарём/реликвиями)."""
    try:
        return f"{float(value):.1f}".replace(".", ",")
    except (TypeError, ValueError):
        return "0,0"


def _plat_tag(size: int = 13) -> str:
    """HTML-тег значка платины (assets/ui/currency/platinum.png) для rich-text QLabel."""
    try:
        from ..core.paths import assets_dir

        path = assets_dir() / "ui" / "currency" / "platinum.png"
        if path.is_file():
            url = QUrl.fromLocalFile(str(path)).toString()
            return f'<img src="{url}" width="{int(size)}" height="{int(size)}" align="middle">'
    except Exception:  # noqa: BLE001
        pass
    return "пл."


def _rich(text: Any, size: int = 13, *, glue: bool = False) -> str:
    """rich-text для QLabel: экранировать, «пл.» → значок платины, переводы строк → <br>.

    ``glue=True`` делает пробел перед «пл.» неразрывным: в узких колонках (1130 px) число
    и значок платины не разрываются переносом. Для hero-чисел (``_period_cards[*][0]``)
    пробел остаётся обычным — на нём держатся тесты ``startswith("+14 ")``.
    """
    out = html.escape(str(text), quote=False).replace("\n", "<br>")
    if glue:
        out = out.replace(" пл.", "\u00a0пл.")
    return out.replace("пл.", _plat_tag(size))


def _plat_icon(size: int = 14) -> QLabel:
    """Маленький значок платины (рядом со спинбоксами — вместо суффикса «пл.»)."""
    ic = QLabel()
    try:
        pix = currency_pixmap("platinum", int(size))
        if pix is not None and not pix.isNull():
            ic.setPixmap(pix)
        else:
            ic.setText("пл.")
    except Exception:  # noqa: BLE001
        ic.setText("пл.")
    ic.setToolTip("платина")
    ic.setFixedWidth(int(size) + 2)
    return ic


# --------------------------------------------------------------------------- small helpers
def _card() -> QFrame:
    f = QFrame()
    f.setObjectName("card")
    return f


def _cap(text: str) -> QLabel:
    """CAPS-заголовок секции (Exo 2 12/600 GOLD, #sectionCap)."""
    lab = QLabel(theme.caps(text))
    lab.setObjectName("sectionCap")
    return lab


def _note(text: str) -> QLabel:
    """Пояснение справа от CAPS-заголовка секции (11,5 px TEXT_MUTED)."""
    lab = QLabel(text)
    lab.setObjectName("hint")
    return lab


def _hairline(object_name: str = "sectionRule") -> QFrame:
    line = QFrame()
    line.setObjectName(object_name)
    line.setFixedHeight(1)
    line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return line


def _section_head(title: str, note: Optional[QWidget] = None) -> QWidget:
    """CAPS-заголовок секции + 1-px hairline до правого края (без рамки-карточки)."""
    box = QWidget()
    v = QVBoxLayout(box)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(7)
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(12)
    row.addWidget(_cap(title))
    row.addStretch(1)
    if note is not None:
        row.addWidget(note, 0, Qt.AlignmentFlag.AlignVCenter)
    v.addLayout(row)
    v.addWidget(_hairline("sectionRule"))
    return box


def _section(title: str, content: QWidget, note: Optional[QWidget] = None) -> QWidget:
    """Секция на фоне страницы: шапка с hairline + контент через 9 px."""
    box = QWidget()
    v = QVBoxLayout(box)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(0)
    v.addWidget(_section_head(title, note))
    v.addSpacing(9)
    v.addWidget(content)
    return box


def _num(text: Any, color: str = theme.TEXT) -> str:
    """HTML-число: 600, цвет по смыслу (TEXT / GREEN / RED / AMBER)."""
    return f'<span style="color:{color}; font-weight:600;">{html.escape(str(text), quote=False)}</span>'


def _txt(text: Any, color: str = theme.TEXT_DIM) -> str:
    return f'<span style="color:{color};">{html.escape(str(text), quote=False)}</span>'


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _sep_row(cols: int = 3) -> str:
    """1-px hairline-разделитель строки rich-text таблицы."""
    return (
        f'<tr><td colspan="{int(cols)}" bgcolor="{theme.BORDER_SOFT}">'
        '<div style="font-size:1px; line-height:1px;">&nbsp;</div></td></tr>'
    )


def _repolish(w: QWidget) -> None:
    try:
        st = w.style()
        st.unpolish(w)
        st.polish(w)
    except Exception:  # noqa: BLE001
        pass


def _today_note() -> QWidget:
    """Одна строка-пояснение к графику: «СЕГОДНЯ — СВЕТЛЕЕ» + 2-px золотая риска."""
    box = QWidget()
    h = QHBoxLayout(box)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(6)
    tick = QFrame()
    tick.setObjectName("chartTick")
    tick.setFixedSize(2, 10)
    h.addWidget(tick, 0, Qt.AlignmentFlag.AlignVCenter)
    lab = QLabel(theme.caps("Сегодня — светлее"))
    lab.setObjectName("tileCaption")
    h.addWidget(lab)
    return box


# --------------------------------------------------------------------------- chart
class DayBarChart(QWidget):
    """0.8.0 раунд 2: 14-дневный график дохода — тонкие 2-px «риски», не залитые столбцы.

    Обычные дни — стальные ``CHART_BAR``, сегодня — ``GOLD_BRIGHT``; значения над рисками
    off-white Fira 11/600 (сегодня — GOLD_BRIGHT), даты Fira 10 (сегодня — GOLD_BRIGHT +
    2-px underline), нулевые дни — короткая риска ``BORDER_STRONG``. 2 линии сетки
    ``CHART_GRID`` + тонкая база; без градиентов, скруглений и теней. Наведение показывает
    доход и расход дня. ``_series`` — список дней из отчёта (тесты).
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._series: list[dict[str, Any]] = []
        self.setMinimumHeight(172)
        self.setFixedHeight(172)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_series(self, series: Any) -> None:
        self._series = [dict(s) for s in (series or []) if isinstance(s, dict)]
        self.update()

    # --- geometry shared by paint / hover ---------------------------------
    @staticmethod
    def _margins(w: float) -> tuple[float, float, float, float]:
        left, right, top, bottom = 10.0, 10.0, 24.0, 28.0
        return left, right, top, bottom

    def _index_at(self, x: float) -> int:
        n = len(self._series)
        if n <= 0:
            return -1
        left, right, _top, _bottom = self._margins(float(self.width()))
        slot = max(1.0, (float(self.width()) - left - right) / n)
        i = int((x - left) // slot)
        return i if 0 <= i < n else -1

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        i = self._index_at(float(event.position().x()))
        if i < 0 or i >= len(self._series):
            QToolTip.hideText()
            return super().mouseMoveEvent(event)
        s = self._series[i]
        try:
            earned = int(s.get("earned") or 0)
        except Exception:  # noqa: BLE001
            earned = 0
        try:
            spent = int(s.get("spent") or 0)
        except Exception:  # noqa: BLE001
            spent = 0
        day = str(s.get("day") or "")
        tip = f"{day} · доход {_fmt_plat(earned)} пл. · расход {_fmt_plat(spent)} пл."
        QToolTip.showText(event.globalPosition().toPoint(), tip, self)
        return super().mouseMoveEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        QToolTip.hideText()
        return super().leaveEvent(event)

    def _empty(self, p: QPainter) -> None:
        w = float(self.width())
        h = float(self.height())
        base_y = h - 28.0
        p.setPen(QPen(QColor(theme.BORDER_GOLD_DIM), 1.0))
        p.drawLine(10, int(base_y), int(w - 10), int(base_y))
        f = QFont(theme.FONT_BODY)
        f.setPixelSize(12)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT_MUTED))
        p.drawText(
            QRectF(10.0, 8.0, w - 20.0, base_y - 20.0),
            Qt.AlignmentFlag.AlignCenter,
            "Пока нет операций за 14 дней — добавьте первую",
        )
        p.end()

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        series = self._series
        if not series:
            self._empty(p)
            return
        try:
            peak = max(int(s.get("earned") or 0) for s in series)
        except Exception:  # noqa: BLE001
            peak = 0
        if peak <= 0:
            self._empty(p)
            return
        w = float(self.width())
        h = float(self.height())
        left, right, top, bottom = self._margins(w)
        plot_h = h - top - bottom
        base_y = h - bottom
        n = len(series)
        slot = max(1.0, (w - left - right) / n)

        # сетка: 2 горизонтальные линии CHART_GRID + тонкая база; вертикальных нет
        p.setPen(QPen(QColor(theme.CHART_GRID), 1.0))
        for frac in (0.33, 0.66):
            y = int(round(base_y - plot_h * frac))
            p.drawLine(int(left), y, int(w - right), y)
        p.setPen(QPen(QColor(theme.BORDER_GOLD_DIM), 1.0))
        p.drawLine(int(left), int(base_y), int(w - right), int(base_y))

        fval = theme.tabular_font(11, 600)
        for i, s in enumerate(series):
            try:
                earned = int(s.get("earned") or 0)
            except Exception:  # noqa: BLE001
                earned = 0
            day = str(s.get("day") or "")
            is_today = i == n - 1
            cx = left + slot * i + slot / 2.0
            if earned > 0:
                # тонкая вертикальная риска 2 px: сталь / сегодня — светлое золото
                bh = max(4.0, plot_h * earned / peak)
                top_y = round(base_y - bh)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(theme.GOLD_BRIGHT if is_today else theme.CHART_BAR))
                p.drawRect(QRectF(round(cx) - 1.0, top_y, 2.0, max(1.0, round(base_y) - top_y)))
                p.setFont(fval)
                p.setPen(QColor(theme.GOLD_BRIGHT if is_today else theme.TEXT))
                p.drawText(
                    QRectF(left + slot * i - 10.0, top_y - 18.0, slot + 20.0, 14.0),
                    Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                    str(earned),
                )
            else:
                # нулевой день — короткая риска BORDER_STRONG у оси
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(theme.BORDER_STRONG))
                p.drawRect(QRectF(round(cx) - 1.0, base_y - 4.0, 2.0, 4.0))

            p.setFont(theme.tabular_font(10, 600 if is_today else 400))
            p.setPen(QColor(theme.GOLD_BRIGHT if is_today else theme.TEXT_MUTED))
            p.drawText(
                QRectF(left + slot * i, base_y + 7.0, slot, 14.0),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                day,
            )
            if is_today and day:
                tw = p.fontMetrics().horizontalAdvance(day)
                p.setPen(QPen(QColor(theme.GOLD), 2.0))
                uy = int(round(base_y + 22.0))
                p.drawLine(int(round(cx - tw / 2.0)), uy, int(round(cx + tw / 2.0)), uy)
        p.end()


# --------------------------------------------------------------------------- manual operation dialog
class ManualOpDialog(QDialog):
    """0.8.0: «ДОБАВИТЬ ОПЕРАЦИЮ» — ручной расход/доход платины (DIALOG_QSS, Forum CAPS)."""

    def __init__(
        self, controller: Any, parent: Optional[QWidget] = None
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self.setWindowTitle(theme.caps("Добавить операцию"))
        self.setModal(False)
        self.resize(480, 320)
        self.setStyleSheet(theme.DIALOG_QSS + _DIALOG_LOCAL_QSS)
        self._build()

    def _field_caption(self, text: str) -> QLabel:
        lab = QLabel(theme.caps(text))
        lab.setObjectName("tileCaption")
        return lab

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 20)
        root.setSpacing(10)

        head = QVBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(2)
        kick = QLabel(theme.caps("Ручная операция"))
        kick.setObjectName("dialogKicker")
        head.addWidget(kick)
        title = QLabel(theme.caps("Добавить операцию"))
        title.setObjectName("dialogTitle")
        head.addWidget(title)
        root.addLayout(head)
        root.addWidget(_hairline("dialogGoldRule"))
        sub = QLabel(
            "Ручная запись покупок (слоты, бустеры, маркет), трейдов и прочих операций — "
            "того, что не попадает в учёт автоматически."
        )
        sub.setObjectName("subtitle")
        sub.setWordWrap(True)
        root.addWidget(sub)

        fields = QHBoxLayout()
        fields.setSpacing(12)

        kind_col = QVBoxLayout()
        kind_col.setSpacing(4)
        kind_col.addWidget(self._field_caption("Тип операции"))
        self._kind = QComboBox()
        self._kind.addItem(theme.caps("Расход"), -1)
        self._kind.addItem(theme.caps("Доход"), 1)
        self._kind.setMinimumWidth(120)
        kind_col.addWidget(self._kind)
        fields.addLayout(kind_col, 1)

        amount_col = QVBoxLayout()
        amount_col.setSpacing(4)
        amount_col.addWidget(self._field_caption("Сумма"))
        amount_row = QHBoxLayout()
        amount_row.setSpacing(6)
        self._amount = QSpinBox()
        self._amount.setRange(1, 999999)
        self._amount.setValue(10)
        self._amount.setFixedWidth(100)
        self._amount.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._amount.setToolTip("Количество платины")
        amount_row.addWidget(self._amount)
        amount_row.addWidget(_plat_icon(14))
        amount_row.addStretch(1)
        amount_col.addLayout(amount_row)
        fields.addLayout(amount_col, 0)

        cat_col = QVBoxLayout()
        cat_col.setSpacing(4)
        cat_col.addWidget(self._field_caption("Категория"))
        self._cat = QComboBox()
        self._cat.addItem(theme.caps("Покупки"), "purchase")
        self._cat.addItem(theme.caps("Трейд"), "trade")
        self._cat.addItem(theme.caps("Прочее"), "other")
        self._cat.setMinimumWidth(120)
        cat_col.addWidget(self._cat)
        fields.addLayout(cat_col, 1)
        root.addLayout(fields)

        item_col = QVBoxLayout()
        item_col.setSpacing(4)
        item_col.addWidget(self._field_caption("Предмет или комментарий"))
        self._item = QLineEdit()
        self._item.setObjectName("field")
        self._item.setPlaceholderText("предмет / комментарий (необязательно)")
        item_col.addWidget(self._item)
        root.addLayout(item_col)
        root.addStretch(1)

        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch(1)
        self._btn_cancel = QPushButton(theme.caps("Отмена"))
        self._btn_cancel.setObjectName("ghost")
        self._btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self._btn_cancel)
        self._btn_ok = QPushButton(theme.caps("Записать"))
        self._btn_ok.setObjectName("primary")
        self._btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ok.setDefault(True)
        self._btn_ok.clicked.connect(self._submit)
        btns.addWidget(self._btn_ok)
        root.addLayout(btns)

    def _submit(self) -> None:
        try:
            sign = int(self._kind.currentData() or -1)
        except Exception:  # noqa: BLE001
            sign = -1
        try:
            amount = int(self._amount.value())
        except Exception:  # noqa: BLE001
            amount = 0
        try:
            cat = str(self._cat.currentData() or "purchase")
        except Exception:  # noqa: BLE001
            cat = "purchase"
        item = str(self._item.text() or "").strip()
        if not item:
            item = "Покупка" if sign < 0 else "Доход"
        fn = getattr(self._controller, "add_manual_plat", None)
        if callable(fn):
            try:
                fn(sign * amount, cat, item, "")
            except Exception:  # noqa: BLE001
                pass
        self.accept()


# --------------------------------------------------------------------------- page
class ReportPage(QWidget):
    """Страница «Платина» (ТОРГОВЛЯ → Платина)."""

    def __init__(self, controller: Any, window: Any = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._window = window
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
        self._manual_dialog: Optional[Any] = None
        self._last_good_report: Optional[dict[str, Any]] = None
        self._report_error = ""
        signal = getattr(controller, "report_changed", None)
        if signal is not None:
            try:
                signal.connect(self._on_report_changed)
            except Exception:  # noqa: BLE001
                pass
        self._build(holder)
        self.refresh()

    # ------------------------------------------------------------------ build
    def _build(self, host: QWidget) -> None:
        # локальные hairline/tone-правила (см. _LOCAL_QSS) — только для этого экрана
        host.setStyleSheet(_LOCAL_QSS)
        root = QVBoxLayout(host)
        # 28 + 20 = 48: при 8-px скроллбаре контент ровно 912 px (как Инвентарь/Реликвии)
        root.setContentsMargins(28, 16, 20, 20)
        root.setSpacing(16)

        # --- шапка: kicker → H1 Forum CAPS (+sub, действия) → золотая линейка с засечкой
        header = QWidget()
        hv = QVBoxLayout(header)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(0)
        hv.addWidget(kicker("Торговля · Учёт"))
        hv.addSpacing(3)
        head = QHBoxLayout()
        head.setSpacing(8)
        tcol = QVBoxLayout()
        tcol.setSpacing(1)
        title = QLabel(theme.caps("Платина"))
        title.setObjectName("pageTitle")
        tcol.addWidget(title)
        sub = QLabel(
            "Доход — продажи и ручные операции; баланс — снимок инвентаря и операции после него."
        )
        sub.setObjectName("pageSub")
        sub.setWordWrap(True)
        tcol.addWidget(sub)
        head.addLayout(tcol, 1)
        self._btn_add_op = QPushButton(theme.caps("Добавить операцию"))
        self._btn_add_op.setObjectName("primary")
        self._btn_add_op.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add_op.setToolTip("Ручная операция: расход или доход платины")
        self._btn_add_op.clicked.connect(self._open_manual_dialog)
        head.addWidget(self._btn_add_op, 0, Qt.AlignmentFlag.AlignBottom)
        self._btn_refresh = QPushButton(theme.caps("Обновить"))
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.setToolTip("Перечитать отчёт по платине")
        self._btn_refresh.clicked.connect(self.refresh)
        head.addWidget(self._btn_refresh, 0, Qt.AlignmentFlag.AlignBottom)
        hv.addLayout(head)
        # Stage 7: background report error (the last good report stays on screen).
        self._report_error_label = QLabel("")
        self._report_error_label.setObjectName("hint")
        self._report_error_label.setWordWrap(True)
        self._report_error_label.setStyleSheet(f"color: {theme.AMBER};")
        self._report_error_label.setVisible(False)
        hv.addWidget(self._report_error_label)
        hv.addSpacing(9)
        hv.addWidget(GoldRule())
        root.addWidget(header)

        # --- hero: один золотой блок (chrome.ChamferPanel) — статус баланса + 3 метрики
        self._period_cards: dict[str, tuple[QLabel, QLabel, QLabel]] = {}
        hero = ChamferPanel()
        hroot = QVBoxLayout(hero)
        hroot.setContentsMargins(0, 0, 0, 0)
        hroot.setSpacing(0)

        # статус-строка в шапке hero: «Сейчас: 486 · с 19.12: 400 → 486 (Δ +86)» (UX S1)
        strip = QWidget()
        sh = QHBoxLayout(strip)
        sh.setContentsMargins(20, 8, 18, 8)
        sh.setSpacing(8)
        mark = QFrame()
        mark.setObjectName("heroMark")
        mark.setFixedSize(4, 4)
        sh.addWidget(mark, 0, Qt.AlignmentFlag.AlignVCenter)
        bcap = QLabel(theme.caps("Баланс"))
        bcap.setObjectName("tileCaption")
        sh.addWidget(bcap)
        self._hero_balance_label = QLabel("Сейчас: —")
        self._hero_balance_label.setObjectName("heroBalance")
        self._hero_balance_label.setTextFormat(Qt.TextFormat.RichText)
        self._hero_balance_label.setToolTip(
            "Текущий баланс платины и изменение с последнего сохранения инвентаря."
        )
        sh.addWidget(self._hero_balance_label, 1)
        hroot.addWidget(strip)
        hroot.addWidget(_hairline("heroSep"))

        cols = QHBoxLayout()
        cols.setContentsMargins(0, 0, 0, 0)
        cols.setSpacing(0)

        def _hero_col(
            caption: str, caption_role: str = "tileCaption", mark_on: bool = False
        ) -> tuple[QWidget, QVBoxLayout]:
            col = QWidget()
            lay = QVBoxLayout(col)
            lay.setContentsMargins(18, 12, 16, 13)
            lay.setSpacing(3)
            cap_row = QHBoxLayout()
            cap_row.setContentsMargins(0, 0, 0, 0)
            cap_row.setSpacing(7)
            if mark_on:
                dot = QFrame()
                dot.setObjectName("heroMark")
                dot.setFixedSize(4, 4)
                cap_row.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
            cap = QLabel(theme.caps(caption))
            cap.setObjectName(caption_role)
            cap_row.addWidget(cap)
            cap_row.addStretch(1)
            lay.addLayout(cap_row)
            return col, lay

        def _hero_hint() -> QLabel:
            lab = QLabel("")
            lab.setObjectName("hint")
            lab.setWordWrap(True)
            lab.setTextFormat(Qt.TextFormat.RichText)
            return lab

        def _hero_vsep() -> QFrame:
            sep = QFrame()
            sep.setObjectName("heroSep")
            sep.setFixedWidth(1)
            return sep

        col_t, lay_t = _hero_col("Сегодня", "sectionCap", mark_on=True)
        big = QLabel(_rich("0 пл.", 26))
        big.setObjectName("heroValue")
        big.setTextFormat(Qt.TextFormat.RichText)
        lay_t.addWidget(big)
        sub_t = _hero_hint()
        lay_t.addWidget(sub_t)
        extra_t = _hero_hint()
        lay_t.addWidget(extra_t)
        self._period_cards["today"] = (big, sub_t, extra_t)
        cols.addWidget(col_t, 41)

        for key, caption in (("week", "За неделю"), ("month", "За месяц")):
            cols.addWidget(_hero_vsep())
            col, lay = _hero_col(caption, "tileCaption")
            b = QLabel(_rich("0 пл.", 18))
            b.setObjectName("metricValue")
            b.setTextFormat(Qt.TextFormat.RichText)
            lay.addWidget(b)
            s = _hero_hint()
            lay.addWidget(s)
            e = _hero_hint()
            lay.addWidget(e)
            self._period_cards[key] = (b, s, e)
            cols.addWidget(col, 27 if key == "week" else 32)
        hroot.addLayout(cols)
        root.addWidget(hero)

        # --- расхождения: warning-баннер без рамки (2-px AMBER слева), над графиком (UX S1)
        self._reconcile_card = _card()  # objectName "card" — на него смотрит _fill_reconcile
        self._reconcile_card.setProperty("tone", "warning")
        rc = QHBoxLayout(self._reconcile_card)
        rc.setContentsMargins(16, 11, 12, 11)
        rc.setSpacing(12)
        left_box = QVBoxLayout()
        left_box.setSpacing(2)
        self._reconcile_title = _cap("Расхождения с инвентарём")
        left_box.addWidget(self._reconcile_title)
        self._reconcile_text = QLabel("")
        self._reconcile_text.setObjectName("hint")
        self._reconcile_text.setWordWrap(True)
        self._reconcile_text.setTextFormat(Qt.TextFormat.RichText)
        left_box.addWidget(self._reconcile_text)
        rc.addLayout(left_box, 1)
        self._btn_reconcile = QPushButton(theme.caps("Разобрать →"))
        self._btn_reconcile.setObjectName("linkBtn")
        self._btn_reconcile.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_reconcile.setToolTip("Открыть сверку с инвентарём в настройках")
        self._btn_reconcile.clicked.connect(self._open_reconcile)
        rc.addWidget(self._btn_reconcile, 0, Qt.AlignmentFlag.AlignVCenter)
        self._reconcile_card.setVisible(False)
        root.addWidget(self._reconcile_card)

        # --- график: секция без рамки; тонкие риски вместо залитых столбцов
        self._chart = DayBarChart()
        root.addWidget(_section("Доход за 14 дней, пл.", self._chart, note=_today_note()))

        # --- цели: hairline-строки на фоне страницы, 4-px прогресс из QSS темы
        gbox = QWidget()
        gv = QVBoxLayout(gbox)
        gv.setContentsMargins(0, 0, 0, 0)
        gv.setSpacing(0)
        self._goal_spins: dict[str, QSpinBox] = {}
        self._goal_progs: dict[str, QProgressBar] = {}
        self._goal_txts: dict[str, QLabel] = {}
        self._goals_loading = False
        for gk, glabel in (("day", "День"), ("week", "Неделя"), ("month", "Месяц")):
            row = QFrame()
            row.setObjectName("goalRow")
            row.setFixedHeight(40)
            gr = QHBoxLayout(row)
            gr.setContentsMargins(0, 0, 0, 0)
            gr.setSpacing(10)
            gl = QLabel(theme.caps(glabel))
            gl.setObjectName("tileCaption")
            gl.setFixedWidth(68)
            gr.addWidget(gl)
            gs = QSpinBox()
            gs.setRange(0, 999999)
            gs.setSingleStep(10)
            gs.setSpecialValueText("выкл")
            gs.setFixedWidth(90)
            gs.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            gs.setToolTip("Цель по платине; 0 — выключена")
            gs.valueChanged.connect(lambda _v, k=gk: self._on_goal_changed(k))
            gr.addWidget(gs)
            gr.addWidget(_plat_icon(14))
            gp = QProgressBar()
            gp.setObjectName("goalProg")
            gp.setRange(0, 100)
            gp.setValue(0)
            gp.setTextVisible(False)
            gp.setFixedHeight(4)
            gp.setProperty("done", False)
            gr.addWidget(gp, 1)
            gt = QLabel("цель не задана")
            gt.setObjectName("goalText")
            gt.setFixedWidth(224)
            gt.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            gt.setTextFormat(Qt.TextFormat.RichText)
            gt.setProperty("done", False)
            gt.setProperty("off", True)
            gr.addWidget(gt)
            gv.addWidget(row)
            self._goal_spins[gk] = gs
            self._goal_progs[gk] = gp
            self._goal_txts[gk] = gt
        gh = QLabel("0 — выкл · при достижении цели придёт уведомление «Дневная цель выполнена».")
        gh.setObjectName("hint")
        gh.setWordWrap(True)
        gv.addSpacing(8)
        gv.addWidget(gh)
        root.addWidget(
            _section(
                "Цели",
                gbox,
                note=_note("день — с 00:00 · неделя — с понедельника · месяц — с 1-го"),
            )
        )

        # --- баланс + рекорды: две колонки без рамок
        row2 = QHBoxLayout()
        row2.setSpacing(28)

        bbox = QWidget()
        lb = QVBoxLayout(bbox)
        lb.setContentsMargins(0, 0, 0, 0)
        lb.setSpacing(6)
        now_row = QHBoxLayout()
        now_row.setContentsMargins(0, 0, 0, 0)
        now_row.setSpacing(8)
        now_cap = QLabel("Сейчас:")
        now_cap.setObjectName("heroUnit")
        now_row.addWidget(now_cap, 0, Qt.AlignmentFlag.AlignBottom)
        self._balance_now_label = QLabel("—")
        self._balance_now_label.setObjectName("metricValue")
        self._balance_now_label.setProperty("empty", True)
        self._balance_now_label.setTextFormat(Qt.TextFormat.RichText)
        now_row.addWidget(self._balance_now_label, 0, Qt.AlignmentFlag.AlignBottom)
        now_row.addStretch(1)
        lb.addLayout(now_row)
        self._balance_label = QLabel("—")
        self._balance_label.setObjectName("hint")
        self._balance_label.setWordWrap(True)
        self._balance_label.setTextFormat(Qt.TextFormat.RichText)
        self._balance_label.setToolTip(
            "Учтено операциями — продажи и ручные операции. Не учтено — разница, которую "
            "не удалось объяснить сохранениями инвентаря."
        )
        lb.addWidget(self._balance_label)
        # Stage 7: amber wallet-reconciliation badge + explicit user acknowledgement.
        self._wallet_conflict_label = QLabel("")
        self._wallet_conflict_label.setObjectName("walletConflict")
        self._wallet_conflict_label.setWordWrap(True)
        self._wallet_conflict_label.setTextFormat(Qt.TextFormat.RichText)
        self._wallet_conflict_label.setStyleSheet(
            f"color: {theme.AMBER}; font-weight: 600;"
        )
        self._wallet_conflict_label.setVisible(False)
        lb.addWidget(self._wallet_conflict_label)
        self._btn_wallet_ack = QPushButton("Принять текущий баланс как новый якорь")
        self._btn_wallet_ack.setObjectName("linkBtn")
        self._btn_wallet_ack.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_wallet_ack.setStyleSheet(f"color: {theme.AMBER};")
        self._btn_wallet_ack.setVisible(False)
        self._btn_wallet_ack.clicked.connect(self._ack_wallet_conflict)
        lb.addWidget(self._btn_wallet_ack, 0, Qt.AlignmentFlag.AlignLeft)
        row2.addWidget(_section("Баланс платины", bbox), 1, Qt.AlignmentFlag.AlignTop)

        rbox = QWidget()
        lr = QVBoxLayout(rbox)
        lr.setContentsMargins(0, 0, 0, 0)
        lr.setSpacing(0)
        self._records_label = QLabel("— пока нет данных")
        self._records_label.setObjectName("dim")
        self._records_label.setWordWrap(True)
        self._records_label.setTextFormat(Qt.TextFormat.RichText)
        self._records_label.setToolTip(
            "Средний чек — средняя сумма одной продажи за месяц. Серия — сколько дней "
            "подряд были продажи."
        )
        lr.addWidget(self._records_label)
        row2.addWidget(_section("Рекорды и серии", rbox), 1, Qt.AlignmentFlag.AlignTop)
        root.addLayout(row2)

        # --- топ предметов · месяц | последние операции: две колонки без рамок
        row3 = QHBoxLayout()
        row3.setSpacing(28)
        tbox = QWidget()
        lt = QVBoxLayout(tbox)
        lt.setContentsMargins(0, 0, 0, 0)
        lt.setSpacing(0)
        self._top_label = QLabel("— пока нет продаж за месяц")
        self._top_label.setObjectName("hint")
        self._top_label.setWordWrap(True)
        self._top_label.setTextFormat(Qt.TextFormat.RichText)
        lt.addWidget(self._top_label)
        row3.addWidget(_section("Топ предметов · месяц", tbox), 1, Qt.AlignmentFlag.AlignTop)

        rbox2 = QWidget()
        lrec = QVBoxLayout(rbox2)
        lrec.setContentsMargins(0, 0, 0, 0)
        lrec.setSpacing(0)
        self._recent_label = QLabel("— пока нет операций")
        self._recent_label.setObjectName("hint")
        self._recent_label.setWordWrap(True)
        self._recent_label.setTextFormat(Qt.TextFormat.RichText)
        lrec.addWidget(self._recent_label)
        row3.addWidget(_section("Последние операции", rbox2), 1, Qt.AlignmentFlag.AlignTop)
        root.addLayout(row3)
        root.addStretch(1)

    # ------------------------------------------------------------------ actions
    def _open_reconcile(self) -> None:
        win = self._window
        try:
            if win is not None and hasattr(win, "show_page"):
                win.show_page("settings")
            page = getattr(win, "_settings_page", None) if win is not None else None
            if page is not None and hasattr(page, "set_tab"):
                page.set_tab("ledger")
        except Exception:  # noqa: BLE001
            pass

    def _open_manual_dialog(self) -> None:
        try:
            dlg = ManualOpDialog(self._controller, parent=self.window())
            dlg.finished.connect(lambda _r=0: self.refresh())
            self._manual_dialog = dlg
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
        except Exception:  # noqa: BLE001
            self._manual_dialog = None

    # ------------------------------------------------------------------ data
    def on_show(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        """Ask the controller for a fresh report without running the scan on the UI thread.

        Real controllers compute in a worker and emit ``report_changed`` (latest-
        wins); fake/test controllers that only expose the synchronous
        ``platinum_report()`` keep the old immediate behaviour.
        """
        request = getattr(self._controller, "request_platinum_report", None)
        if callable(request):
            try:
                request()
            except Exception as exc:  # noqa: BLE001
                self._show_report_error(str(exc) or type(exc).__name__)
            return
        fn = getattr(self._controller, "platinum_report", None)
        if not callable(fn):
            return
        try:
            rep = dict(fn() or {})
        except Exception as exc:  # noqa: BLE001
            # Keep the last good report on screen; show the error instead of zeros.
            self._show_report_error(str(exc) or type(exc).__name__)
            return
        self._apply_report(rep)

    def _show_report_error(self, message: str) -> None:
        self._report_error = str(message or "неизвестная ошибка")
        try:
            self._report_error_label.setText(
                f"Не удалось обновить отчёт: {self._report_error}"
            )
            self._report_error_label.setVisible(True)
        except Exception:  # noqa: BLE001
            pass

    def _clear_report_error(self) -> None:
        self._report_error = ""
        try:
            self._report_error_label.setText("")
            self._report_error_label.setVisible(False)
        except Exception:  # noqa: BLE001
            pass

    def _on_report_changed(self) -> None:
        """Main-thread slot: the worker applied a fresh result or recorded an error."""
        try:
            fn = getattr(self._controller, "cached_platinum_report", None)
            rep = dict(fn() or {}) if callable(fn) else {}
            err_fn = getattr(self._controller, "platinum_report_error", None)
            err = str(err_fn() or "") if callable(err_fn) else ""
            if rep:
                self._apply_report(rep)
            elif not err:
                # e.g. a full ledger clear: drop the old history from the screen
                self._apply_report({})
            if err:
                self._show_report_error(err)
            else:
                self._clear_report_error()
        except Exception:  # noqa: BLE001
            pass

    def _apply_report(self, rep: dict[str, Any]) -> None:
        self._last_good_report = dict(rep)
        self._clear_report_error()
        self._fill_periods(rep)
        self._fill_balance(rep)
        self._fill_goals(rep)
        self._fill_records(rep)
        self._fill_chart(rep)
        self._fill_top(rep)
        self._fill_recent(rep)
        self._fill_reconcile()
        self._fill_wallet_conflict(rep)

    def _ack_wallet_conflict(self) -> None:
        fn = getattr(self._controller, "acknowledge_wallet_conflict", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    def _fill_wallet_conflict(self, rep: dict[str, Any]) -> None:
        """Amber «Баланс платины не сверён» badge with the conflict reason."""
        wallet = rep.get("wallet") if isinstance(rep.get("wallet"), dict) else {}
        conflict = wallet.get("conflict")
        reason = ""
        if isinstance(conflict, dict):
            reason = str(conflict.get("reason") or "")
        if not reason:
            reason = str(rep.get("wallet_conflict_reason") or "")
        visible = bool(reason or rep.get("wallet_conflict"))
        try:
            self._wallet_conflict_label.setVisible(visible)
            self._btn_wallet_ack.setVisible(visible)
            if not visible:
                return
            reason = reason or "unknown"
            self._wallet_conflict_label.setText(_rich(wallet_conflict_text(reason), glue=True))
            anchor = wallet.get("anchor")
            can_ack = isinstance(anchor, dict) and anchor.get("amount") is not None
            self._btn_wallet_ack.setEnabled(bool(can_ack))
            self._btn_wallet_ack.setToolTip(
                "Снять конфликт, оставив текущий якорь и операции — история не меняется."
                if can_ack
                else "Нужен новый полный снимок инвентаря: у кошелька нет валидного якоря."
            )
        except Exception:  # noqa: BLE001
            pass

    def _fill_periods(self, rep: dict[str, Any]) -> None:
        for key, _title, days in _PERIODS:
            big, sub, extra = self._period_cards[key]
            p = rep.get(key) or {}
            earned = int(p.get("earned") or 0)
            spent = int(p.get("spent") or 0)
            cnt = int(p.get("count") or 0)
            sign = "+" if earned > 0 else ""
            # hero-число и метрика — off-white sans 600 (#heroValue / #metricValue);
            # знак/единица — через _rich: «пл.» превращается в значок платины.
            big.setText(_rich(f"{sign}{_fmt_plat(earned)} пл.", 26 if key == "today" else 18))
            sub.setText(_rich(f"Потрачено: {_fmt_plat(spent)} пл. · операций: {cnt}", glue=True))
            cats = p.get("categories") or {}
            inc_parts: list[str] = []
            exp_parts: list[str] = []
            for ck in ("prime_junk", "trade"):
                if int(cats.get(ck) or 0):
                    inc_parts.append(f"{_CATEGORY_RU[ck]} {_fmt_plat(cats[ck])} пл.")
            for ck, v in cats.items():
                if ck not in ("prime_junk", "trade") and int(v or 0):
                    inc_parts.append(f"{_CATEGORY_RU.get(str(ck), str(ck))} {_fmt_plat(v)} пл.")
            exp_cats = p.get("expense_categories") or {}
            for ck, v in exp_cats.items():
                if int(v or 0):
                    exp_parts.append(f"{_CATEGORY_RU.get(str(ck), str(ck))} −{_fmt_plat(v)} пл.")
            avg_part = ""
            if key != "today" and earned > 0:
                try:
                    elapsed = int(p.get("elapsed_days") or days)
                    avg = earned / max(1, elapsed)
                except Exception:  # noqa: BLE001
                    avg = 0.0
                avg_part = f"в среднем {_fmt_dec(avg)} пл./день"
            # неделя/месяц: доход, расход и среднее — каждая группа своей строкой,
            # чтобы при переносе в узкой колонке не оставалось висячей «·»
            if key == "today":
                all_parts = inc_parts + exp_parts
                text = " · ".join(all_parts) if all_parts else "пока тихо"
            else:
                lines = [s for s in (" · ".join(inc_parts), " · ".join(exp_parts), avg_part) if s]
                text = "\n".join(lines) if lines else "пока тихо"
            extra.setText(_rich(text, glue=True))

    def _fill_balance(self, rep: dict[str, Any]) -> None:
        at = rep.get("all_time") or {}
        now_bal = rep.get("balance_now")
        # 0.9.x: with the wallet present, ``balance_now is None`` means the live
        # platinum is unknown — never present the last snapshot's balance_end as
        # «сейчас».  Legacy/fake report dicts without a wallet keep the old fallback.
        if now_bal is None and "wallet" not in rep:
            now_bal = at.get("balance_end")
        is_empty = now_bal is None
        if is_empty:
            self._balance_now_label.setText("—")
        else:
            self._balance_now_label.setText(_rich(f"{_fmt_plat(now_bal)} пл.", 20, glue=True))
        if bool(self._balance_now_label.property("empty")) != is_empty:
            self._balance_now_label.setProperty("empty", is_empty)
            _repolish(self._balance_now_label)
        try:
            wallet = rep.get("wallet") or {}
            src = str(rep.get("balance_now_source") or wallet.get("source") or "")
            as_of = rep.get("balance_now_as_of") or wallet.get("as_of")
            when_txt = (
                time.strftime("%d.%m.%Y %H:%M", time.localtime(float(as_of))) if as_of else ""
            )
            if is_empty:
                tip = "Баланс платины пока неизвестен: нужен снимок инвентаря."
            elif src == "snapshot+pending":
                net = int(wallet.get("pending_net") or 0)
                tip = (
                    f"Платина сейчас: снимок {wallet.get('anchor_amount')} "
                    f"и операции после него {net:+d}"
                )
                tip += f" · на {when_txt}" if when_txt else ""
            elif src == "snapshot":
                tip = "Платина по последнему снимку инвентаря"
                tip += f" · {when_txt}" if when_txt else ""
            else:
                tip = "Текущий баланс платины"
            self._balance_now_label.setToolTip(tip)
        except Exception:  # noqa: BLE001
            pass

        def _sg(v: Any) -> str:
            try:
                n = int(v)
            except (TypeError, ValueError):
                return "?"
            return ("+" if n > 0 else "") + _fmt_plat(n)

        b0 = at.get("balance_start")
        b1 = at.get("balance_end")
        bd = at.get("balance_delta")
        un = at.get("unexplained")
        try:
            ts0 = float(at.get("balance_from_ts") or 0)
            when = time.strftime("%d.%m %H:%M", time.localtime(ts0)) if ts0 else ""
            when_short = time.strftime("%d.%m", time.localtime(ts0)) if ts0 else ""
        except Exception:  # noqa: BLE001
            when, when_short = "", ""
        delta_color = (
            theme.GREEN if bd is not None and int(bd) > 0
            else (theme.RED if bd is not None and int(bd) < 0 else theme.TEXT_DIM)
        )
        un_color = theme.AMBER if un not in (0, None) else theme.TEXT_DIM
        muted = theme.TEXT_MUTED

        # --- статус-строка в шапке hero: «Сейчас: 486 · с 19.12: 400 → 486 (Δ +86)»
        if is_empty:
            hb = (
                f'<span style="color:{theme.TEXT_DIM};">Сейчас:</span> '
                f'<span style="color:{theme.TEXT_MUTED};">—</span>'
            )
        else:
            hb = (
                f'<span style="color:{theme.TEXT_DIM};">Сейчас:</span> '
                f'<span style="color:{theme.TEXT}; font-size:15px; font-weight:600;">'
                f'{_fmt_plat(now_bal)}</span>\u00a0{_plat_tag(14)}'
            )
        if b0 is not None and b1 is not None and bd is not None:
            prefix = f"с {when_short}:" if when_short else ""
            hb += (
                f' <span style="color:{theme.TEXT_MUTED};">·</span> '
                + (_txt(prefix, theme.TEXT_DIM) + "\u00a0" if prefix else "")
                + _num(f"{_fmt_plat(b0)}\u00a0→\u00a0{_fmt_plat(b1)}")
                + f' <span style="color:{muted};">(Δ</span>\u00a0{_num(_sg(bd), delta_color)}'
                f'<span style="color:{muted};">)</span>'
            )
        self._hero_balance_label.setText(hb)

        # --- разбивка баланса в секции «Баланс платины»
        if b0 is None or b1 is None or bd is None:
            txt = (
                "— пока нет сохранений инвентаря: баланс появится после первого сохранения.<br>"
                "Показаны только учтённые операции."
            )
            self._balance_label.setText(txt)
            return
        we = int(at.get("balance_earned") or 0)
        ws = int(at.get("balance_spent") or 0)
        # две детерминированные строки (без висячих «·» при переносе на 1130 px):
        #   С 19.12 01:43: 400 → 486 (Δ +86)
        #   учтено операциями +192/−35 · не учтено −71
        line1 = ""
        if when:
            line1 += _txt(f"С {when}:", theme.TEXT_DIM) + "\u00a0"
        line1 += _num(f"{_fmt_plat(b0)}\u00a0→\u00a0{_fmt_plat(b1)}")
        line1 += (
            f' <span style="color:{muted};">(Δ</span>\u00a0{_num(_sg(bd), delta_color)}'
            f'<span style="color:{muted};">)</span>'
        )
        line2 = (
            f'{_txt("учтено операциями")}\u00a0{_num("+" + _fmt_plat(we), theme.GREEN)}'
            f'<span style="color:{muted};">/</span>{_num("−" + _fmt_plat(ws), theme.RED)}'
            f' <span style="color:{muted};">·</span> '
            f'{_txt("не учтено")}\u00a0{_num(_sg(un), un_color)}'
        )
        line = line1 + "<br>" + line2
        if not is_empty and rep.get("balance_now_source") == "snapshot+pending":
            wallet = rep.get("wallet") or {}
            net = wallet.get("pending_net")
            try:
                net_num = int(net or 0)
            except (TypeError, ValueError):
                net_num = 0
            line += (
                f'<br><span style="color:{muted};">Сейчас с учётом операций: '
                f'{_num(_fmt_plat(now_bal), theme.TEXT)} '
                f'(снимок {_num(_fmt_plat(wallet.get("anchor_amount")))} '
                f'и операции {_num(_sg(net_num), theme.GREEN if net_num > 0 else theme.RED if net_num < 0 else muted)})</span>'
            )
        if at.get("balance_partial"):
            line += (
                f'<br><span style="color:{muted};">Баланс — с последнего сохранения '
                "инвентаря.</span>"
            )
        self._balance_label.setText(line)

    def _fill_goals(self, rep: dict[str, Any]) -> None:
        cfg = controller_cfg(self._controller)
        goals = {
            "day": int(getattr(cfg, "platinum_goal_day", 0) or 0),
            "week": int(getattr(cfg, "platinum_goal_week", 0) or 0),
            "month": int(getattr(cfg, "platinum_goal_month", 0) or 0),
        }
        earned = {
            "day": int((rep.get("today") or {}).get("earned") or 0),
            "week": int((rep.get("week") or {}).get("earned") or 0),
            "month": int((rep.get("month") or {}).get("earned") or 0),
        }
        self._goals_loading = True
        try:
            for k in ("day", "week", "month"):
                g = goals[k]
                e = earned[k]
                sp = self._goal_spins[k]
                if sp.value() != g:
                    sp.blockSignals(True)
                    sp.setValue(g)
                    sp.blockSignals(False)
                pr = self._goal_progs[k]
                tx = self._goal_txts[k]
                done = False
                if g > 0:
                    pr.setRange(0, g)
                    pr.setValue(min(e, g))
                    done = e >= g
                    tx.setText(
                        _rich(
                            ("выполнено: " if done else "")
                            + f"{_fmt_plat(e)} / {_fmt_plat(g)} пл.",
                            11,
                            glue=True,
                        )
                    )
                else:
                    pr.setRange(0, 1)
                    pr.setValue(0)
                    tx.setText("цель не задана")
                for w, props in ((pr, {"done": done}), (tx, {"done": done, "off": g <= 0})):
                    changed = False
                    for name, val in props.items():
                        if bool(w.property(name)) != bool(val):
                            w.setProperty(name, val)
                            changed = True
                    if changed:
                        _repolish(w)
        finally:
            self._goals_loading = False

    def _on_goal_changed(self, key: str) -> None:
        if getattr(self, "_goals_loading", False):
            return
        try:
            val = int(self._goal_spins[key].value())
        except Exception:  # noqa: BLE001
            return
        fn = getattr(self._controller, "set_platinum_goals", None)
        if callable(fn):
            try:
                fn(**{key: val})
            except Exception:  # noqa: BLE001
                pass
        self.refresh()

    def _fill_records(self, rep: dict[str, Any]) -> None:
        if not rep.get("has_data"):
            self._records_label.setText("— пока нет данных")
            return
        st = rep.get("stats") or {}
        tag = _plat_tag(12)
        muted = theme.TEXT_MUTED
        lines: list[str] = []
        try:
            avg = float(st.get("avg_check_month") or 0)
            lines.append(f'{_txt("Средний чек (месяц):")} {_num(_fmt_dec(avg))} {tag}')
        except Exception:  # noqa: BLE001
            pass
        bs = st.get("best_sale")
        if isinstance(bs, dict):
            item = html.escape(str(bs.get("item") or ""), quote=False)
            lines.append(
                f'{_txt("Лучшая сделка:")} {_num("+" + _fmt_plat(bs.get("delta")))} {tag} '
                f'<span style="color:{muted};">— {item}</span>'
            )
        bd = st.get("best_day")
        if isinstance(bd, dict):
            day_s = html.escape(str(bd.get("day") or "?"), quote=False)
            lines.append(
                f'<span style="color:{theme.TEXT_DIM};">Лучший день: {day_s}</span> '
                f'<span style="color:{muted};">·</span> {_num(_fmt_plat(bd.get("earned")))} {tag}'
            )
        try:
            streak = int(st.get("streak") or 0)
            best = int(st.get("best_streak") or 0)
        except Exception:  # noqa: BLE001
            streak, best = 0, 0
        lines.append(
            f'<span style="color:{theme.TEXT_DIM};">Серия: {streak}</span> '
            f'<span style="color:{muted};">дн. · рекорд</span> {_num(best)}'
        )
        self._records_label.setText("<br>".join(lines) if lines else "— пока нет данных")

    def _fill_chart(self, rep: dict[str, Any]) -> None:
        try:
            self._chart.set_series(rep.get("series") or [])
        except Exception:  # noqa: BLE001
            pass

    def _fill_top(self, rep: dict[str, Any]) -> None:
        month = rep.get("month") or {}
        top = list(month.get("top") or [])
        if not top:
            self._top_label.setText("— пока нет продаж за месяц")
            return
        rows: list[str] = []
        for i, t in enumerate(top, start=1):
            try:
                name = html.escape(str(t.get("name") or "?"), quote=False)
                total = _fmt_plat(t.get("total"))
                qty = int(t.get("qty") or 0)
                cnt = int(t.get("count") or 0)
            except Exception:  # noqa: BLE001
                continue
            meta_bits: list[str] = []
            if qty:
                meta_bits.append(f"{qty} шт.")
            if cnt:
                meta_bits.append(f"{cnt} {_plural(cnt, 'продажа', 'продажи', 'продаж')}")
            meta = ""
            if meta_bits:
                meta = (
                    f'<br><span style="color:{theme.TEXT_MUTED}; font-size:11px;">'
                    f'{" · ".join(meta_bits)}</span>'
                )
            if rows:
                rows.append(_sep_row(3))
            rows.append(
                "<tr>"
                f'<td width="30" style="padding-top:5px; padding-bottom:5px; color:{theme.GOLD}; '
                f'font-size:11px; font-weight:600;">{i:02d}</td>'
                f'<td style="padding-top:5px; padding-bottom:5px; color:{theme.TEXT}; '
                f'font-size:12.5px;">{name}{meta}</td>'
                f'<td align="right" nowrap style="padding-top:5px; padding-bottom:5px; '
                f'color:{theme.GOLD}; font-size:12px; font-weight:600;">{total} {_plat_tag(12)}</td>'
                "</tr>"
            )
        if not rows:
            self._top_label.setText("— пока нет продаж за месяц")
            return
        self._top_label.setText(
            '<table width="100%" cellspacing="0" cellpadding="0">' + "".join(rows) + "</table>"
        )

    def _fill_recent(self, rep: dict[str, Any]) -> None:
        recent = list(rep.get("recent") or [])
        if not recent:
            self._recent_label.setText("— пока нет операций")
            return
        rows: list[str] = []
        for r in recent[:8]:
            try:
                ts = float(r.get("ts") or 0)
                when = time.strftime("%d.%m %H:%M", time.localtime(ts)) if ts else "?"
                d = int(r.get("delta") or 0)
                item = html.escape(str(r.get("item") or "?"), quote=False)
                qty = int(r.get("qty") or 0)
                cat = _CATEGORY_RU.get(
                    str(r.get("category") or ""), str(r.get("category") or "")
                )
                sign = "+" if d > 0 else "−"
                amount = f"{sign}{_fmt_plat(abs(d))}"
                color = theme.GREEN if d > 0 else theme.RED
            except Exception:  # noqa: BLE001
                continue
            meta_html = ""
            if qty > 0:
                meta_html += (
                    f' <span style="color:{theme.TEXT_MUTED}; font-size:11.5px;">×{qty}</span>'
                )
            if cat:
                meta_html += (
                    f' <span style="color:{theme.TEXT_MUTED}; font-size:11px;">'
                    f'· {html.escape(str(cat), quote=False)}</span>'
                )
            if rows:
                rows.append(_sep_row(3))
            rows.append(
                "<tr>"
                f'<td width="84" nowrap style="padding-top:5px; padding-bottom:5px; '
                f'color:{theme.TEXT_MUTED}; font-size:11px;">{when}</td>'
                f'<td style="padding-top:5px; padding-bottom:5px; color:{theme.TEXT}; '
                f'font-size:12.5px;">{item}{meta_html}</td>'
                f'<td align="right" nowrap style="padding-top:5px; padding-bottom:5px; '
                f'color:{color}; font-size:12px; font-weight:600;">{amount} {_plat_tag(11)}</td>'
                "</tr>"
            )
        if not rows:
            self._recent_label.setText("— пока нет операций")
            return
        self._recent_label.setText(
            '<table width="100%" cellspacing="0" cellpadding="0">' + "".join(rows) + "</table>"
        )

    def _fill_reconcile(self) -> None:
        n = 0
        try:
            st = self._controller.ledger_status() or {}
            n = int(st.get("unresolved") or 0)
        except Exception:  # noqa: BLE001
            n = 0
        try:
            self._reconcile_card.setVisible(n > 0)
        except Exception:  # noqa: BLE001
            pass
        if n > 0:
            try:
                self._reconcile_text.setText(
                    _rich(
                        f"Не сходится с инвентарём: {n} "
                        f"{_plural(n, 'позиция', 'позиции', 'позиций')}. "
                        "Возможно, это крафт, продажа или трейд."
                    )
                )
            except Exception:  # noqa: BLE001
                pass
