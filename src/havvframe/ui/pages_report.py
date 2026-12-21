"""0.6.6: «Отчётность» — платиновые показатели (день / неделя / месяц) из LedgerX.

Данные — ``controller.platinum_report()`` → ``InventoryLedger.platinum_report()`` (таблица
``ledger_plat``: продажи WFM, кнопка «Продано» и авто-детект disappearance ордеров).
"""
from __future__ import annotations

import time
from typing import Any, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .pages_misc import _card, _section_title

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
            big = QLabel("0 пл.")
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
            big.setText(f"{sign}{_fmt_plat(earned)} пл.")
            big.setStyleSheet(
                f"color: {theme.GOLD_BRIGHT if earned > 0 else theme.TEXT_MUTED}; "
                "font-size: 24px; font-weight: 800; background: transparent;"
            )
            sub.setText(f"Потрачено: {_fmt_plat(spent)} пл. · операций: {cnt}")
            cats = p.get("categories") or {}
            parts: list[str] = []
            for ck in ("prime_junk", "trade"):
                if int(cats.get(ck) or 0):
                    parts.append(f"{_CATEGORY_RU[ck]} {_fmt_plat(cats[ck])}")
            for ck, v in cats.items():
                if ck not in ("prime_junk", "trade") and int(v or 0):
                    parts.append(f"{_CATEGORY_RU.get(str(ck), str(ck))} {_fmt_plat(v)}")
            if key != "today":
                try:
                    avg = earned / max(1, int(days))
                except Exception:  # noqa: BLE001
                    avg = 0.0
                parts.append(f"в среднем {avg:.1f} пл./день")
            extra.setText(" · ".join(parts) if parts else "пока тихо")

    def _fill_days(self, rep: dict[str, Any]) -> None:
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
            al = QLabel(f"{_fmt_plat(earned)} пл." if earned > 0 else "—")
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
        self._top_label.setText("\n".join(lines) or "— пока пусто")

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
        self._recent_label.setText("\n".join(lines) or "— пока пусто")
