"""0.6.6: «Отчётность» — платиновые показатели (день / неделя / месяц) из LedgerX.

Данные — ``controller.platinum_report()`` → ``InventoryLedger.platinum_report()`` (таблица
``ledger_plat``: продажи WFM, кнопка «Продано» и авто-детект disappearance ордеров).
"""
from __future__ import annotations

import html
import time
from typing import Any, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .icons import currency_pixmap
from .pages_misc import _card, _section_title, controller_cfg

__all__ = ["ReportPage"]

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
    """0.6.9: маленький значок платины (для строк со спинбоксами — вместо суффикса «пл.»)."""
    ic = QLabel()
    try:
        ic.setPixmap(currency_pixmap("platinum", int(size)))
    except Exception:  # noqa: BLE001
        ic.setText("пл.")
    ic.setToolTip("платина")
    ic.setFixedWidth(int(size) + 2)
    return ic


class ReportPage(QWidget):
    """Страница «Отчётность» (ТОРГОВЛЯ → Отчётность)."""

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
        self._build(holder)
        self.refresh()

    # ------------------------------------------------------------------ build
    def _build(self, host: QWidget) -> None:
        root = QVBoxLayout(host)
        root.setContentsMargins(28, 22, 28, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        title = QLabel("Отчётность")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        head.addStretch(1)
        self._btn_refresh = QPushButton("↻  Обновить")
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.clicked.connect(self.refresh)
        head.addWidget(self._btn_refresh)
        root.addLayout(head)

        hint = QLabel(
            "Платиновые операции LedgerX: продажи через «Мои ордера» → «Продано» (и авто-детект "
            "исчезнувших sell-ордеров WFM). День — с 00:00 по местному времени, неделя — с "
            "понедельника, месяц — с 1-го числа."
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        cards = QHBoxLayout()
        cards.setSpacing(10)
        self._period_cards: dict[str, tuple[QLabel, QLabel, QLabel]] = {}
        for key, title_txt, _days in _PERIODS:
            c = _card()
            l = QVBoxLayout(c)
            l.setContentsMargins(16, 12, 16, 12)
            l.setSpacing(4)
            l.addWidget(_section_title(title_txt))
            big = QLabel(_rich("0 пл.", 18))
            big.setStyleSheet(
                f"color: {theme.GOLD_BRIGHT}; font-size: 24px; font-weight: 800; background: transparent;"
            )
            l.addWidget(big)
            sub = QLabel("")
            sub.setObjectName("hint")
            sub.setWordWrap(True)
            l.addWidget(sub)
            extra = QLabel("")
            extra.setObjectName("hint")
            extra.setWordWrap(True)
            l.addWidget(extra)
            self._period_cards[key] = (big, sub, extra)
            cards.addWidget(c, 1)
        root.addLayout(cards)

        # 0.6.7: баланс платины (из снимков AlecaFrame)
        cb = _card()
        lb = QVBoxLayout(cb)
        lb.setContentsMargins(16, 12, 16, 12)
        lb.setSpacing(6)
        lb.addWidget(_section_title("БАЛАНС ПЛАТИНЫ"))
        self._balance_now_label = QLabel(_rich("Сейчас: — пл."))
        self._balance_now_label.setStyleSheet(
            f"color: {theme.GOLD_BRIGHT}; font-size: 15px; font-weight: 700;"
        )
        lb.addWidget(self._balance_now_label)
        self._balance_label = QLabel("—")
        self._balance_label.setObjectName("hint")
        self._balance_label.setWordWrap(True)
        lb.addWidget(self._balance_label)
        root.addWidget(cb)

        # 0.6.7: цели (день / неделя / месяц) + прогресс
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
            gs.setFixedWidth(96)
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
        gh = QLabel("0 = выкл. При достижении цели придёт уведомление («Дневная цель выполнена»).")
        gh.setObjectName("hint")
        gh.setWordWrap(True)
        lg.addWidget(gh)
        root.addWidget(cg)

        # 0.6.7: рекорды и серии
        cr = _card()
        lr = QVBoxLayout(cr)
        lr.setContentsMargins(16, 12, 16, 12)
        lr.setSpacing(6)
        lr.addWidget(_section_title("РЕКОРДЫ И СЕРИИ"))
        self._records_label = QLabel("— пока пусто")
        self._records_label.setObjectName("hint")
        self._records_label.setWordWrap(True)
        lr.addWidget(self._records_label)
        root.addWidget(cr)

        # 0.6.7: ручная операция (расход/доход)
        cm = _card()
        lm = QVBoxLayout(cm)
        lm.setContentsMargins(16, 12, 16, 12)
        lm.setSpacing(6)
        lm.addWidget(_section_title("РУЧНАЯ ОПЕРАЦИЯ"))
        mr = QHBoxLayout()
        mr.setSpacing(6)
        self._manual_pl_kind = QComboBox()
        self._manual_pl_kind.addItem("− Расход", -1)
        self._manual_pl_kind.addItem("+ Доход", 1)
        mr.addWidget(self._manual_pl_kind)
        self._manual_pl_amount = QSpinBox()
        self._manual_pl_amount.setRange(1, 999999)
        self._manual_pl_amount.setFixedWidth(96)
        mr.addWidget(self._manual_pl_amount)
        mr.addWidget(_plat_icon(14))
        self._manual_pl_cat = QComboBox()
        self._manual_pl_cat.addItem("покупки", "purchase")
        self._manual_pl_cat.addItem("трейд", "trade")
        self._manual_pl_cat.addItem("прочее", "other")
        mr.addWidget(self._manual_pl_cat)
        self._manual_pl_item = QLineEdit()
        self._manual_pl_item.setObjectName("field")
        self._manual_pl_item.setPlaceholderText("предмет / комментарий (необязательно)")
        mr.addWidget(self._manual_pl_item, 1)
        self._btn_manual_pl = QPushButton("Записать")
        self._btn_manual_pl.setObjectName("ghost")
        self._btn_manual_pl.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_manual_pl.clicked.connect(self._on_manual_pl_added)
        mr.addWidget(self._btn_manual_pl)
        lm.addLayout(mr)
        mh = QLabel(
            "Ручной ввод: покупки (слоты, бустеры, маркет), трейды, прочее — то, что не ловится "
            "автоматически. Расходы идут в «Потрачено» и в категорию «покупки»."
        )
        mh.setObjectName("hint")
        mh.setWordWrap(True)
        lm.addWidget(mh)
        root.addWidget(cm)

        c2 = _card()
        l2 = QVBoxLayout(c2)
        l2.setContentsMargins(16, 12, 16, 12)
        l2.setSpacing(6)
        l2.addWidget(_section_title("ПО ДНЯМ · 14 ДНЕЙ"))
        self._days_box = QVBoxLayout()
        self._days_box.setSpacing(4)
        l2.addLayout(self._days_box)
        root.addWidget(c2)

        c3 = _card()
        l3 = QVBoxLayout(c3)
        l3.setContentsMargins(16, 12, 16, 12)
        l3.setSpacing(6)
        l3.addWidget(_section_title("ТОП ПРЕДМЕТОВ · МЕСЯЦ"))
        self._top_label = QLabel("— пока пусто")
        self._top_label.setWordWrap(True)
        self._top_label.setObjectName("hint")
        l3.addWidget(self._top_label)
        root.addWidget(c3)

        c4 = _card()
        l4 = QVBoxLayout(c4)
        l4.setContentsMargins(16, 12, 16, 12)
        l4.setSpacing(6)
        l4.addWidget(_section_title("ПОСЛЕДНИЕ ОПЕРАЦИИ"))
        self._recent_label = QLabel("— пока пусто")
        self._recent_label.setWordWrap(True)
        self._recent_label.setObjectName("hint")
        l4.addWidget(self._recent_label)
        root.addWidget(c4)
        root.addStretch(1)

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
        self._fill_days(rep)
        self._fill_top(rep)
        self._fill_recent(rep)

    def _fill_periods(self, rep: dict[str, Any]) -> None:
        for key, _title, days in _PERIODS:
            big, sub, extra = self._period_cards[key]
            p = rep.get(key) or {}
            earned = int(p.get("earned") or 0)
            spent = int(p.get("spent") or 0)
            cnt = int(p.get("count") or 0)
            sign = "+" if earned > 0 else ""
            big.setText(_rich(f"{sign}{_fmt_plat(earned)} пл.", 20))
            big.setStyleSheet(
                f"color: {theme.GOLD_BRIGHT if earned > 0 else theme.TEXT_MUTED}; "
                "font-size: 24px; font-weight: 800; background: transparent;"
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
                    # 0.6.10: среднее за прошедшие дни периода, а не за полные 7/30.
                    elapsed = int(p.get("elapsed_days") or days)
                    avg = earned / max(1, elapsed)
                except Exception:  # noqa: BLE001
                    avg = 0.0
                parts.append(f"в среднем {avg:.1f} пл./день")
            extra.setText(_rich(" · ".join(parts) if parts else "пока тихо"))

    def _fill_days(self, rep: dict[str, Any]) -> None:
        self._day_amount_labels: list[QLabel] = []
        try:
            while self._days_box.count():
                it = self._days_box.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.deleteLater()
        except Exception:  # noqa: BLE001
            pass
        series = list(rep.get("series") or [])
        try:
            peak = max(int(s.get("earned") or 0) for s in series) if series else 0
        except Exception:  # noqa: BLE001
            peak = 0
        if not series or peak <= 0:
            lab = QLabel("— пока нет продаж за 14 дней")
            lab.setObjectName("hint")
            self._days_box.addWidget(lab)
            return
        for s in series:
            try:
                day = str(s.get("day") or "")
                earned = int(s.get("earned") or 0)
            except Exception:  # noqa: BLE001
                continue
            row = QWidget()
            hl = QHBoxLayout(row)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(8)
            dl = QLabel(day)
            dl.setFixedWidth(42)
            dl.setStyleSheet(
                f"color: {theme.TEXT if earned > 0 else theme.TEXT_MUTED}; font-size: 11.5px;"
            )
            hl.addWidget(dl)
            bar = QFrame()
            bar.setFixedHeight(8)
            try:
                width = max(2, int(earned / peak * 260)) if earned > 0 else 2
            except Exception:  # noqa: BLE001
                width = 2
            bar.setFixedWidth(width)
            bar.setStyleSheet(
                f"background: {theme.GOLD if earned > 0 else theme.BORDER}; border: none; border-radius: 4px;"
            )
            hl.addWidget(bar)
            al = QLabel(_rich(f"{_fmt_plat(earned)} пл.") if earned > 0 else "—")
            if earned > 0:
                self._day_amount_labels.append(al)
            al.setStyleSheet(
                f"color: {theme.GOLD_BRIGHT if earned > 0 else theme.TEXT_MUTED}; font-size: 11.5px; font-weight: 600;"
            )
            hl.addWidget(al)
            hl.addStretch(1)
            self._days_box.addWidget(row)

    def _fill_top(self, rep: dict[str, Any]) -> None:
        month = rep.get("month") or {}
        top = list(month.get("top") or [])
        if not top:
            self._top_label.setText("— пока пусто")
            return
        lines: list[str] = []
        for t in top:
            try:
                name = str(t.get("name") or "?")
                total = _fmt_plat(t.get("total"))
                qty = int(t.get("qty") or 0)
                cnt = int(t.get("count") or 0)
                lines.append(f"• {name} — {total} пл. ({qty} шт. · {cnt} продаж)")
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

    # ------------------------------------------------------------------ 0.6.7
    def _fill_balance(self, rep: dict[str, Any]) -> None:
        now_bal = rep.get("balance_now")
        if now_bal is None:
            self._balance_now_label.setText(_rich("Сейчас: — пл. (нужен снимок AlecaFrame)"))
            self._balance_now_label.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: 15px; font-weight: 700;"
            )
        else:
            self._balance_now_label.setText(_rich(f"Сейчас: {_fmt_plat(now_bal)} пл."))
            self._balance_now_label.setStyleSheet(
                f"color: {theme.GOLD_BRIGHT}; font-size: 15px; font-weight: 700;"
            )

        def _sg(v: Any) -> str:
            try:
                n = int(v)
            except (TypeError, ValueError):
                return "?"
            return ("+" if n > 0 else "") + _fmt_plat(n)

        lines: list[str] = []
        for key, name in (("today", "Сегодня"), ("week", "За неделю"), ("month", "За месяц")):
            p = rep.get(key) or {}
            b0 = p.get("balance_start")
            b1 = p.get("balance_end")
            bd = p.get("balance_delta")
            un = p.get("unexplained")
            if b0 is None or b1 is None or bd is None:
                lines.append(f"{name}: нет данных о балансе на начало периода")
                continue
            s = (
                f"{name}: {_fmt_plat(b0)} → {_fmt_plat(b1)} (Δ {_sg(bd)}) · "
                f"учтено +{_fmt_plat(p.get('earned'))}/−{_fmt_plat(p.get('spent'))}"
            )
            if un is not None:
                s += f" · неучтено {_sg(un)}"
            if p.get("balance_partial"):
                s += " · баланс с первого снимка"
            lines.append(s)
        if now_bal is None:
            lines.append(
                "Баланс берётся из снимков AlecaFrame (Prefs: платина); пока снимков нет — "
                "только учтённые операции."
            )
        self._balance_label.setText(_rich("\n".join(lines)) if lines else "— пока пусто")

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

    def _on_manual_pl_added(self) -> None:
        try:
            sign = int(self._manual_pl_kind.currentData() or -1)
        except Exception:  # noqa: BLE001
            sign = -1
        amount = int(self._manual_pl_amount.value())
        try:
            cat = str(self._manual_pl_cat.currentData() or "purchase")
        except Exception:  # noqa: BLE001
            cat = "purchase"
        item = str(self._manual_pl_item.text() or "").strip()
        if not item:
            item = "Покупка" if sign < 0 else "Доход"
        fn = getattr(self._controller, "add_manual_plat", None)
        if callable(fn):
            try:
                fn(sign * amount, cat, item, "")
            except Exception:  # noqa: BLE001
                pass
        try:
            self._manual_pl_item.setText("")
        except Exception:  # noqa: BLE001
            pass
        self.refresh()
