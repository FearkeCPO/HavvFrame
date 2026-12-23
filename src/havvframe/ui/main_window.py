"""HavvFrame main window — 0.8.0 Warframe UI shell.

Layout after ANALYSIS §5.0 / §4.5: a solid ``BG_SIDEBAR`` left rail (Forum
wordmark + flat geometric mark, ``#userChip`` profile card, ``#marketCard``,
CAPS section headers, CAPS ``#nav`` rows with a 2 px gold active bar, a large
faint watermark in the empty stretch area, a demoted secondary launch button
with a gold play glyph and the Settings / About rows pinned at the bottom), and
a stacked content area with
Inventory / Relics / Warframe.Market / Settings / About pages.  The profile
popover (Platinum / Credits / Ducats / Endo) opens from the user chip, and the
old status window is kept as the developer Admin panel (Ctrl+Shift+A or
Settings -> «Админ-панель (для разработки)»).

Round 2 (CRITIQUE_design_round1 §4 W9 / §3 Б1): the launch button is no longer
``#primary[cta=true]`` — a gold-framed rail CTA competed with each page's own
primary («ДОБАВИТЬ ОПЕРАЦИЮ», «ПРОДАТЬ»).  It is now a secondary button
(BG_CARD + 1 px BORDER, gold label, hover = gold frame/text, h40).  The empty
rail stretch carries ``icons.make_watermark_pixmap`` at 7 % opacity, painted
behind the layout (mouse-transparent, takes the old stretch slot).

The brief in theme.py: QSS has no ``text-transform``, so the sidebar's CAPS
labels are displayed with ``QFont.setCapitalization(AllUppercase)``.  The
stored ``.text()`` stays Title-case on purpose: automation/tests that read
``_nav_buttons[key].text()`` keep working, while the pixels are CAPS.  For the
same reason the launch CTA keeps the 0.7.x «▶  Запустить Warframe» text (test
hook ``startswith("▶")``); it renders as a small gold triangle in Exo 2.
"""
from __future__ import annotations

import sys
import time
from typing import Any, Optional

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from . import theme
from .icons import make_app_icon, nav_icon, wfm_logo_pixmap
from .pages_inventory import InventoryPage
from .pages_market import MarketPage
from .pages_misc import AboutPage, ProfilePopup, SettingsPage
from .pages_relics import RelicsPage
from .pages_report import ReportPage
from .theme import QSS, fmt_compact, fmt_int
from .widgets import MarketNavCard, UserChip

_NAV = [
    ("inventory", "Инвентарь"),
    ("relics", "Реликвии"),
]


def _plural_ru(n: int, one: str, few: str, many: str) -> str:
    """Russian plural form for a count: 1 предмет / 42 предмета / 1 913 предметов."""
    try:
        n = abs(int(n))
    except (TypeError, ValueError):
        return many
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


