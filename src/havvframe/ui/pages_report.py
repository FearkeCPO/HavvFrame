"""0.7.0: «Платина» — доходы, цели и баланс (бывшая «Отчётность»).

Тёмный Орокин: hero-показатель «Сегодня», 14-дневный график, цели, рекорды,
баланс из снимков AlecaFrame и расхождения с инвентарём. Ручная операция — в диалоге.
"""
from __future__ import annotations

import html
import time
from typing import Any, Optional

from PySide6.QtCore import QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen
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
    QVBoxLayout,
    QWidget,
)

from . import theme
from .icons import currency_pixmap
from .pages_misc import _card, _section_title, controller_cfg

__all__ = ["ReportPage", "ManualOpDialog", "DayBarChart"]

_CATEGORY_RU = {
    "prime_junk": "прайм-хлам",
    "trade": "торговля",
    "purchase": "покупки",
    "other": "прочее",
}
_PERIODS = (("today", "СЕГОДНЯ", 1), ("week", "ЗА НЕДЕЛЮ", 7), ("month", "ЗА МЕСЯЦ", 30))


def _fmt_plat(value: Any) -> str:
    try:
        v = int(value or 0)
    except (TypeError, ValueError):
        v = 0
    return f"{v:,}".replace(",", " ")


def _plat_tag(size: int = 13) -> str:
    """0.6.9: HTML-тег значка платины (assets/ui/currency/platinum.png) для rich-text QLabel."""
    try:
        from ..core.paths import assets_dir

        path = assets_dir() / "ui" / "currency" / "platinum.png"
        if path.is_file():
            url = QUrl.fromLocalFile(str(path)).toString()
            return f'<img src="{url}" width="{int(size)}" height="{int(size)}" align="middle">'
    except Exception:  # noqa: BLE001
        pass
    return "пл."


def _rich(text: Any, size: int = 13) -> str:
    """0.6.9: rich-text для QLabel: экранировать, «пл.» → значок платины, переводы строк → <br>."""
    out = html.escape(str(text), quote=False).replace("\n", "<br>")
    return out.replace("пл.", _plat_tag(size))


def _plat_icon(size: int = 14) -> QLabel:
    """0.6.9: маленький значок платины (рядом со спинбоксами — вместо суффикса «пл.»)."""
    ic = QLabel()
    try:
        ic.setPixmap(currency_pixmap("platinum", int(size)))
    except Exception:  # noqa: BLE001
        ic.setText("пл.")
    ic.setToolTip("платина")
    ic.setFixedWidth(int(size) + 2)
    return ic


