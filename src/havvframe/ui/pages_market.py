"""Warframe.Market page (0.4.1): account sign-in + «Мои ордера» tab.

Sidebar entry right under the game profile chip.  The page hosts the account
block (e-mail + password sign-in / browser-JWT fallback / sign out) and a tab
bar: «Мои ордера» now + room for future tabs («Продажа», «Массовая продажа»).

0.4.1 is still read-only: only ``GET /v2/orders/my`` is called; no order is
created, changed or deleted here.
"""
from __future__ import annotations

import html
from typing import Any, Optional, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .icons import wfm_logo_pixmap

#: Warframe.Market order categories that belong to the «Прайм хлам» tab.
_PRIME_CATEGORIES = ("prime_blueprint", "prime_part")

#: Tabs of the page: «Мои ордера» now; future: продажа, массовая продажа, …
_MARKET_TABS: list[tuple[str, str]] = [("orders", "Мои ордера")]


def _card() -> QFrame:
    f = QFrame()
    f.setObjectName("card")
    return f


def _section_title(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("navSection")
    return lab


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
    """
    sells = [o for o in (orders or []) if isinstance(o, dict) and str(o.get("type") or "") == "sell"]
    if not sells:
        return (
            "<span style='color:#9aa3b2'>Своих ордеров на продажу нет. "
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
        bits = [f"<b style='color:#f0d79a'>{price} пл.</b>", f"×{qty} шт."]
        rank = o.get("rank")
        if rank is not None:
            bits.append(f"ранг {html.escape(str(rank))}")
        if o.get("visible") is False:
            bits.append("<span style='color:#8a94a6'>скрыт</span>")
        return "<div style='margin:4px 0'>" + name + " — " + " · ".join(bits) + "</div>"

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
            f"<div style='color:#9aa3b2;font-weight:700;margin-top:2px'>ПРАЙМ ХЛАМ — {len(prime)}</div>"
        )
        parts.extend(_row(o) for o in prime)
    if other:
        parts.append(
            f"<div style='color:#9aa3b2;font-weight:700;margin-top:10px'>ДРУГОЕ — {len(other)}</div>"
        )
        parts.extend(_row(o) for o in other)
    return "".join(parts)


# --------------------------------------------------------------------------- page
class MarketPage(QWidget):
    """Warframe.Market account page: sign-in block + tabs («Мои ордера», …)."""

    def __init__(self, controller: Any, window: Any = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._window = window
        self._tab = "orders"
        self._tab_buttons: dict[str, QPushButton] = {}
        self._panels: dict[str, QWidget] = {}
        self._build()
        self.refresh_account_ui()
        try:
            controller.account_changed.connect(self._on_account_changed)
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signal
            pass

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 18)
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        logo = QLabel()
        pm = wfm_logo_pixmap(34)
        if not pm.isNull():
            logo.setPixmap(pm)
        logo.setFixedWidth(54)
        logo.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        head.addWidget(logo)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("Warframe.Market")
        title.setObjectName("pageTitle")
        sub = QLabel(
            "Аккаунт и ордера · 0.4.1 — только чтение: ордера создаются на сайте Warframe.Market"
        )
        sub.setObjectName("pageSub")
        titles.addWidget(title)
        titles.addWidget(sub)
        head.addLayout(titles, 1)
        root.addLayout(head)

        # --- account card -----------------------------------------------------
        ca = _card()
        la = QVBoxLayout(ca)
        la.setContentsMargins(16, 12, 16, 12)
        la.setSpacing(8)
        la.addWidget(_section_title("АККАУНТ WARFRAME.MARKET"))
        self._status = QLabel("")
        self._status.setObjectName("field")
        self._status.setWordWrap(True)
        la.addWidget(self._status)

        self._login_row = QWidget()
        lr = QHBoxLayout(self._login_row)
        lr.setContentsMargins(0, 0, 0, 0)
        lr.setSpacing(6)
        self._email = QLineEdit()
        self._email.setPlaceholderText("email Warframe.Market")
        lr.addWidget(self._email, 1)
        self._password = QLineEdit()
        self._password.setPlaceholderText("пароль")
        self._password.setEchoMode(QLineEdit.EchoMode.Password)
        self._password.returnPressed.connect(self._login_clicked)
        lr.addWidget(self._password, 1)
        self._btn_login = QPushButton("Войти")
        self._btn_login.setObjectName("ghost")
        self._btn_login.clicked.connect(self._login_clicked)
        lr.addWidget(self._btn_login)
        la.addWidget(self._login_row)

        self._token_row = QWidget()
        tr = QHBoxLayout(self._token_row)
        tr.setContentsMargins(0, 0, 0, 0)
        tr.setSpacing(6)
        self._token_edit = QLineEdit()
        self._token_edit.setPlaceholderText(
            "…или вставь токен из браузера (cookie JWT на warframe.market)"
        )
        tr.addWidget(self._token_edit, 1)
        self._btn_token = QPushButton("Войти по токену")
        self._btn_token.setObjectName("ghost")
        self._btn_token.clicked.connect(self._token_clicked)
        tr.addWidget(self._btn_token)
        la.addWidget(self._token_row)

        self._logged_row = QWidget()
        lg = QHBoxLayout(self._logged_row)
        lg.setContentsMargins(0, 0, 0, 0)
        lg.setSpacing(6)
        self._btn_refresh = QPushButton("↻ Обновить ордера")
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.clicked.connect(self._refresh_clicked)
        lg.addWidget(self._btn_refresh)
        self._btn_logout = QPushButton("Выйти")
        self._btn_logout.setObjectName("ghost")
        self._btn_logout.clicked.connect(self._logout_clicked)
        lg.addWidget(self._btn_logout)
        lg.addStretch(1)
        la.addWidget(self._logged_row)

        hint = QLabel(
            "Пароль не сохраняется; токен лежит в защищённом хранилище Windows (DPAPI). "
            "Создавать ордера может только verified-аккаунт. "
            "Если аккаунт заведён через Steam/Discord/Google — сначала задай пароль в настройках WFM."
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        la.addWidget(hint)
        root.addWidget(ca)

        # --- tabs: «Мои ордера» now, future tabs are added to _MARKET_TABS ----
        tabs = QHBoxLayout()
        tabs.setSpacing(2)
        for key, label in _MARKET_TABS:
            b = QPushButton(label)
            b.setObjectName("tab")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("active", key == self._tab)
            b.clicked.connect(lambda _=False, k=key: self.set_tab(k))
            self._tab_buttons[key] = b
            tabs.addWidget(b)
        tabs.addStretch(1)
        soon = QLabel("Скоро здесь: продажа и массовая продажа")
        soon.setObjectName("hint")
        tabs.addWidget(soon)
        root.addLayout(tabs)

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {theme.BORDER_SOFT}; border: none;")
        root.addWidget(line)

        # --- orders panel -------------------------------------------------------
        orders_panel = QWidget()
        op = QVBoxLayout(orders_panel)
        op.setContentsMargins(0, 0, 0, 0)
        op.setSpacing(8)
        self._orders_summary = QLabel("")
        self._orders_summary.setObjectName("field")
        op.addWidget(self._orders_summary)
        self._orders_scroll = QScrollArea()
        self._orders_scroll.setWidgetResizable(True)
        self._orders_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._orders_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._orders_view = QLabel("")
        self._orders_view.setObjectName("ordersContent")
        self._orders_view.setTextFormat(Qt.TextFormat.RichText)
        self._orders_view.setWordWrap(True)
        self._orders_view.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._orders_view.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._orders_scroll.setWidget(self._orders_view)
        op.addWidget(self._orders_scroll, 1)
        self._panels["orders"] = orders_panel
        root.addWidget(orders_panel, 1)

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

    # ------------------------------------------------------------------ actions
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
        fn = getattr(self._controller, "refresh_my_orders", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        self._orders_summary.setText("Обновляю список ордеров…")

    # ------------------------------------------------------------------ state
    def _on_account_changed(self) -> None:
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
        for w in (self._login_row, self._token_row, self._logged_row):
            w.setVisible(False)
        if not available:
            self._status.setText("Аккаунт Warframe.Market недоступен в этой сборке.")
            self._render_orders({})
            return
        if logged:
            name = str(state.get("name") or "аккаунт")
            bits = [f"Вход выполнен: {name}"]
            if state.get("verified"):
                bits.append("verified")
            bits.append(f"моих sell-ордеров: {int(state.get('orders') or 0)}")
            self._status.setText(" · ".join(bits))
            self._logged_row.setVisible(True)
        else:
            self._status.setText(
                "Вход не выполнен. Войди по email и паролю или вставь токен из браузера."
            )
            self._login_row.setVisible(True)
            self._token_row.setVisible(True)
        self._render_orders(state)

    def _render_orders(self, state: dict[str, Any]) -> None:
        if not state.get("available", True):
            self._orders_summary.setText("")
            self._orders_view.setText(
                "<span style='color:#9aa3b2'>Модуль аккаунта не загрузился — см. лог приложения.</span>"
            )
            return
        if not state.get("logged_in"):
            self._orders_summary.setText("")
            self._orders_view.setText(
                "<span style='color:#9aa3b2'>Зайди в аккаунт Warframe.Market выше — здесь появятся "
                "твои sell-ордера.</span>"
            )
            return
        orders: list[dict[str, Any]] = []
        fn = getattr(self._controller, "my_sell_orders", None)
        if callable(fn):
            try:
                orders = list(fn() or [])
            except Exception:  # noqa: BLE001
                orders = []
        name = str(state.get("name") or "аккаунт")
        self._orders_summary.setText(
            f"Вошёл как {name} · sell-ордеров: {len(orders)} (только чтение)"
        )
        self._orders_view.setText(format_orders_html(orders, self._controller))