class _SidebarWatermark(QWidget):
    """0.8.0 round 2 (CRITIQUE §3 Б1): large faint geometric mark in the empty rail.

    A paint-only widget that *is* the old ``addStretch(1)`` slot: it consumes the
    free space between the navigation and the pinned bottom, so it neither moves
    nor overlaps any widget.  It is mouse-transparent and takes no focus; the
    pixmap comes from ``icons.make_watermark_pixmap(size, opacity=0.07)`` and is
    cached per size.  If ``icons.py`` has not got the watermark yet, the flat app
    mark is drawn at 7 % as a graceful fallback.
    """

    OPACITY = 0.07
    MAX_SIZE = 160

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("sidebarWatermark")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(0)
        self._cache: dict[int, QPixmap] = {}

    @classmethod
    def _build_pixmap(cls, size: int) -> QPixmap:
        try:
            from .icons import make_watermark_pixmap  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - icons.py may not ship it yet
            make_watermark_pixmap = None
        if callable(make_watermark_pixmap):
            # accept both (size, opacity=...) and (size, opacity) signatures
            for args, kwargs in (
                ((size,), {"opacity": cls.OPACITY}),
                ((size, cls.OPACITY), {}),
                ((size,), {}),
            ):
                try:
                    pm = make_watermark_pixmap(*args, **kwargs)
                    if pm is not None and not pm.isNull():
                        return pm
                except Exception:  # noqa: BLE001
                    continue
        # Fallback: the flat geometric app mark at 7 % opacity (until icons.py lands).
        try:
            src = make_app_icon(max(48, size)).pixmap(size, size)
            pm = QPixmap(src.size())
            pm.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pm)
            painter.setOpacity(cls.OPACITY)
            painter.drawPixmap(0, 0, src)
            painter.end()
            return pm
        except Exception:  # noqa: BLE001
            return QPixmap()

    def _pixmap_for(self, size: int) -> QPixmap:
        pm = self._cache.get(size)
        if pm is None:
            pm = self._build_pixmap(size)
            if not pm.isNull() and max(pm.width(), pm.height()) > size:
                pm = pm.scaled(
                    size,
                    size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            self._cache[size] = pm
        return pm

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        try:
            w, h = self.width(), self.height()
            if w < 32 or h < 40:
                return
            # 1200×780: stretch area ≈ 180 px → full 160 px mark; at the 1000×660
            # minimum it scales down to fit instead of pushing/eliding rail rows.
            size = min(self.MAX_SIZE, max(80, h - 14))
            pm = self._pixmap_for(size)
            if pm.isNull():
                return
            painter = QPainter(self)
            painter.drawPixmap((w - pm.width()) // 2, (h - pm.height()) // 2, pm)
            painter.end()
        except Exception:  # noqa: BLE001 - decoration must never break painting
            pass


class MainWindow(QWidget):
    selfcheck_requested = Signal()

    def __init__(self, controller: Any) -> None:
        super().__init__()
        theme.load_fonts()  # 0.8.0: Fira Sans (body) + Exo 2 (CAPS) + Forum (display/wordmark)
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
        self._money_sig: Any = None
        try:
            controller.status_changed.connect(self._schedule_refresh)
        except Exception:
            pass
        try:
            # 0.9.x: live money views refresh on an actual controller status change
            # only — never from the 1 Hz _refresh_timer tick (a full platinum report
            # rescans ledger_plat/ledger_balance and redraws the chart).
            controller.status_changed.connect(self._on_money_changed)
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
            # 0.8.1: the welcome is frameless and its steps no longer close it —
            # only «НАЧАТЬ» calls accept().  Mark onboarding as seen on accepted
            # only, so Esc / Alt+F4 without «Начать» does not hide it forever.
            # (WelcomeDialog is modal already; self._welcome_dialog keeps dlg alive
            # until it is closed, so the accepted signal is delivered.)
            dlg.accepted.connect(lambda: mark())
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ sidebar
    def _caps_font(self, widget: Any) -> None:
        """Render ``widget``'s label in CAPS visually without changing ``.text()``.

        0.8.0: QSS has no ``text-transform``; ``QFont.setCapitalization`` is the
        mechanism theme.py points to.  The stored text stays Title-case so the
        automation hooks (``_nav_buttons[key].text()``, ``_btn_launch.text()``)
        keep their 0.7.x values while the sidebar reads in CAPS.
        """
        try:
            font = widget.font()
            font.setCapitalization(QFont.Capitalization.AllUppercase)
            widget.setFont(font)
        except Exception:  # noqa: BLE001 - never let a font quirk break the shell
            pass

    def _section_header(self, title: str) -> QWidget:
        """Sidebar section: Exo 2 CAPS label + 1 px rule running to the right (0.8.0 §4.5)."""
        row = QWidget()
        row.setObjectName("navSectionRow")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(14, 12, 0, 3)
        lay.setSpacing(8)
        label = QLabel(title)
        label.setObjectName("navSection")
        lay.addWidget(label)
        rule = QFrame()
        rule.setObjectName("navSectionRule")
        rule.setFixedHeight(1)
        rule.setStyleSheet(f"background: {theme.BORDER_SOFT}; border: none;")
        lay.addWidget(rule, 1, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _style_user_chip(self) -> None:
        """0.8.0 tokens for the chip's inner labels (the frame is styled by theme QSS).

        ``UserChip`` lives in widgets.py and still carried 0.7.x inline styles
        (13.5/700 name, rounded gold pill, 10.5 muted credits).  We only re-point
        the three labels at the 0.8.0 roles here, without touching widgets.py:
        name Fira 13/600 off-white, flat gold «MR 17» meta, Fira 11/500 muted credits.
        """
        chip = getattr(self, "_user_chip", None)
        if chip is None:
            return
        try:
            lay = chip.layout()
            if lay is not None:
                lay.setContentsMargins(10, 8, 10, 8)
                lay.setSpacing(10)
            chip._name.setStyleSheet(
                f'color: {theme.TEXT}; background: transparent; font-family: "{theme.FONT_BODY}";'
                " font-size: 13px; font-weight: 600;"
            )
            chip._mr.setStyleSheet(
                f'color: {theme.GOLD_BRIGHT}; background: transparent; border: none; padding: 0;'
                f' font-family: "{theme.FONT_CAPS}"; font-size: 10.5px; font-weight: 600;'
                " letter-spacing: 1.0px;"
            )
            chip._sub.setStyleSheet(
                f'color: {theme.TEXT_MUTED}; background: transparent; font-family: "{theme.FONT_BODY}";'
                " font-size: 11px; font-weight: 500;"
            )
        except Exception:  # noqa: BLE001 - widgets.py API drift must not break the shell
            pass

    def _style_market_card(self, logged_in: Optional[bool] = None) -> None:
        """0.8.0 tokens for the WFM card: 20 px mark (dimmed when inactive), Fira title/status.

        The official Warframe.Market mark is kept (it is the recognisable brand asset,
        cyan = WFM/info accent); on the active page it is shown at full strength and
        dimmed on the other pages.  ``set_account_state()`` re-writes the status label
        inline style on every sync, so this runs again from ``_sync_account_ui``.
        """
        card = getattr(self, "_market_card", None)
        if card is None:
            return
        try:
            lay = card.layout()
            if lay is not None:
                lay.setContentsMargins(10, 9, 10, 9)
                lay.setSpacing(10)
            active = bool(card.property("active"))
            card._logo.setFixedSize(28, 20)
            pm = wfm_logo_pixmap(20, dim=not active)
            if not pm.isNull():
                card._logo.setPixmap(pm)
            card._title.setStyleSheet(
                f'color: {theme.TEXT}; background: transparent; font-family: "{theme.FONT_BODY}";'
                " font-size: 13px; font-weight: 600;"
            )
            if logged_in is None:
                logged_in = "не выполнен" not in card._status.text()
            card._status.setStyleSheet(
                f'color: {theme.GREEN if logged_in else theme.TEXT_MUTED}; background: transparent;'
                f' font-family: "{theme.FONT_BODY}"; font-size: 11px; font-weight: 500;'
            )
        except Exception:  # noqa: BLE001
            pass

    def _set_user_chip_active(self, active: bool) -> None:
        """Reflect the open profile popover with the ``userChip[active=true]`` gold frame."""
        chip = getattr(self, "_user_chip", None)
        if chip is None:
            return
        try:
            chip.setProperty("active", bool(active))
            chip.style().unpolish(chip)
            chip.style().polish(chip)
        except Exception:  # noqa: BLE001
            pass

    def _set_launch_hover(self, hovered: bool) -> None:
        """Toggle the launch button's gold hover frame (``#secondary[hovered=true]``)."""
        btn = getattr(self, "_btn_launch", None)
        if btn is None:
            return
        try:
            hovered = bool(hovered)
            if bool(btn.property("hovered")) == hovered:
                return
            btn.setProperty("hovered", hovered)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        except Exception:  # noqa: BLE001
            pass

    def _build_sidebar(self) -> QWidget:
        from PySide6.QtCore import QSize

        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(theme.SIDEBAR_W)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(14, 16, 14, 14)
        lay.setSpacing(6)

        # -- brand: Forum CAPS wordmark + flat geometric mark -----------------------
        brand = QHBoxLayout()
        brand.setSpacing(9)
        icon = QLabel()
        icon.setObjectName("brandMark")
        icon.setFixedSize(36, 36)
        icon.setPixmap(make_app_icon(36).pixmap(36, 36))
        icon.setStyleSheet("background: transparent; border: none;")
        brand.addWidget(icon)
        bt = QVBoxLayout()
        bt.setSpacing(1)
        bname = QLabel(theme.caps("HavvFrame"))
        bname.setObjectName("brand")
        # CAPS variant kept short so it fits the 159 px text column: the old
        # «v0.7.1 · Warframe-компаньон» was 157.6 px at 10 px — one glyph from clipping,
        # and «… · WARFRAME-КОМПАНЬОН» in CAPS would need 171.6 px.
        bsub = QLabel(theme.caps(f"v{__version__} · Компаньон"))
        bsub.setObjectName("brandSub")
        bt.addWidget(bname)
        bt.addWidget(bsub)
        brand.addLayout(bt, 1)
        lay.addLayout(brand)
        lay.addSpacing(4)

        # -- profile chip -----------------------------------------------------------
        self._user_chip = UserChip()
        self._user_chip.clicked.connect(self._show_profile)
        self._style_user_chip()
        lay.addWidget(self._user_chip)
        lay.addSpacing(6)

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
                "dim": QIcon(nav_icon(kind, theme.TEXT_MUTED)),
                "hover": QIcon(nav_icon(kind, theme.GOLD)),
                "active": QIcon(nav_icon(kind, theme.GOLD_BRIGHT)),
            }
            b.setIcon(self._nav_icons[key]["active" if key == self._current else "dim"])
            b.setProperty("active", key == self._current)
            self._caps_font(b)
            b.installEventFilter(self)
            b.clicked.connect(lambda _=False, k=key: self.show_page(k))
            self._nav_buttons[key] = b
            return b

        # -- ТОРГОВЛЯ: boxed Market card + «Платина» (report) -----------------------
        lay.addWidget(self._section_header(theme.caps("Торговля")))
        self._market_card = MarketNavCard()
        self._market_card.clicked.connect(lambda: self.show_page("market"))
        self._style_market_card()
        lay.addWidget(self._market_card)
        lay.addWidget(_nav_button("report", "Платина"))
        lay.addSpacing(4)

        # -- КОЛЛЕКЦИЯ --------------------------------------------------------------
        lay.addWidget(self._section_header(theme.caps("Коллекция")))
        for key, label in _NAV:
            lay.addWidget(_nav_button(key, label))

        # -- watermark: the old stretch slot, now carrying the faint rail emblem -----
        # CRITIQUE §3 Б1 / W9: a large translucent geometric mark adds Warframe depth
        # to the empty rail.  It is a paint-only, mouse-transparent widget taking the
        # free space, so no nav / bottom row is moved or overlapped.
        self._watermark = _SidebarWatermark()
        lay.addWidget(self._watermark, 1)

        # -- pinned bottom: demoted launch button, status line, СИСТЕМА --------------
        # W9: not #primary[cta=true] any more — a second gold frame here competed with
        # the page primary («ДОБАВИТЬ ОПЕРАЦИЮ», «ПРОДАТЬ»).  Secondary style:
        # BG_CARD + 1 px BORDER, gold play glyph + label, hover = gold frame/text, h40.
        # 0.8.0 §4.1 allows a thin play glyph: the 0.7.x «▶» prefix stays in .text()
        # (test_ui_new.py:37 asserts startswith("▶")); _caps_font makes it CAPS.
        self._btn_launch = QPushButton("▶  Запустить Warframe")
        self._btn_launch.setObjectName("secondary")
        self._btn_launch.setCursor(Qt.CursorShape.PointingHandCursor)
        self._caps_font(self._btn_launch)
        # Local secondary role (theme's base #secondary is 12 px / h32): 13 px CAPS,
        # 0.8 px tracking + 6 px side padding fit the 204 px rail in one line
        # (~196 px); 13/+1.6 with 16 px padding would elide.  min-height 38 + 2×1 px
        # border = 40 px, like the former CTA.
        self._btn_launch.setStyleSheet(
            f"QPushButton#secondary {{"
            f" background: {theme.BG_CARD}; border: 1px solid {theme.BORDER};"
            f" color: {theme.GOLD_BRIGHT}; padding: 0 6px; min-height: 38px;"
            f" font-family: {theme.STACK_CAPS}; font-size: 13px; font-weight: 600;"
            f" letter-spacing: 0.8px;"
            f" }}"
            f"QPushButton#secondary:hover {{"
            f" background: {theme.BG_HOVER}; border-color: {theme.BORDER_GOLD};"
            f" color: {theme.GOLD_TEXT_HOVER};"
            f" }}"
            f'QPushButton#secondary[hovered="true"] {{'
            f" background: {theme.BG_HOVER}; border-color: {theme.BORDER_GOLD};"
            f" color: {theme.GOLD_TEXT_HOVER};"
            f" }}"
            f"QPushButton#secondary:pressed {{"
            f" background: {theme.BG_ACTIVE}; border-color: {theme.BORDER_GOLD};"
            f" color: {theme.GOLD_TEXT_HOVER};"
            f" }}"
            f"QPushButton#secondary:focus {{ border-color: {theme.GOLD_BRIGHT}; }}"
            f"QPushButton#secondary:disabled {{"
            f" background: transparent; border-color: {theme.BORDER_SOFT};"
            f" color: {theme.TEXT_FAINT};"
            f" }}"
        )
        # Enter/Leave toggles the «hovered» property too: Qt stylesheet :hover is hard
        # to verify offscreen, and this keeps the gold hover frame deterministic.
        self._btn_launch.installEventFilter(self)
        try:
            self._btn_launch.clicked.connect(self._controller.launch_game)
        except Exception:  # noqa: BLE001
            pass
        lay.addWidget(self._btn_launch)

        # status line (ANALYSIS §4.5): 5 px square (GREEN success / RED error) + 11 px
        # text, no frame or fill; hidden while empty so the rail keeps no blank row.
        self._notice_row = QWidget()
        self._notice_row.setObjectName("noticeRow")
        nrow = QHBoxLayout(self._notice_row)
        nrow.setContentsMargins(14, 0, 0, 0)
        nrow.setSpacing(7)
        self._notice_dot = QLabel()
        self._notice_dot.setFixedSize(5, 5)
        self._notice_dot.setStyleSheet(f"background: {theme.GREEN}; border: none;")
        nrow.addWidget(self._notice_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self._notice_label = QLabel("")
        self._notice_label.setObjectName("notice")
        self._notice_label.setWordWrap(True)
        nrow.addWidget(self._notice_label, 1)
        self._notice_row.setVisible(False)
        lay.addWidget(self._notice_row)

        lay.addWidget(self._section_header(theme.caps("Система")))
        for key, label in (("settings", "Настройки"), ("about", "О программе")):
            lay.addWidget(_nav_button(key, label))
        return side

    def _apply_nav_state(self, key: str) -> None:
        for k, b in self._nav_buttons.items():
            b.setProperty("active", k == key)
            icons = getattr(self, "_nav_icons", {}).get(k)
            if icons:
                # hovered-but-not-active row keeps the GOLD hover icon (0.8.0 §4.5)
                state = "active" if k == key else ("hover" if b.underMouse() else "dim")
                b.setIcon(icons[state])
            b.style().unpolish(b)
            b.style().polish(b)
        card = getattr(self, "_market_card", None)
        if card is not None:
            card.setProperty("active", key == "market")
            card.style().unpolish(card)
            card.style().polish(card)
            # active card = full-colour WFM mark, inactive = dimmed; also re-asserts
            # the 0.8.0 label styles after polish.
            self._style_market_card()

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
            # set_account_state() rewrites the status label with 0.7.x inline styles;
            # re-apply the 0.8.0 role (Fira 11, muted / GREEN) right after it.
            self._style_market_card(logged_in=bool(state.get("logged_in")))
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

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        if getattr(self, "_initial_focus_done", False):
            return
        self._initial_focus_done = True
        # 0.8.0: window activation must not park keyboard focus on the first nav row
        # («Платина») — its #nav:focus 2 px bar would read as a second active item.
        QTimer.singleShot(0, self._focus_content)

    def _focus_content(self) -> None:
        """Hand the initial keyboard focus to the content stack, not to a nav button."""
        try:
            self._stack.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self._stack.setFocus(Qt.FocusReason.OtherFocusReason)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ profile popup
    def _show_profile(self) -> None:
        try:
            if self._profile_popup is None:
                self._profile_popup = ProfilePopup(self, self._controller)
                # 0.8.0: keep the chip on its gold «active» frame while the popover is open.
                self._profile_popup.installEventFilter(self)
            self._profile_popup.refresh()
            pos = self._user_chip.mapToGlobal(QPoint(-4, self._user_chip.height() + 6))
            self._profile_popup.move(pos)
            self._profile_popup.show()
            self._set_user_chip_active(True)
        except Exception:
            pass

    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802
        """0.8.0 hover/popover feedback for the shell.

        * nav rows: hover swaps the muted line icon for the GOLD one (§4.5); the
          background/text change is already done by QSS ``#nav:hover``;
        * launch button: Enter/Leave toggles the gold hover frame/text (W9 — the
          button is a secondary now, so the gold frame appears only on hover);
        * profile popover: hiding it clears the user chip's gold «active» frame.
        """
        try:
            if obj is getattr(self, "_profile_popup", None) and event.type() == QEvent.Type.Hide:
                self._set_user_chip_active(False)
            elif obj is getattr(self, "_btn_launch", None) and event.type() in (
                QEvent.Type.Enter,
                QEvent.Type.Leave,
            ):
                self._set_launch_hover(event.type() == QEvent.Type.Enter)
            elif isinstance(obj, QPushButton) and obj.objectName() == "nav":
                key = next((k for k, b in self._nav_buttons.items() if b is obj), None)
                if key is not None and not bool(obj.property("active")):
                    icons = getattr(self, "_nav_icons", {}).get(key)
                    if icons:
                        if event.type() == QEvent.Type.Enter:
                            obj.setIcon(icons["hover"])
                        elif event.type() == QEvent.Type.Leave:
                            obj.setIcon(icons["dim"])
        except Exception:  # noqa: BLE001
            pass
        return bool(super().eventFilter(obj, event))

    # ------------------------------------------------------------------ status / notices
    def _schedule_refresh(self) -> None:
        QTimer.singleShot(0, self._refresh_status)

    def _on_money_changed(self) -> None:
        QTimer.singleShot(0, self._refresh_money_views)

    def _money_signature(self) -> Any:
        """Cheap signature of the ledger money data shown by report/profile."""
        ledger = getattr(self._controller, "ledger", None)
        if ledger is None:
            return None
        try:
            prof = ledger.profile_state()
            wallet = prof.get("wallet_state")
            if not isinstance(wallet, dict):
                wallet = ledger.wallet_state()
            values = prof.get("values") if isinstance(prof, dict) else {}
            provenance = prof.get("provenance") if isinstance(prof, dict) else {}
            unresolved = ledger.unresolved_count()
            try:
                confirmation = ledger.profile_reconcile_status()
            except Exception:  # noqa: BLE001
                confirmation = None
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(values, dict):
            values = {}
        if not isinstance(provenance, dict):
            provenance = {}
        anchor = wallet.get("anchor")
        if not isinstance(anchor, dict):
            anchor = {}
        return (
            wallet.get("amount"),
            wallet.get("as_of"),
            wallet.get("pending_net"),
            len(wallet.get("pending") or []),
            bool(wallet.get("conflict")),
            anchor.get("ts"),
            # Stage 11: non-platinum scalars and their per-field provenance (a manual
            # credits/ducats/endo/MR change must refresh the open profile/report).
            values.get("credits"),
            values.get("ducats"),
            values.get("endo"),
            values.get("player_level"),
            tuple(
                sorted(
                    (
                        str(k),
                        (v or {}).get("as_of"),
                        str((v or {}).get("source") or ""),
                        str((v or {}).get("confidence") or ""),
                    )
                    for k, v in provenance.items()
                    if isinstance(v, dict)
                )
            ),
            (
                confirmation.get("revision"),
                confirmation.get("confirmed_at"),
            )
            if isinstance(confirmation, dict)
            else None,
            unresolved,
        )

    def _refresh_money_views(self) -> None:
        """Refresh the open report / visible profile popup after money changes.

        Called from status_changed and inventory_changed only; the 1 Hz status timer
        does not call it.  The cheap ledger signature skips unrelated status events.
        """
        try:
            sig = self._money_signature()
            if sig is not None and sig == self._money_sig:
                return
            if sig is not None:
                self._money_sig = sig
            if self._current == "report":
                self._report_page.refresh()
            if self._profile_popup is not None and self._profile_popup.isVisible():
                self._profile_popup.refresh()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 0.6.0 LedgerX banner
    def _build_aleca_banner(self) -> Any:
        b = QFrame()
        b.setObjectName("alecaBanner")
        # 0.8.0: cold BG_PANEL + 1 px BORDER_GOLD hairline (no warm filled strip) and a
        # 5 px AMBER warning square, matching the sidebar status-line language (§4.5).
        b.setStyleSheet(
            f"QFrame#alecaBanner {{ background: {theme.BG_PANEL}; border: none;"
            f" border-bottom: 1px solid {theme.BORDER_GOLD}; }}"
        )
        lay = QHBoxLayout(b)
        lay.setContentsMargins(28, 8, 28, 8)
        lay.setSpacing(10)
        marker = QLabel()
        marker.setObjectName("alecaBannerMark")
        marker.setFixedSize(5, 5)
        marker.setStyleSheet(f"background: {theme.AMBER}; border: none;")
        lay.addWidget(marker, 0, Qt.AlignmentFlag.AlignVCenter)
        self._aleca_banner_label = QLabel("")
        self._aleca_banner_label.setWordWrap(True)
        self._aleca_banner_label.setStyleSheet(
            f'color: {theme.TEXT}; background: transparent; font-family: "{theme.FONT_BODY}";'
            " font-size: 12px; font-weight: 400;"
        )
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
        # UX round 2: human wording (no «собственный учёт инвентаря» jargon), readable
        # count with digit grouping and the right plural form.  Test hooks kept:
        # «AlecaFrame не отвечает», «LedgerX» and the raw number (42 / 1 913).
        count = fmt_int(items)
        noun = _plural_ru(items, "предмет", "предмета", "предметов")
        self._aleca_banner_label.setText(
            f"AlecaFrame не отвечает ({msg}). Встроенный учёт (LedgerX) знает {count} {noun} — перейти на него?"
        )
        self._aleca_banner.setVisible(True)

    def _refresh_status(self) -> None:
        if time.monotonic() > self._notice_until and self._notice_label.text():
            self._notice_label.setText("")
            row = getattr(self, "_notice_row", None)
            if row is not None:
                row.setVisible(False)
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
            self._refresh_money_views()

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
        error = bool(self._notice_is_error)
        self._notice_label.setObjectName("error" if error else "notice")
        # 0.8.0 §4.5: colour lives in the 5 px square (GREEN / RED); the text is 11 px
        # muted (errors stay RED so the message reads as an error at a glance).
        self._notice_label.setStyleSheet(
            f'color: {theme.RED if error else theme.TEXT_DIM}; background: transparent;'
            f' font-family: "{theme.FONT_BODY}"; font-size: 11px; font-weight: 500;'
        )
        dot = getattr(self, "_notice_dot", None)
        if dot is not None:
            dot.setStyleSheet(f"background: {theme.RED if error else theme.GREEN}; border: none;")
        self._notice_label.style().unpolish(self._notice_label)
        self._notice_label.style().polish(self._notice_label)
        self._notice_label.setText(text)
        row = getattr(self, "_notice_row", None)
        if row is not None:
            row.setVisible(bool(text))
        self._notice_until = time.monotonic() + (12.0 if error else 6.0)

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
