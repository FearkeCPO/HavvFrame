"""HavvFrame main window (0.3.0 user UI).

AlecaFrame-like layout: a left sidebar (user chip + section nav + launch
button + settings/about), a stacked content area with Inventory / Relics /
Warframe.Market / Settings / About pages, a profile popover (Platinum / Credits / Ducats / Endo)
and the old status window kept as the developer Admin panel
(Ctrl+Shift+A or Settings -> «Админ-панель (для разработки)»).
"""
from __future__ import annotations

import sys
import time
from typing import Any, Optional

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from . import theme
from .icons import make_app_icon
from .pages_inventory import InventoryPage
from .pages_market import MarketPage
from .pages_misc import AboutPage, ProfilePopup, SettingsPage
from .pages_relics import RelicsPage
from .pages_report import ReportPage
from .theme import QSS, fmt_compact
from .widgets import UserChip

_NAV = [
    ("inventory", "Инвентарь"),
    ("relics", "Реликвии"),
]


class MainWindow(QWidget):
    selfcheck_requested = Signal()

    def __init__(self, controller: Any) -> None:
        super().__init__()
        theme.load_fonts()  # 0.7.0: Golos Text (UI) + Cormorant SC (wordmark)
        self._controller = controller
        self._tray: Optional[Any] = None
        self._tray_notified = False
        self._notice_until = 0.0
        self._notice_is_error = False
        # 0.6.0: баннер «AlecaFrame не отвечает → перейти на LedgerX»
        self._aleca_banner_dismissed = False
        self._admin_window: Optional[Any] = None
        self._profile_popup: Optional[ProfilePopup] = None
        self._selfcheck_dialog: Optional[Any] = None
        self._about_dialog: Optional[Any] = None
        self._current = "inventory"
        self._nav_buttons: dict[str, QPushButton] = {}

        self.setWindowTitle("HavvFrame")
        self.setWindowIcon(make_app_icon(64))
        self.resize(1200, 780)
        self.setMinimumSize(1000, 660)
        self.setStyleSheet(QSS)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_sidebar())

        self._stack = QStackedWidget()
        self._stack.setObjectName("root")
        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        self._aleca_banner = self._build_aleca_banner()
        self._aleca_banner.setVisible(False)
        content.addWidget(self._aleca_banner)
        content.addWidget(self._stack, 1)
        root.addLayout(content, 1)

        self._inventory_page = InventoryPage(controller)
        self._relics_page = RelicsPage(controller)
        self._settings_page = SettingsPage(controller, self)
        self._about_page = AboutPage(controller, self)
        self._market_page = MarketPage(controller, self)
        self._report_page = ReportPage(controller, self)
        self._pages: dict[str, QWidget] = {
            "inventory": self._inventory_page,
            "relics": self._relics_page,
            "market": self._market_page,
            "report": self._report_page,
            "settings": self._settings_page,
            "about": self._about_page,
        }
        for page in self._pages.values():
            self._stack.addWidget(page)
        self._stack.setCurrentWidget(self._inventory_page)
        try:
            self._inventory_page.my_orders_requested.connect(self.open_my_orders)
        except Exception:  # noqa: BLE001 - older/fake pages may not have the signal
            pass

        # Player avatar (Warframe glyph) — official DE Public Export, cached, best effort.
        self._avatar_loader: Optional[Any] = None
        self._avatar_requested: Optional[str] = None
        try:
            from ..core.paths import app_data_dir
            from .avatar import AvatarLoader

            self._avatar_loader = AvatarLoader(app_data_dir() / "avatar")
            self._avatar_loader.avatar_ready.connect(self._on_avatar_ready)
        except Exception:
            self._avatar_loader = None

        self._shortcut = QShortcut(QKeySequence("Ctrl+Shift+A"), self)
        self._shortcut.activated.connect(self.open_admin_panel)

        # --- controller signals ---------------------------------------------
        try:
            controller.status_changed.connect(self._schedule_refresh)
        except Exception:
            pass
        try:
            sig = getattr(controller, "inventory_changed", None)
            if sig is not None:
                sig.connect(self._on_inventory_changed)
        except Exception:
            pass
        try:
            controller.notice.connect(self._on_notice)
            controller.error.connect(self._on_error)
        except Exception:
            pass
        try:
            sig = getattr(controller, "account_changed", None)
            if sig is not None:
                sig.connect(self._on_account_changed)
        except Exception:
            pass

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(1000)
        self._refresh_timer.timeout.connect(self._refresh_status)
        self._refresh_timer.start()
        self._refresh_status()
        self._sync_account_ui()
        # 0.7.0: приветствие/быстрый старт — один раз (после того как окно показано)
        QTimer.singleShot(600, self._maybe_show_welcome)

    def _maybe_show_welcome(self) -> None:
        """0.7.0: первый запуск — «3 шага до HUD» (только для настоящего контроллера)."""
        try:
            cfg = getattr(self._controller, "config", None)
            if bool(getattr(cfg, "welcome_seen", True)):
                return
            mark = getattr(self._controller, "mark_welcome_seen", None)
            if not callable(mark):
                return
            from .welcome_dialog import WelcomeDialog

            dlg = WelcomeDialog(self._controller, window=self)
            self._welcome_dialog = dlg
            dlg.finished.connect(lambda _r=0: mark())
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ sidebar
    def _build_sidebar(self) -> QWidget:
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QFrame

        from .icons import nav_icon

        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(232)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(14, 16, 14, 14)
        lay.setSpacing(8)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        icon = QLabel()
        icon.setPixmap(make_app_icon(36).pixmap(36, 36))
        brand.addWidget(icon)
        bt = QVBoxLayout()
        bt.setSpacing(0)
        bname = QLabel("HavvFrame")
        bname.setObjectName("brand")
        bsub = QLabel(f"v{__version__} · Warframe-компаньон")
        bsub.setObjectName("brandSub")
        bt.addWidget(bname)
        bt.addWidget(bsub)
        brand.addLayout(bt)
        brand.addStretch(1)
        lay.addLayout(brand)
        lay.addSpacing(6)

        self._user_chip = UserChip()
        self._user_chip.clicked.connect(self._show_profile)
        lay.addWidget(self._user_chip)
        lay.addSpacing(10)

        self._nav_icons: dict[str, dict[str, QIcon]] = {}
        self._nav_kinds = {
            "inventory": "inventory",
            "relics": "relics",
            "report": "report",
            "settings": "settings",
            "about": "about",
        }

        def _nav_button(key: str, label: str) -> QPushButton:
            b = QPushButton(label)
            b.setObjectName("nav")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setIconSize(QSize(18, 18))
            kind = self._nav_kinds.get(key, "inventory")
            self._nav_icons[key] = {
                "dim": QIcon(nav_icon(kind, theme.TEXT_DIM)),
                "active": QIcon(nav_icon(kind, theme.GOLD_BRIGHT)),
            }
            b.setIcon(self._nav_icons[key]["active" if key == self._current else "dim"])
            b.setProperty("active", key == self._current)
            b.clicked.connect(lambda _=False, k=key: self.show_page(k))
            self._nav_buttons[key] = b
            return b

        # 0.4.2: classified sidebar — sections with headers, and the Market gets its
        # own boxed «window» (MarketNavCard, like the profile chip) instead of a nav
        # row whose wide logo icon shifted the text to the right.
        from .widgets import MarketNavCard

        sec_m = QLabel("ТОРГОВЛЯ")
        sec_m.setObjectName("navSection")
        sec_m.setContentsMargins(16, 0, 0, 0)
        lay.addWidget(sec_m)
        self._market_card = MarketNavCard()
        self._market_card.clicked.connect(lambda: self.show_page("market"))
        lay.addWidget(self._market_card)
        # 0.6.6: «Отчётность» — платиновые показатели (день / неделя / месяц).
        lay.addWidget(_nav_button("report", "Платина"))
        lay.addSpacing(6)

        sec = QLabel("КОЛЛЕКЦИЯ")
        sec.setObjectName("navSection")
        sec.setContentsMargins(16, 0, 0, 0)
        lay.addWidget(sec)

        for key, label in _NAV:
            lay.addWidget(_nav_button(key, label))

        lay.addStretch(1)

        self._notice_label = QLabel("")
        self._notice_label.setObjectName("notice")
        self._notice_label.setWordWrap(True)
        self._notice_label.setContentsMargins(16, 0, 0, 0)
        lay.addWidget(self._notice_label)

        # launch button (prominent)
        self._btn_launch = QPushButton("▶  Запустить Warframe")
        self._btn_launch.setObjectName("primary")
        self._btn_launch.setCursor(Qt.CursorShape.PointingHandCursor)
        try:
            self._btn_launch.clicked.connect(self._controller.launch_game)
        except Exception:
            pass
        lay.addWidget(self._btn_launch)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {theme.BORDER_SOFT}; border: none;")
        lay.addWidget(sep)
        sec_s = QLabel("СИСТЕМА")
        sec_s.setObjectName("navSection")
        sec_s.setContentsMargins(16, 0, 0, 0)
        lay.addWidget(sec_s)
        for key, label in (("settings", "Настройки"), ("about", "О программе")):
            lay.addWidget(_nav_button(key, label))
        return side

    def _apply_nav_state(self, key: str) -> None:
        for k, b in self._nav_buttons.items():
            b.setProperty("active", k == key)
            icons = getattr(self, "_nav_icons", {}).get(k)
            if icons:
                b.setIcon(icons["active" if k == key else "dim"])
            b.style().unpolish(b)
            b.style().polish(b)
        card = getattr(self, "_market_card", None)
        if card is not None:
            card.setProperty("active", key == "market")
            card.style().unpolish(card)
            card.style().polish(card)

    # ------------------------------------------------------------------ Warframe.Market account (0.4.0)
    def _account_state(self) -> dict[str, Any]:
        fn = getattr(self._controller, "market_account_status", None)
        if callable(fn):
            try:
                return dict(fn() or {})
            except Exception:  # noqa: BLE001
                return {}
        return {}

    def _on_account_changed(self) -> None:
        self._sync_account_ui()

    def _sync_account_ui(self) -> None:
        state = self._account_state()
        try:
            self._market_page.refresh_account_ui()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._inventory_page.sync_account(state)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._market_card.set_account_state(
                bool(state.get("logged_in")),
                str(state.get("name") or ""),
                int(state.get("orders") or 0),
            )
        except Exception:  # noqa: BLE001
            pass

    def open_my_orders(self) -> Any:
        """0.4.1: open the Warframe.Market page on its «Мои ордера» tab."""
        self.show_page("market")
        page = getattr(self, "_market_page", None)
        if page is not None:
            try:
                page.set_tab("orders")
            except Exception:  # noqa: BLE001
                pass
        return page

    # ------------------------------------------------------------------ navigation
    def show_page(self, key: str) -> None:
        if key not in self._pages or key == self._current:
            return
        self._current = key
        self._stack.setCurrentWidget(self._pages[key])
        self._apply_nav_state(key)
        widget = self._pages[key]
        sync_size = getattr(widget, "sync_size", None)
        if callable(sync_size):
            try:
                sync_size()
            except Exception:
                pass
        if key == "inventory":
            if getattr(widget, "_stale", True):
                try:
                    widget.reload()
                except Exception:
                    pass
        elif key == "relics":
            if getattr(widget, "_stale", True):
                try:
                    widget.reload()
                except Exception:
                    pass
        elif key in ("market", "report"):
            on_show = getattr(widget, "on_show", None)
            if callable(on_show):
                try:
                    on_show()
                except Exception:
                    pass
        elif key == "settings":
            try:
                widget.sync_from_config()
            except Exception:
                pass
        # If the window was resized while this page was hidden, the responsive
        # column count may be stale (ui-review-032) — re-evaluate it on show.
        on_resize = getattr(widget, "_on_view_resize", None)
        if callable(on_resize):
            try:
                on_resize()
            except Exception:
                pass
        self._fade_in(widget)

    def _fade_in(self, widget: QWidget) -> None:
        """Light 160 ms fade on page switch (no heavy effects)."""
        try:
            from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QPropertyAnimation
            from PySide6.QtWidgets import QGraphicsOpacityEffect

            eff = QGraphicsOpacityEffect(widget)
            widget.setGraphicsEffect(eff)
            anim = QPropertyAnimation(eff, b"opacity", self)
            anim.setDuration(160)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)

            def _done(w: QWidget = widget) -> None:
                try:
                    w.setGraphicsEffect(None)
                except Exception:
                    pass

            anim.finished.connect(_done)
            anim.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
        except Exception:
            pass

    # ------------------------------------------------------------------ profile popup
    def _show_profile(self) -> None:
        try:
            if self._profile_popup is None:
                self._profile_popup = ProfilePopup(self, self._controller)
            self._profile_popup.refresh()
            pos = self._user_chip.mapToGlobal(QPoint(-4, self._user_chip.height() + 6))
            self._profile_popup.move(pos)
            self._profile_popup.show()
        except Exception:
            pass

    # ------------------------------------------------------------------ status / notices
    def _schedule_refresh(self) -> None:
        QTimer.singleShot(0, self._refresh_status)

    # ------------------------------------------------------------------ 0.6.0 LedgerX banner
    def _build_aleca_banner(self) -> Any:
        from PySide6.QtWidgets import QFrame

        b = QFrame()
        b.setObjectName("alecaBanner")
        b.setStyleSheet(
            f"QFrame#alecaBanner {{ background: {theme.BG_ACTIVE}; border: none;"
            f" border-bottom: 1px solid {theme.BORDER}; }}"
        )
        lay = QHBoxLayout(b)
        lay.setContentsMargins(28, 8, 28, 8)
        lay.setSpacing(10)
        self._aleca_banner_label = QLabel("")
        self._aleca_banner_label.setWordWrap(True)
        self._aleca_banner_label.setStyleSheet(f"color: {theme.TEXT}; font-size: 12px;")
        lay.addWidget(self._aleca_banner_label, 1)
        self._btn_aleca_banner_switch = QPushButton("Перейти на LedgerX")
        self._btn_aleca_banner_switch.setObjectName("primary")
        self._btn_aleca_banner_switch.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_aleca_banner_switch.clicked.connect(self._on_aleca_banner_switch)
        lay.addWidget(self._btn_aleca_banner_switch)
        self._btn_aleca_banner_later = QPushButton("Позже")
        self._btn_aleca_banner_later.setObjectName("ghost")
        self._btn_aleca_banner_later.clicked.connect(self._on_aleca_banner_dismiss)
        lay.addWidget(self._btn_aleca_banner_later)
        return b

    def _on_aleca_banner_switch(self) -> None:
        fn = getattr(self._controller, "set_inventory_mode", None)
        if callable(fn):
            try:
                fn("ledgerx")
            except Exception:  # noqa: BLE001
                pass
        self._aleca_banner_dismissed = True
        self._aleca_banner.setVisible(False)
        try:
            self._schedule_refresh()
        except Exception:  # noqa: BLE001
            pass

    def _on_aleca_banner_dismiss(self) -> None:
        self._aleca_banner_dismissed = True
        self._aleca_banner.setVisible(False)

    def _sync_aleca_banner(self) -> None:
        """0.6.0: если AlecaFrame «мертва», предложить перейти на LedgerX."""
        try:
            fn = getattr(self._controller, "inventory_health", None)
            health = dict(fn() or {}) if callable(fn) else {}
        except Exception:  # noqa: BLE001
            health = {}
        fb = bool(health.get("fallback"))
        if not fb or self._aleca_banner_dismissed:
            self._aleca_banner.setVisible(False)
            return
        msg = str((health.get("alecaframe") or {}).get("message") or "AlecaFrame не отвечает")
        items = int((health.get("ledger") or {}).get("items") or 0)
        self._aleca_banner_label.setText(
            f"AlecaFrame не отвечает ({msg}). LedgerX знает {items} позиций — перейти на собственный учёт инвентаря?"
        )
        self._aleca_banner.setVisible(True)

    def _refresh_status(self) -> None:
        if time.monotonic() > self._notice_until and self._notice_label.text():
            self._notice_label.setText("")
        try:
            self._sync_aleca_banner()
        except Exception:  # noqa: BLE001
            pass
        try:
            st = self._controller.status()
        except Exception:
            st = {}
        inv = st.get("inventory") or {}
        try:
            from .data import player_name

            nick = player_name() or "Игрок"
        except Exception:
            nick = "Игрок"
        lvl = inv.get("player_level")
        loaded = bool(inv.get("loaded"))
        sub = (f"{fmt_compact(inv.get('credits'))} кр.") if loaded else "нет данных"
        try:
            self._user_chip.set_player(nick, lvl if lvl else None, sub, online=loaded)
        except Exception:
            pass
        av = inv.get("avatar_id")
        if av and self._avatar_loader is not None and av != self._avatar_requested:
            self._avatar_requested = str(av)
            try:
                self._avatar_loader.request(av)
            except Exception:
                pass
        if self._current == "settings":
            try:
                self._settings_page.sync_from_config()
            except Exception:
                pass

    def _on_avatar_ready(self, path: str) -> None:
        try:
            pm = QPixmap(str(path))
            if not pm.isNull():
                self._user_chip.set_avatar_pixmap(pm)
        except Exception:
            pass

    def _on_inventory_changed(self, *_args: Any) -> None:
        def _apply() -> None:
            # Only the page the user is looking at is rebuilt now; hidden pages
            # reload lazily in show_page() (0.3.1: reloading the hidden RelicsPage
            # cost ~0.9 s of UI thread + 300-item prefetch on every inventory sync).
            for p in (self._inventory_page, self._relics_page):
                p._stale = True
            page = self._pages.get(self._current)
            reload_fn = getattr(page, "reload", None)
            if callable(reload_fn):
                try:
                    reload_fn()
                except Exception:
                    pass
            self._refresh_status()

        QTimer.singleShot(0, _apply)

    def _on_notice(self, text: str) -> None:
        # 0.5.0: «Настройки → Оповещения» can turn informational notices off.
        # Errors (_on_error) are always shown.
        try:
            cfg = getattr(self._controller, "config", None)
            if not bool(getattr(cfg, "notifications_enabled", True)):
                return
        except Exception:  # noqa: BLE001
            pass
        self._notice_is_error = False
        self._show_notice(text)

    def _on_error(self, text: str) -> None:
        self._notice_is_error = True
        self._show_notice(text)

    def _show_notice(self, text: str) -> None:
        self._notice_label.setObjectName("error" if self._notice_is_error else "notice")
        self._notice_label.style().unpolish(self._notice_label)
        self._notice_label.style().polish(self._notice_label)
        self._notice_label.setText(text)
        self._notice_until = time.monotonic() + (12.0 if self._notice_is_error else 6.0)

    # ------------------------------------------------------------------ tray hooks
    def set_tray(self, tray: Any) -> None:
        self._tray = tray

    def show_and_raise(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        try:
            if sys.platform == "win32":
                import ctypes

                hwnd = int(self.winId())
                if hwnd:
                    ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self._tray is not None and self._tray.isVisible():
            event.ignore()
            self.hide()
            if not self._tray_notified:
                self._tray_notified = True
                try:
                    self._tray.showMessage(
                        "HavvFrame",
                        "Приложение работает в фоне: оверлей и инвентарь активны.",
                        make_app_icon(64),
                        2500,
                    )
                except Exception:
                    pass
        else:
            event.accept()
            from PySide6.QtWidgets import QApplication

            QApplication.quit()

    # ------------------------------------------------------------------ dialogs / admin
    def open_selfcheck_dialog(self) -> Any:
        dialog = self._settings_page.open_selfcheck_dialog()
        self._selfcheck_dialog = dialog
        return dialog

    def open_about_dialog(self) -> Any:
        self.show_page("about")
        self.show_and_raise()
        return None

    def open_admin_panel(self) -> Any:
        """Open the legacy admin (developer) window — Ctrl+Shift+A / Settings."""
        from .admin_window import AdminWindow

        if self._admin_window is None:
            self._admin_window = AdminWindow(self._controller, quits_app=False)
            try:
                if self._tray is not None:
                    self._admin_window.set_tray(self._tray)
            except Exception:
                pass
        self._admin_window.show()
        self._admin_window.raise_()
        self._admin_window.activateWindow()
        return self._admin_window