# --------------------------------------------------------------------------- chart
class DayBarChart(QWidget):
    """0.7.0: 14-дневный график дохода — золотые столбики на всю ширину карточки."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._series: list[dict[str, Any]] = []
        self.setMinimumHeight(168)
        self.setFixedHeight(176)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_series(self, series: Any) -> None:
        self._series = [dict(s) for s in (series or []) if isinstance(s, dict)]
        self.update()

    def _empty(self, p: QPainter) -> None:
        f = QFont(theme.FONT_BODY)
        f.setPixelSize(12)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT_MUTED))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "— пока нет продаж за 14 дней")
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
        w = self.width()
        h = self.height()
        left, right = 8.0, 8.0
        top, bottom = 22.0, 24.0
        plot_h = h - top - bottom
        n = len(series)
        slot = max(1.0, (w - left - right) / n)
        bw = max(6.0, min(34.0, slot * 0.5))
        base_y = h - bottom
        p.setPen(QPen(QColor(theme.BORDER_SOFT), 1.0))
        p.drawLine(int(left), int(base_y), int(w - right), int(base_y))

        fval = QFont(theme.FONT_BODY)
        fval.setPixelSize(10)
        fval.setWeight(QFont.Weight.DemiBold)
        fday = QFont(theme.FONT_BODY)
        fday.setPixelSize(10)

        for i, s in enumerate(series):
            try:
                earned = int(s.get("earned") or 0)
            except Exception:  # noqa: BLE001
                earned = 0
            day = str(s.get("day") or "")
            x = left + slot * i + (slot - bw) / 2.0
            is_today = i == n - 1
            if earned > 0:
                bh = max(4.0, plot_h * earned / peak)
                grad = QLinearGradient(0, base_y - bh, 0, base_y)
                grad.setColorAt(0.0, QColor(theme.GOLD_BRIGHT))
                grad.setColorAt(1.0, QColor(theme.GOLD))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(grad)
                p.drawRoundedRect(QRectF(x, base_y - bh, bw, bh), 3.0, 3.0)
                p.setPen(QColor(theme.GOLD_BRIGHT if is_today else theme.TEXT_DIM))
                p.setFont(fval)
                p.drawText(
                    QRectF(x - 18, base_y - bh - 16, bw + 36, 14),
                    Qt.AlignmentFlag.AlignCenter,
                    str(earned),
                )
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(theme.BORDER))
                p.drawRoundedRect(QRectF(x + bw / 2 - 1.5, base_y - 3, 3, 3), 1.5, 1.5)
            p.setPen(QColor(theme.GOLD_BRIGHT if is_today else theme.TEXT_FAINT))
            f = QFont(fday)
            if is_today:
                f.setWeight(QFont.Weight.DemiBold)
            p.setFont(f)
            p.drawText(
                QRectF(x - 18, base_y + 4, bw + 36, 14),
                Qt.AlignmentFlag.AlignCenter,
                day,
            )
        p.end()


# --------------------------------------------------------------------------- manual operation dialog
class ManualOpDialog(QDialog):
    """0.7.0: «Добавить операцию» — ручной расход/доход платины (вынесен с страницы в диалог)."""

    def __init__(
        self, controller: Any, parent: Optional[QWidget] = None
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self.setWindowTitle("Добавить операцию")
        self.setModal(False)
        self.resize(470, 280)
        self.setStyleSheet(theme.DIALOG_QSS)
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(10)
        title = QLabel("Добавить операцию")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        sub = QLabel("Ручная запись: покупки (слоты, бустеры, маркет), трейды, прочее — то, что не ловится автоматически.")
        sub.setObjectName("subtitle")
        sub.setWordWrap(True)
        root.addWidget(sub)

        row = QHBoxLayout()
        row.setSpacing(8)
        self._kind = QComboBox()
        self._kind.addItem("− Расход", -1)
        self._kind.addItem("+ Доход", 1)
        row.addWidget(self._kind)
        self._amount = QSpinBox()
        self._amount.setRange(1, 999999)
        self._amount.setValue(10)
        self._amount.setFixedWidth(96)
        row.addWidget(self._amount)
        row.addWidget(_plat_icon(14))
        self._cat = QComboBox()
        self._cat.addItem("покупки", "purchase")
        self._cat.addItem("трейд", "trade")
        self._cat.addItem("прочее", "other")
        row.addWidget(self._cat)
        row.addStretch(1)
        root.addLayout(row)

        self._item = QLineEdit()
        self._item.setObjectName("field")
        self._item.setPlaceholderText("предмет / комментарий (необязательно)")
        root.addWidget(self._item)
        root.addStretch(1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self._btn_cancel = QPushButton("Отмена")
        self._btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self._btn_cancel)
        self._btn_ok = QPushButton("Записать")
        self._btn_ok.setObjectName("primary")
        self._btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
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
        self._build(holder)
        self.refresh()

    # ------------------------------------------------------------------ build
    def _build(self, host: QWidget) -> None:
        root = QVBoxLayout(host)
        root.setContentsMargins(28, 22, 28, 20)
        root.setSpacing(12)

        head = QHBoxLayout()
        title = QLabel("Платина")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        head.addStretch(1)
        self._btn_add_op = QPushButton("＋  Добавить операцию")
        self._btn_add_op.setObjectName("ghost")
        self._btn_add_op.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add_op.clicked.connect(self._open_manual_dialog)
        head.addWidget(self._btn_add_op)
        self._btn_refresh = QPushButton("↻  Обновить")
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.clicked.connect(self.refresh)
        head.addWidget(self._btn_refresh)
        root.addLayout(head)

        hint = QLabel(
            "Доход и расход платины: продажи из «Моих ордеров» → «Продано», ручные операции и "
            "баланс из снимков AlecaFrame. День — с 00:00, неделя — с понедельника, месяц — с 1-го."
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        # --- hero: сегодня
        self._period_cards: dict[str, tuple[QLabel, QLabel, QLabel]] = {}
        hero = _card()
        hl = QVBoxLayout(hero)
        hl.setContentsMargins(22, 16, 22, 16)
        hl.setSpacing(2)
        hl.addWidget(_section_title("СЕГОДНЯ"))
        big = QLabel(_rich("0 пл.", 28))
        big.setStyleSheet(
            f"font-family: '{theme.FONT_BODY}'; color: {theme.GOLD_BRIGHT}; font-size: 44px; "
            "font-weight: 700; background: transparent;"
        )
        hl.addWidget(big)
        sub = QLabel("")
        sub.setObjectName("hint")
        sub.setWordWrap(True)
        hl.addWidget(sub)
        extra = QLabel("")
        extra.setObjectName("hint")
        extra.setWordWrap(True)
        hl.addWidget(extra)
        self._period_cards["today"] = (big, sub, extra)
        root.addWidget(hero)

        # --- неделя / месяц
        row = QHBoxLayout()
        row.setSpacing(10)
        for key in ("week", "month"):
            c = _card()
            lay = QVBoxLayout(c)
            lay.setContentsMargins(18, 14, 18, 14)
            lay.setSpacing(2)
            cap = "ЗА НЕДЕЛЮ" if key == "week" else "ЗА МЕСЯЦ"
            lay.addWidget(_section_title(cap))
            b = QLabel(_rich("0 пл.", 18))
            b.setStyleSheet(
                f"font-family: '{theme.FONT_BODY}'; color: {theme.GOLD_BRIGHT}; "
                "font-size: 26px; font-weight: 700; background: transparent;"
            )
            lay.addWidget(b)
            s = QLabel("")
            s.setObjectName("hint")
            s.setWordWrap(True)
            lay.addWidget(s)
            e = QLabel("")
            e.setObjectName("hint")
            e.setWordWrap(True)
            lay.addWidget(e)
            self._period_cards[key] = (b, s, e)
            row.addWidget(c, 1)
        root.addLayout(row)

        # --- график 14 дней
        cc = _card()
        lc = QVBoxLayout(cc)
        lc.setContentsMargins(16, 12, 16, 10)
        lc.setSpacing(4)
        lc.addWidget(_section_title("ПО ДНЯМ · 14 ДНЕЙ"))
        self._chart = DayBarChart()
        lc.addWidget(self._chart)
        root.addWidget(cc)

        # --- цели
        cg = _card()
        lg = QVBoxLayout(cg)
        lg.setContentsMargins(16, 12, 16, 12)
        lg.setSpacing(6)
        lg.addWidget(_section_title("ЦЕЛИ"))
        self._goal_spins: dict[str, QSpinBox] = {}
        self._goal_progs: dict[str, QProgressBar] = {}
        self._goal_txts: dict[str, QLabel] = {}
        self._goals_loading = False
        for gk, glabel in (("day", "День"), ("week", "Неделя"), ("month", "Месяц")):
            gr = QHBoxLayout()
            gr.setSpacing(8)
            gl = QLabel(glabel)
            gl.setFixedWidth(58)
            gl.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 12px;")
            gr.addWidget(gl)
            gs = QSpinBox()
            gs.setRange(0, 999999)
            gs.setSingleStep(10)
            gs.setSpecialValueText("выкл")
            gs.setFixedWidth(90)
            gs.valueChanged.connect(lambda _v, k=gk: self._on_goal_changed(k))
            gr.addWidget(gs)
            gr.addWidget(_plat_icon(14))
            gp = QProgressBar()
            gp.setRange(0, 100)
            gp.setValue(0)
            gp.setTextVisible(False)
            gp.setFixedHeight(8)
            gp.setStyleSheet(
                f"QProgressBar {{ background: {theme.BG_PANEL}; border: none; border-radius: 4px; }}"
                f" QProgressBar::chunk {{ background: {theme.GOLD}; border-radius: 4px; }}"
            )
            gr.addWidget(gp, 1)
            gt = QLabel("цель не задана")
            gt.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 11.5px;")
            gt.setFixedWidth(176)
            gr.addWidget(gt)
            lg.addLayout(gr)
            self._goal_spins[gk] = gs
            self._goal_progs[gk] = gp
            self._goal_txts[gk] = gt
        gh = QLabel("0 = выкл · при достижении цели придёт уведомление «Дневная цель выполнена».")
        gh.setObjectName("hint")
        gh.setWordWrap(True)
        lg.addWidget(gh)
        root.addWidget(cg)

        # --- баланс + рекорды (двухколоночная строка)
        row2 = QHBoxLayout()
        row2.setSpacing(10)
        cb = _card()
        lb = QVBoxLayout(cb)
        lb.setContentsMargins(16, 12, 16, 12)
        lb.setSpacing(6)
        lb.addWidget(_section_title("БАЛАНС ПЛАТИНЫ"))
        self._balance_now_label = QLabel(_rich("Сейчас: — пл."))
        self._balance_now_label.setStyleSheet(
            f"font-family: '{theme.FONT_BODY}'; color: {theme.GOLD_BRIGHT}; font-size: 22px; "
            "font-weight: 700; background: transparent;"
        )
        lb.addWidget(self._balance_now_label)
        self._balance_label = QLabel("—")
        self._balance_label.setObjectName("hint")
        self._balance_label.setWordWrap(True)
        lb.addWidget(self._balance_label)
        lb.addStretch(1)
        row2.addWidget(cb, 1)

        cr = _card()
        lr = QVBoxLayout(cr)
        lr.setContentsMargins(16, 12, 16, 12)
        lr.setSpacing(6)
        lr.addWidget(_section_title("РЕКОРДЫ И СЕРИИ"))
        self._records_label = QLabel("— пока пусто")
        self._records_label.setObjectName("hint")
        self._records_label.setWordWrap(True)
        lr.addWidget(self._records_label)
        lr.addStretch(1)
        row2.addWidget(cr, 1)
        root.addLayout(row2)

        # --- расхождения (видна, только если есть)
        self._reconcile_card = _card()
        try:
            self._reconcile_card.setStyleSheet(
                f"QFrame#card {{ background: {theme.BG_CARD}; border: 1px solid {theme.AMBER}; border-radius: 12px; }}"
            )
        except Exception:  # noqa: BLE001
            pass
        rc = QHBoxLayout(self._reconcile_card)
        rc.setContentsMargins(16, 12, 16, 12)
        rc.setSpacing(10)
        left_box = QVBoxLayout()
        left_box.setSpacing(2)
        self._reconcile_title = _section_title("РАСХОЖДЕНИЯ С ИНВЕНТАРЁМ")
        left_box.addWidget(self._reconcile_title)
        self._reconcile_text = QLabel("")
        self._reconcile_text.setObjectName("hint")
        self._reconcile_text.setWordWrap(True)
        left_box.addWidget(self._reconcile_text)
        rc.addLayout(left_box, 1)
        self._btn_reconcile = QPushButton("Разобрать →")
        self._btn_reconcile.setObjectName("ghost")
        self._btn_reconcile.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_reconcile.clicked.connect(self._open_reconcile)
        rc.addWidget(self._btn_reconcile)
        self._reconcile_card.setVisible(False)
        root.addWidget(self._reconcile_card)

        # --- топ предметов / последние операции
        row3 = QHBoxLayout()
        row3.setSpacing(10)
        ct = _card()
        lt = QVBoxLayout(ct)
        lt.setContentsMargins(16, 12, 16, 12)
        lt.setSpacing(6)
        lt.addWidget(_section_title("ТОП ПРЕДМЕТОВ · МЕСЯЦ"))
        self._top_label = QLabel("— пока пусто")
        self._top_label.setWordWrap(True)
        self._top_label.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 12.5px; background: transparent;")
        lt.addWidget(self._top_label)
        lt.addStretch(1)
        row3.addWidget(ct, 1)

        crec = _card()
        lrec = QVBoxLayout(crec)
        lrec.setContentsMargins(16, 12, 16, 12)
        lrec.setSpacing(6)
        lrec.addWidget(_section_title("ПОСЛЕДНИЕ ОПЕРАЦИИ"))
        self._recent_label = QLabel("— пока пусто")
        self._recent_label.setWordWrap(True)
        self._recent_label.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 12px; background: transparent;")
        lrec.addWidget(self._recent_label)
        lrec.addStretch(1)
        row3.addWidget(crec, 1)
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
        fn = getattr(self._controller, "platinum_report", None)
        rep: dict[str, Any] = {}
        if callable(fn):
            try:
                rep = dict(fn() or {})
            except Exception:  # noqa: BLE001
                rep = {}
        self._fill_periods(rep)
        self._fill_balance(rep)
        self._fill_goals(rep)
        self._fill_records(rep)
        self._fill_chart(rep)
        self._fill_top(rep)
        self._fill_recent(rep)
        self._fill_reconcile()

    def _fill_periods(self, rep: dict[str, Any]) -> None:
        for key, _title, days in _PERIODS:
            big, sub, extra = self._period_cards[key]
            p = rep.get(key) or {}
            earned = int(p.get("earned") or 0)
            spent = int(p.get("spent") or 0)
            cnt = int(p.get("count") or 0)
            sign = "+" if earned > 0 else ""
            big.setText(_rich(f"{sign}{_fmt_plat(earned)} пл.", 26 if key == "today" else 18))
            color = theme.GOLD_BRIGHT if earned > 0 else theme.TEXT_MUTED
            big.setStyleSheet(
                f"font-family: '{theme.FONT_BODY}'; color: {color}; "
                f"font-size: {44 if key == 'today' else 26}px; font-weight: 700; background: transparent;"
            )
            sub.setText(_rich(f"Потрачено: {_fmt_plat(spent)} пл. · операций: {cnt}"))
            cats = p.get("categories") or {}
            parts: list[str] = []
            for ck in ("prime_junk", "trade"):
                if int(cats.get(ck) or 0):
                    parts.append(f"{_CATEGORY_RU[ck]} {_fmt_plat(cats[ck])}")
            for ck, v in cats.items():
                if ck not in ("prime_junk", "trade") and int(v or 0):
                    parts.append(f"{_CATEGORY_RU.get(str(ck), str(ck))} {_fmt_plat(v)}")
            exp_cats = p.get("expense_categories") or {}
            for ck, v in exp_cats.items():
                if int(v or 0):
                    parts.append(f"{_CATEGORY_RU.get(str(ck), str(ck))} −{_fmt_plat(v)}")
            if key != "today":
                try:
                    elapsed = int(p.get("elapsed_days") or days)
                    avg = earned / max(1, elapsed)
                except Exception:  # noqa: BLE001
                    avg = 0.0
                parts.append(f"в среднем {avg:.1f} пл./день")
            extra.setText(_rich(" · ".join(parts) if parts else "пока тихо"))

    def _fill_balance(self, rep: dict[str, Any]) -> None:
        at = rep.get("all_time") or {}
        now_bal = rep.get("balance_now")
        if now_bal is None:
            now_bal = at.get("balance_end")
        if now_bal is None:
            self._balance_now_label.setText(_rich("Сейчас: — пл."))
            self._balance_now_label.setStyleSheet(
                f"font-family: '{theme.FONT_BODY}'; color: {theme.TEXT_MUTED}; font-size: 22px; "
                "font-weight: 700; background: transparent;"
            )
        else:
            self._balance_now_label.setText(_rich(f"Сейчас: {_fmt_plat(now_bal)} пл."))
            self._balance_now_label.setStyleSheet(
                f"font-family: '{theme.FONT_BODY}'; color: {theme.GOLD_BRIGHT}; font-size: 22px; "
                "font-weight: 700; background: transparent;"
            )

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
        if b0 is None or b1 is None or bd is None:
            txt = (
                "— пока нет снимков баланса: платина появится после снимка AlecaFrame.\n"
                "Ниже — только учтённые операции."
            )
            self._balance_label.setText(txt)
            return
        try:
            ts0 = float(at.get("balance_from_ts") or 0)
            when = time.strftime("%d.%m %H:%M", time.localtime(ts0)) if ts0 else ""
        except Exception:  # noqa: BLE001
            when = ""
        we = int(at.get("balance_earned") or 0)
        ws = int(at.get("balance_spent") or 0)
        line = (
            f"С {when}: {_fmt_plat(b0)} → {_fmt_plat(b1)} (Δ {_sg(bd)}) · "
            f"учтено +{_fmt_plat(we)}/−{_fmt_plat(ws)} · неучтено {_sg(un)}"
        )
        if at.get("balance_partial"):
            line += " · от первого снимка"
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
                if g > 0:
                    pr.setRange(0, g)
                    pr.setValue(min(e, g))
                    done = e >= g
                    tx.setText(
                        _rich(
                            ("выполнено: " if done else "")
                            + f"{_fmt_plat(e)} / {_fmt_plat(g)} пл."
                        )
                    )
                    tx.setStyleSheet(
                        f"color: {theme.GREEN if done else theme.TEXT_DIM}; font-size: 11.5px; font-weight: 600;"
                    )
                else:
                    pr.setRange(0, 1)
                    pr.setValue(0)
                    tx.setText("цель не задана")
                    tx.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 11.5px;")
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
            self._records_label.setText("— пока пусто")
            return
        st = rep.get("stats") or {}
        parts: list[str] = []
        try:
            avg = float(st.get("avg_check_month") or 0)
            parts.append(f"Средний чек (месяц): {avg:.1f} пл.")
        except Exception:  # noqa: BLE001
            pass
        bs = st.get("best_sale")
        if isinstance(bs, dict):
            parts.append(f"Лучшая сделка: +{_fmt_plat(bs.get('delta'))} пл. — {bs.get('item')}")
        bd = st.get("best_day")
        if isinstance(bd, dict):
            parts.append(f"Лучший день: {bd.get('day')} — {_fmt_plat(bd.get('earned'))} пл.")
        parts.append(f"Серия: {int(st.get('streak') or 0)} дн. (рекорд {int(st.get('best_streak') or 0)})")
        self._records_label.setText(_rich(" · ".join(parts)))

    def _fill_chart(self, rep: dict[str, Any]) -> None:
        try:
            self._chart.set_series(rep.get("series") or [])
        except Exception:  # noqa: BLE001
            pass

    def _fill_top(self, rep: dict[str, Any]) -> None:
        month = rep.get("month") or {}
        top = list(month.get("top") or [])
        if not top:
            self._top_label.setText("— пока пусто")
            return
        lines: list[str] = []
        for i, t in enumerate(top, start=1):
            try:
                name = str(t.get("name") or "?")
                total = _fmt_plat(t.get("total"))
                qty = int(t.get("qty") or 0)
                cnt = int(t.get("count") or 0)
                lines.append(f"{i}. {name} — {total} пл. ({qty} шт. · {cnt} продаж)")
            except Exception:  # noqa: BLE001
                continue
        self._top_label.setText(_rich("\n".join(lines)) if lines else "— пока пусто")

    def _fill_recent(self, rep: dict[str, Any]) -> None:
        recent = list(rep.get("recent") or [])
        if not recent:
            self._recent_label.setText("— пока пусто")
            return
        lines: list[str] = []
        for r in recent[:12]:
            try:
                ts = float(r.get("ts") or 0)
                when = time.strftime("%d.%m %H:%M", time.localtime(ts)) if ts else "?"
                d = int(r.get("delta") or 0)
                sign = "+" if d > 0 else "−"
                item = str(r.get("item") or "?")
                qty = int(r.get("qty") or 0)
                cat = _CATEGORY_RU.get(str(r.get("category") or ""), str(r.get("category") or ""))
                lines.append(f"{when} · {item} ×{qty} · {sign}{_fmt_plat(abs(d))} пл. · {cat}")
            except Exception:  # noqa: BLE001
                continue
        self._recent_label.setText(_rich("\n".join(lines)) if lines else "— пока пусто")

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
                        f"Снимок не смог объяснить {n} расхождени(й). Разберись, что это было — "
                        "крафт, продажа, трейд."
                    )
                )
            except Exception:  # noqa: BLE001
                pass
