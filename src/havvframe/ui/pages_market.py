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
from .item_icons import preferred_path as preferred_icon_path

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
        self._order_rows: list[Any] = []
        self._icon_labels: dict[str, list[Any]] = {}
        self._sell_dialog: Optional[Any] = None
        self._delete_armed: Optional[str] = None
        self._sold_armed: Optional[str] = None
        self._build()
        self.refresh_account_ui()
        try:
            controller.account_changed.connect(self._on_account_changed)
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signal
            pass
        icons = getattr(controller, "icons", None)
        if icons is not None:
            try:
                icons.icon_ready.connect(self._on_icon_ready)
            except Exception:  # noqa: BLE001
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
        # 0.4.9: the page subtitle is gone — the account card right below explains the rest.
        titles.addWidget(title)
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
        soon = QLabel("Скоро: массовая продажа")
        soon.setObjectName("hint")
        tabs.addWidget(soon)
        root.addLayout(tabs)

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {theme.BORDER_SOFT}; border: none;")
        root.addWidget(line)

        # --- orders panel (0.4.4: structured rows + per-order actions) ----------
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
        self._orders_body = QWidget()
        self._orders_body.setObjectName("ordersBody")
        self._orders_layout = QVBoxLayout(self._orders_body)
        self._orders_layout.setContentsMargins(0, 2, 4, 2)
        self._orders_layout.setSpacing(6)
        self._orders_scroll.setWidget(self._orders_body)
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
        """0.4.4: rebuild the «Мои ордера» list — grouped rows with per-order actions."""
        self._clear_orders_list()
        if not state.get("available", True):
            self._orders_summary.setText("")
            self._orders_placeholder("Модуль аккаунта не загрузился — см. лог приложения.")
            self._orders_layout.addStretch(1)
            return
        if not state.get("logged_in"):
            self._orders_summary.setText("")
            self._orders_placeholder(
                "Зайди в аккаунт Warframe.Market выше — здесь появятся твои sell-ордера."
            )
            self._orders_layout.addStretch(1)
            return
        orders: list[dict[str, Any]] = []
        fn = getattr(self._controller, "my_sell_orders", None)
        if callable(fn):
            try:
                orders = list(fn() or [])
            except Exception:  # noqa: BLE001
                orders = []
        name = str(state.get("name") or "аккаунт")
        hidden_n = sum(1 for o in orders if isinstance(o, dict) and o.get("visible") is False)
        bits = [f"Вошёл как {name}", f"sell-ордеров: {len(orders)}"]
        if orders:
            bits.append(f"видимых: {len(orders) - hidden_n} · скрытых: {hidden_n}")
        self._orders_summary.setText(" · ".join(bits))

        if not orders:
            self._orders_placeholder(
                "Своих ордеров на продажу пока нет.\n"
                "Выставь что-нибудь из «Прайм хлама» кнопкой «Продать» — ордер появится здесь."
            )
            btn = QPushButton("Открыть «Прайм хлам»")
            btn.setObjectName("ghost")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(self._open_prime_tab)
            self._orders_layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignLeft)
            self._orders_layout.addStretch(1)
            return

        prime = [o for o in orders if self._order_is_prime(o)]
        other = [o for o in orders if o not in prime]
        for title, group in (("ПРАЙМ ХЛАМ", prime), ("ДРУГОЕ", other)):
            if not group:
                continue
            head = QLabel(f"{title} — {len(group)}")
            head.setObjectName("navSection")
            head.setContentsMargins(0, 8 if title == "ДРУГОЕ" else 0, 0, 0)
            self._orders_layout.addWidget(head)
            for o in group:
                self._orders_layout.addWidget(self._make_order_row(o))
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
        self._delete_armed = None
        self._sold_armed = None
        while self._orders_layout.count():
            item = self._orders_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                try:
                    w.deleteLater()
                except Exception:  # noqa: BLE001
                    pass

    def _orders_placeholder(self, text: str) -> None:
        lab = QLabel(text)
        lab.setWordWrap(True)
        lab.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 12.5px; padding: 10px 2px;")
        lab.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._orders_layout.addWidget(lab)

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
            lab.setPixmap(
                pm.scaled(
                    36,
                    36,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            lab.setStyleSheet("background: transparent; border: none;")
        except Exception:  # noqa: BLE001
            pass

    def _make_order_icon(self, item_id: str) -> QLabel:
        from .item_icons import key_for as icon_key_for

        lab = QLabel("◇")
        lab.setFixedSize(42, 42)
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lab.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; background: {theme.BG_PANEL}; border-radius: 9px; border: none;"
        )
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

    def _make_order_row(self, order: dict[str, Any]) -> QFrame:
        item_id = str(order.get("itemId") or order.get("item_id") or "")
        info = _order_item_info(self._controller, item_id)
        name = str(info.get("ru_name") or item_id or "—")
        hidden = order.get("visible") is False
        try:
            price = int(order.get("platinum") or 0)
        except (TypeError, ValueError):
            price = 0
        try:
            qty = int(order.get("quantity") or 0)
        except (TypeError, ValueError):
            qty = 0
        row = QFrame()
        row.setObjectName("orderRow")
        row.setProperty("state", "hidden" if hidden else "visible")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(10)
        lay.addWidget(self._make_order_icon(item_id))

        texts = QVBoxLayout()
        texts.setSpacing(2)
        name_lbl = QLabel(name)
        name_lbl.setWordWrap(True)
        name_lbl.setStyleSheet(
            f"color: {theme.TEXT if not hidden else theme.TEXT_DIM}; font-size: 13px; "
            "font-weight: 700; background: transparent;"
        )
        texts.addWidget(name_lbl)
        line = QHBoxLayout()
        line.setSpacing(6)
        price_lbl = QLabel(f"{price} пл.")
        price_lbl.setStyleSheet(
            f"color: {theme.GOLD_BRIGHT if not hidden else theme.TEXT_DIM}; font-size: 12.5px; "
            "font-weight: 700; background: transparent;"
        )
        line.addWidget(price_lbl)
        qty_lbl = QLabel(f"×{qty} шт.")
        qty_lbl.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 11.5px; background: transparent;")
        line.addWidget(qty_lbl)
        rank = order.get("rank")
        if rank is not None:
            rl = QLabel(f"ранг {rank}")
            rl.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 11.5px; background: transparent;")
            line.addWidget(rl)
        state_lbl = QLabel("скрыт" if hidden else "видимый")
        state_lbl.setStyleSheet(
            f"color: {theme.TEXT_MUTED if hidden else theme.GREEN}; font-size: 11px; "
            "font-weight: 600; background: transparent;"
        )
        line.addWidget(state_lbl)
        line.addStretch(1)
        texts.addLayout(line)
        lay.addLayout(texts, 1)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        btn_edit = QPushButton("Изменить")
        btn_edit.setObjectName("orderBtn")
        btn_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_edit.setToolTip("Изменить цену / количество / видимость ордера")
        btn_edit.clicked.connect(
            lambda _=False, iid=item_id, nm=name: self._edit_order(iid, nm)
        )
        btns.addWidget(btn_edit)
        btn_vis = QPushButton("Показать" if hidden else "Скрыть")
        btn_vis.setObjectName("orderBtn")
        btn_vis.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_vis.setToolTip(
            "Показать ордер в списке Warframe.Market"
            if hidden
            else "Скрыть ордер с Warframe.Market (останется в «Моих ордерах»)"
        )
        btn_vis.clicked.connect(lambda _=False, o=order: self._toggle_order_visible(o))
        btns.addWidget(btn_vis)
        # 0.6.5: «Продано» — списать предмет из LedgerX, записать платину и снять ордер на WFM.
        btn_sold = QPushButton("Продано")
        btn_sold.setObjectName("orderBtn")
        btn_sold.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_sold.setToolTip(
            "Продано: списать предмет из LedgerX, записать платину и снять ордер с Warframe.Market "
            "(в два клика)"
        )
        btn_sold.clicked.connect(lambda _=False, o=order, b=btn_sold: self._mark_order_sold(o, b))
        btns.addWidget(btn_sold)
        # 0.6.5: «Отменить» — снять ордер без продажи (раньше называлась «Снять»).
        btn_del = QPushButton("Отменить")
        btn_del.setObjectName("orderBtn")
        btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_del.setToolTip("Отменить ордер без продажи — удалить с Warframe.Market (в два клика)")
        btn_del.clicked.connect(lambda _=False, o=order, b=btn_del: self._delete_order(o, b))
        btns.addWidget(btn_del)
        lay.addLayout(btns)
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

    def _edit_order(self, item_id: str, name: str) -> None:
        try:
            from .sell_dialog import SellDialog

            dlg = SellDialog(
                self._controller,
                {"id": item_id, "ru_name": name},
                price=None,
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
        self._orders_summary.setText("Показываю ордер…" if target else "Скрываю ордер…")
        try:
            fn(oid, visible=bool(target))
        except Exception:  # noqa: BLE001
            pass

    def _delete_order(self, order: dict[str, Any], btn: Optional[Any] = None) -> None:
        oid = str(order.get("id") or "")
        if not oid:
            return
        if self._delete_armed != oid:
            self._delete_armed = oid  # first click only arms the confirmation
            if btn is not None:
                try:
                    btn.setText("Точно отменить?")
                except Exception:  # noqa: BLE001
                    pass
            return
        self._delete_armed = None
        fn = getattr(self._controller, "market_delete_order", None)
        if callable(fn):
            self._orders_summary.setText("Отменяю ордер…")
            try:
                fn(oid)
            except Exception:  # noqa: BLE001
                pass

    def _mark_order_sold(self, order: dict[str, Any], btn: Optional[Any] = None) -> None:
        """0.6.5: «Продано» (в два клика) — market_mark_sold: −предмет, +платина, снять ордер."""
        oid = str(order.get("id") or "")
        if not oid:
            return
        if self._sold_armed != oid:
            self._sold_armed = oid
            if btn is not None:
                try:
                    btn.setText("Точно продано?")
                except Exception:  # noqa: BLE001
                    pass
            return
        self._sold_armed = None
        fn = getattr(self._controller, "market_mark_sold", None)
        if callable(fn):
            self._orders_summary.setText("Записываю продажу…")
            try:
                fn(oid)
            except Exception:  # noqa: BLE001
                pass
