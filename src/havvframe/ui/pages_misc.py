"""Settings page, About page and the profile popover for the 0.3.0 user UI."""
from __future__ import annotations

import time
from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core.config import HUD_OFFSET_MAX, HUD_OFFSET_MIN
from . import theme
from .data import prime_collection
from .theme import fmt_compact, fmt_int


def _card() -> QFrame:
    f = QFrame()
    f.setObjectName("card")
    return f


def _section_title(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("navSection")
    return lab


# --------------------------------------------------------------------------- profile popup
class ProfilePopup(QFrame):
    """Small panel under the user chip: nickname, MR, currencies, collection."""

    def __init__(self, window: Any, controller: Any) -> None:
        super().__init__(window, Qt.WindowType.Popup)
        self.setObjectName("profilePopup")
        self.setStyleSheet(
            f"QFrame#profilePopup {{ background: {theme.BG_CARD}; border: 1px solid {theme.BORDER};"
            f" border-radius: 14px; }}"
            f" QLabel#tileCaption {{ color: {theme.TEXT_MUTED}; font-size: 11px; }}"
            f" QLabel#tileValue {{ color: {theme.TEXT}; font-size: 18px; font-weight: 700; }}"
        )
        self.setFixedWidth(360)
        self._controller = controller
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        head = QHBoxLayout()
        self._name = QLabel("")
        self._name.setStyleSheet(f"color: {theme.TEXT}; font-size: 17px; font-weight: 700;")
        head.addWidget(self._name)
        self._mr = QLabel("")
        self._mr.setStyleSheet(
            f"color: {theme.GOLD_BRIGHT}; background: {theme.BG_ACTIVE}; border-radius: 8px; padding: 2px 8px; font-weight: 600;"
        )
        head.addWidget(self._mr)
        head.addStretch(1)
        lay.addLayout(head)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        self._vals: dict[str, QLabel] = {}
        tiles = [
            ("platinum", "Платина"),
            ("credits", "Кредиты"),
            ("ducats", "Дукаты"),
            ("endo", "Эндо"),
        ]
        for i, (key, title) in enumerate(tiles):
            tile = QFrame()
            tile.setObjectName("tile")
            row = QHBoxLayout(tile)
            row.setContentsMargins(10, 8, 10, 8)
            row.setSpacing(9)
            ico = QLabel()
            ico.setFixedSize(30, 30)
            ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ico.setStyleSheet("background: transparent;")
            try:
                from .icons import currency_pixmap

                pm = currency_pixmap(key, 28)
                if pm is not None and not pm.isNull():
                    ico.setPixmap(pm)
            except Exception:
                pass
            row.addWidget(ico)
            tv = QVBoxLayout()
            tv.setSpacing(0)
            cap = QLabel(title)
            cap.setObjectName("tileCaption")
            val = QLabel("—")
            val.setObjectName("tileValue")
            tv.addWidget(cap)
            tv.addWidget(val)
            row.addLayout(tv, 1)
            self._vals[key] = val
            grid.addWidget(tile, i // 2, i % 2)
        lay.addLayout(grid)

        # mastery progress (0.3.6): estimated Mastery points -> next MR
        pc_row = QHBoxLayout()
        pc_cap = QLabel("Ранг мастерства")
        pc_cap.setObjectName("tileCaption")
        pc_row.addWidget(pc_cap)
        pc_row.addStretch(1)
        self._pc = QLabel("")
        self._pc.setStyleSheet(f"color: {theme.GOLD_BRIGHT}; font-weight: 600;")
        pc_row.addWidget(self._pc)
        lay.addLayout(pc_row)
        self._pc_bar = QFrame()
        self._pc_bar.setFixedHeight(6)
        self._pc_bar.setStyleSheet(f"background: {theme.BG_ACTIVE}; border-radius: 3px;")
        lay.addWidget(self._pc_bar)
        self._pc_fill = QFrame(self._pc_bar)
        self._pc_fill.setStyleSheet(f"background: {theme.GOLD}; border-radius: 3px;")
        self._pc_note = QLabel("")
        self._pc_note.setObjectName("tileCaption")
        lay.addWidget(self._pc_note)
        self._prime_line = QLabel("")
        self._prime_line.setObjectName("tileCaption")
        lay.addWidget(self._prime_line)

        self._stamp = QLabel("")
        self._stamp.setObjectName("tileCaption")
        lay.addWidget(self._stamp)
        self._pc_pct = 0

    def _place_fill(self) -> None:
        try:
            w = int(self._pc_bar.width() * min(1.0, max(0.0, self._pc_pct / 100.0)))
            self._pc_fill.setGeometry(0, 0, w, 6)
        except Exception:
            pass

    def resizeEvent(self, ev: Any) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._place_fill()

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
        self._vals["credits"].setText(fmt_compact(inv.get("credits")))
        self._vals["ducats"].setText(fmt_int(inv.get("ducats")))
        endo = inv.get("endo")
        self._vals["endo"].setText(fmt_compact(endo))
        self._vals["endo"].setToolTip(
            f"Эндо: {fmt_int(endo)} (FusionPoints из AlecaFrame)" if endo is not None else "Эндо: нет данных"
        )
        mxp = inv.get("mastery_xp")
        mr_i = int(lvl) if lvl else 0
        pct = 0.0
        if mxp is not None and mr_i > 0:
            cur = 2500 * mr_i * mr_i
            nxt = 2500 * (mr_i + 1) * (mr_i + 1)
            span = max(1, nxt - cur)
            pct = max(0.0, min(1.0, (int(mxp) - cur) / span))
            self._pc.setText(f"MR {mr_i} → {mr_i + 1}")
            remaining = max(0, nxt - int(mxp))
            self._pc_note.setText(f"осталось ≈ {fmt_int(remaining)} очков мастерства")
            self._pc_note.setToolTip(
                "Оценка: ранги предметов (100/200 за ранг) + интринсики (1500 за ранг). "
                "Звёздная карта и узлы в данных AlecaFrame не учитываются."
            )
        elif mxp is not None:
            self._pc.setText(f"≈ {fmt_int(int(mxp))} очков")
            self._pc_note.setText("ранг мастерства неизвестен")
        else:
            self._pc.setText("MR —")
            self._pc_note.setText("нет данных об опыте")
        self._pc_pct = pct * 100.0
        self._place_fill()
        try:
            done, total = prime_collection(getattr(self._controller, "db", None), inv)
        except Exception:
            done, total = 0, 0
        self._prime_line.setText(f"Прайм-сетов собрано: {done} из {total}")
        ts = inv.get("fetched_at")
        stamp = time.strftime("%d.%m.%Y %H:%M", time.localtime(int(ts))) if ts else "—"
        self._stamp.setText(f"Данные актуальны · обновлено {stamp}")

    def showEvent(self, ev: Any) -> None:  # noqa: N802
        super().showEvent(ev)
        self.refresh()
        QTimer.singleShot(0, self._place_fill)


# --------------------------------------------------------------------------- settings page
class SettingsPage(QWidget):
    """All app settings + service actions (moved from the old window)."""

    def __init__(self, controller: Any, window: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._window = window
        self._selfcheck_dialog: Optional[Any] = None
        # 0.4.0: the settings page became scrollable (the account card made it taller
        # than the 780 px window).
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
        self.sync_from_config()
        self.refresh_account_ui()

    def _build(self, host: Optional[QWidget] = None) -> None:
        root = QVBoxLayout(host if host is not None else self)
        root.setContentsMargins(28, 22, 28, 18)
        root.setSpacing(12)

        title = QLabel("Настройки")
        title.setObjectName("pageTitle")
        sub = QLabel("Папка игры, оверлей, HUD, сервисные действия")
        sub.setObjectName("pageSub")
        root.addWidget(title)
        root.addWidget(sub)

        # --- game / overlay ------------------------------------------------
        c1 = _card()
        l1 = QVBoxLayout(c1)
        l1.setContentsMargins(16, 12, 16, 12)
        l1.setSpacing(8)
        l1.addWidget(_section_title("ИГРА И ОВЕРЛЕЙ"))
        row_t = QHBoxLayout()
        self._crossplay_cb = QCheckBox("Crossplay (консоли/мобильные)")
        self._crossplay_cb.setChecked(bool(controller_cfg(self._controller).crossplay))
        self._crossplay_cb.toggled.connect(self._controller.set_crossplay)
        row_t.addWidget(self._crossplay_cb)
        self._overlay_cb = QCheckBox("Оверлей реликвий (EE.log + OCR)")
        self._overlay_cb.setChecked(bool(controller_cfg(self._controller).overlay_enabled))
        self._overlay_cb.toggled.connect(self._controller.set_overlay_enabled)
        row_t.addWidget(self._overlay_cb)
        row_t.addStretch(1)
        l1.addLayout(row_t)

        g = QHBoxLayout()
        g.setSpacing(6)
        gl = QLabel("Папка Warframe:")
        gl.setObjectName("field")
        g.addWidget(gl)
        self._game_dir_edit = QLineEdit()
        self._game_dir_edit.setObjectName("field")
        self._game_dir_edit.setPlaceholderText("автоопределение (пусто = найти автоматически)")
        self._game_dir_edit.setText(str(getattr(controller_cfg(self._controller), "game_dir", "") or ""))
        self._game_dir_edit.editingFinished.connect(self._on_game_dir_edited)
        g.addWidget(self._game_dir_edit, 1)
        self._btn_game_browse = QPushButton("Обзор…")
        self._btn_game_browse.setObjectName("ghost")
        self._btn_game_browse.clicked.connect(self._browse_game_dir)
        g.addWidget(self._btn_game_browse)
        self._btn_game_autodetect = QPushButton("Автоопределить")
        self._btn_game_autodetect.setObjectName("ghost")
        self._btn_game_autodetect.clicked.connect(self._autodetect_game_dir)
        g.addWidget(self._btn_game_autodetect)
        l1.addLayout(g)
        hint = QLabel("Где лежит Warframe.x64.exe. Применяется к кнопке «Запустить Warframe».")
        hint.setObjectName("hint")
        l1.addWidget(hint)
        root.addWidget(c1)

        # --- Warframe.Market account (0.4.0, read-only) ----------------------
        ca = _card()
        la = QVBoxLayout(ca)
        la.setContentsMargins(16, 12, 16, 12)
        la.setSpacing(8)
        la.addWidget(_section_title("WARFRAME.MARKET — АККАУНТ"))
        self._market_status = QLabel("")
        self._market_status.setObjectName("field")
        self._market_status.setWordWrap(True)
        la.addWidget(self._market_status)

        self._market_login_row = QWidget()
        lr = QHBoxLayout(self._market_login_row)
        lr.setContentsMargins(0, 0, 0, 0)
        lr.setSpacing(6)
        self._market_email = QLineEdit()
        self._market_email.setPlaceholderText("email Warframe.Market")
        lr.addWidget(self._market_email, 1)
        self._market_password = QLineEdit()
        self._market_password.setPlaceholderText("пароль")
        self._market_password.setEchoMode(QLineEdit.EchoMode.Password)
        self._market_password.returnPressed.connect(self._market_login)
        lr.addWidget(self._market_password, 1)
        self._btn_market_login = QPushButton("Войти")
        self._btn_market_login.setObjectName("ghost")
        self._btn_market_login.clicked.connect(self._market_login)
        lr.addWidget(self._btn_market_login)
        la.addWidget(self._market_login_row)

        self._market_token_row = QWidget()
        tr = QHBoxLayout(self._market_token_row)
        tr.setContentsMargins(0, 0, 0, 0)
        tr.setSpacing(6)
        self._market_token_edit = QLineEdit()
        self._market_token_edit.setPlaceholderText(
            "…или вставь токен из браузера (cookie JWT на warframe.market)"
        )
        tr.addWidget(self._market_token_edit, 1)
        self._btn_market_token = QPushButton("Войти по токену")
        self._btn_market_token.setObjectName("ghost")
        self._btn_market_token.clicked.connect(self._market_login_token)
        tr.addWidget(self._btn_market_token)
        la.addWidget(self._market_token_row)

        self._market_logged_row = QWidget()
        lg = QHBoxLayout(self._market_logged_row)
        lg.setContentsMargins(0, 0, 0, 0)
        lg.setSpacing(6)
        self._btn_market_orders = QPushButton("Мои ордера")
        self._btn_market_orders.setObjectName("ghost")
        self._btn_market_orders.clicked.connect(self._market_open_orders)
        lg.addWidget(self._btn_market_orders)
        self._btn_market_logout = QPushButton("Выйти")
        self._btn_market_logout.setObjectName("ghost")
        self._btn_market_logout.clicked.connect(self._market_logout)
        lg.addWidget(self._btn_market_logout)
        lg.addStretch(1)
        la.addWidget(self._market_logged_row)

        market_hint = QLabel(
            "Вход в аккаунт Warframe.Market. 0.4.0 — только чтение: список своих ордеров. "
            "Пароль не сохраняется; токен лежит в защищённом хранилище Windows (DPAPI). "
            "Создавать ордера может только verified-аккаунт."
        )
        market_hint.setObjectName("hint")
        market_hint.setWordWrap(True)
        la.addWidget(market_hint)
        root.addWidget(ca)

        # --- HUD ------------------------------------------------------------
        c2 = _card()
        l2 = QVBoxLayout(c2)
        l2.setContentsMargins(16, 12, 16, 12)
        l2.setSpacing(8)
        l2.addWidget(_section_title("СДВИГ HUD"))
        h = QHBoxLayout()
        h.setSpacing(6)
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
        cfg = controller_cfg(self._controller)
        self._hud_x_spin.setValue(int(getattr(cfg, "hud_offset_x", 0) or 0))
        self._hud_y_spin.setValue(int(getattr(cfg, "hud_offset_y", 0) or 0))
        self._hud_x_spin.valueChanged.connect(self._on_hud_offset_changed)
        self._hud_y_spin.valueChanged.connect(self._on_hud_offset_changed)
        h.addWidget(self._hud_x_spin)
        h.addWidget(self._hud_y_spin)
        self._btn_hud_reset = QPushButton("Сбросить")
        self._btn_hud_reset.setObjectName("ghost")
        self._btn_hud_reset.clicked.connect(self._reset_hud_offset)
        h.addWidget(self._btn_hud_reset)
        h.addStretch(1)
        l2.addLayout(h)
        hh = QLabel("Эталонные px 2560×1440; на твоём разрешении масштабируется автоматически.")
        hh.setObjectName("hint")
        l2.addWidget(hh)
        root.addWidget(c2)

        # --- service actions -------------------------------------------------
        c3 = _card()
        l3 = QVBoxLayout(c3)
        l3.setContentsMargins(16, 12, 16, 12)
        l3.setSpacing(8)
        l3.addWidget(_section_title("СЕРВИС"))
        a1 = QHBoxLayout()
        a1.setSpacing(6)
        self._btn_selfcheck = QPushButton("Проверить готовность")
        self._btn_selfcheck.setObjectName("ghost")
        self._btn_selfcheck.clicked.connect(self.open_selfcheck_dialog)
        a1.addWidget(self._btn_selfcheck)
        self._btn_demo = QPushButton("Демо HUD")
        self._btn_demo.setObjectName("ghost")
        self._btn_demo.clicked.connect(lambda: self._controller.run_demo())
        a1.addWidget(self._btn_demo)
        self._btn_logs = QPushButton("Открыть папку логов")
        self._btn_logs.setObjectName("ghost")
        self._btn_logs.clicked.connect(self._open_logs)
        a1.addWidget(self._btn_logs)
        a1.addStretch(1)
        l3.addLayout(a1)
        a2 = QHBoxLayout()
        a2.setSpacing(6)
        self._btn_refresh = QPushButton("Обновить инвентарь")
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.clicked.connect(self._controller.refresh_inventory)
        a2.addWidget(self._btn_refresh)
        self._btn_import = QPushButton("Импорт JSON…")
        self._btn_import.setObjectName("ghost")
        self._btn_import.clicked.connect(self._import_inventory)
        a2.addWidget(self._btn_import)
        a2.addStretch(1)
        l3.addLayout(a2)
        root.addWidget(c3)

        # --- dev -------------------------------------------------------------
        c4 = _card()
        l4 = QVBoxLayout(c4)
        l4.setContentsMargins(16, 12, 16, 12)
        l4.setSpacing(6)
        l4.addWidget(_section_title("ДЛЯ РАЗРАБОТКИ"))
        dev_row = QHBoxLayout()
        self._btn_admin = QPushButton("Админ-панель (для разработки)")
        self._btn_admin.setObjectName("ghost")
        self._btn_admin.setToolTip("Старое окно статуса/настроек: Ctrl+Shift+A")
        self._btn_admin.clicked.connect(self._open_admin)
        dev_row.addWidget(self._btn_admin)
        dev_row.addStretch(1)
        l4.addLayout(dev_row)
        dev_hint = QLabel("Админ-панель открывается также по Ctrl+Shift+A из любого места окна.")
        dev_hint.setObjectName("hint")
        l4.addWidget(dev_hint)
        root.addWidget(c4)

        root.addStretch(1)
        safety = QLabel(
            "Как это работает: EE.log, скриншот/OCR, HUD, публичный API Warframe.Market и локальный "
            "кэш AlecaFrame. Игра не изменяется — перехвата трафика и чтения памяти нет."
        )
        safety.setObjectName("hint")
        safety.setWordWrap(True)
        root.addWidget(safety)
        self._version_label = QLabel(f"v{__version__} · {self._controller.config.market_ttl_seconds} с TTL цен")
        self._version_label.setObjectName("muted")
        root.addWidget(self._version_label)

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

    # ------------------------------------------------------------------ Warframe.Market account (0.4.0)
    def _market_login(self) -> None:
        fn = getattr(self._controller, "market_signin", None)
        if not callable(fn):
            return
        email = self._market_email.text().strip()
        password = self._market_password.text()
        try:
            fn(email, password)
        except Exception:
            pass
        self._market_password.clear()

    def _market_login_token(self) -> None:
        fn = getattr(self._controller, "market_login_with_token", None)
        if not callable(fn):
            return
        try:
            fn(self._market_token_edit.text().strip())
        except Exception:
            pass
        self._market_token_edit.clear()

    def _market_logout(self) -> None:
        fn = getattr(self._controller, "market_logout", None)
        if callable(fn):
            try:
                fn()
            except Exception:
                pass

    def _market_open_orders(self) -> Any:
        fn = getattr(self._window, "open_my_orders", None)
        if callable(fn):
            try:
                return fn()
            except Exception:
                return None
        return None

    def refresh_account_ui(self) -> None:
        """0.4.0: reflect the controller's account state (logged in / out / count)."""
        state: dict[str, Any] = {}
        fn = getattr(self._controller, "market_account_status", None)
        if callable(fn):
            try:
                state = dict(fn() or {})
            except Exception:
                state = {}
        available = bool(state.get("available", False))
        logged = bool(state.get("logged_in", False))
        for name in ("_market_login_row", "_market_token_row", "_market_logged_row"):
            w = getattr(self, name, None)
            if w is not None:
                w.setVisible(False)
        if not available:
            self._market_status.setText("Аккаунт Warframe.Market недоступен в этой сборке.")
            return
        if logged:
            name = str(state.get("name") or "аккаунт")
            bits = [f"Вход выполнен: {name}"]
            if state.get("verified"):
                bits.append("verified")
            bits.append(f"моих sell-ордеров: {int(state.get('orders') or 0)}")
            self._market_status.setText(" · ".join(bits))
            self._market_logged_row.setVisible(True)
        else:
            self._market_status.setText(
                "Вход не выполнен. Войди по email и паролю или вставь токен из браузера."
            )
            self._market_login_row.setVisible(True)
            self._market_token_row.setVisible(True)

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
        except Exception:
            pass
        self.refresh_account_ui()


def controller_cfg(controller: Any) -> Any:
    return getattr(controller, "config", None)


# --------------------------------------------------------------------------- about page
class AboutPage(QWidget):
    def __init__(self, controller: Any, window: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._window = window
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 18)
        root.setSpacing(10)
        title = QLabel("О программе")
        title.setObjectName("pageTitle")
        sub = QLabel("HavvFrame — цены реликвий и инвентарь Warframe поверх игры")
        sub.setObjectName("pageSub")
        root.addWidget(title)
        root.addWidget(sub)

        card = _card()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(6)
        h = QHBoxLayout()
        from .icons import make_app_icon

        icon = QLabel()
        icon.setPixmap(make_app_icon(44).pixmap(44, 44))
        h.addWidget(icon)
        t = QVBoxLayout()
        brand = QLabel("HavvFrame")
        brand.setStyleSheet(f"color: {theme.GOLD_BRIGHT}; font-size: 21px; font-weight: 700;")
        ver = QLabel(f"Версия {__version__}")
        ver.setObjectName("muted")
        t.addWidget(brand)
        t.addWidget(ver)
        h.addLayout(t)
        h.addStretch(1)
        lay.addLayout(h)
        desc = QLabel(
            "Показывает типичные онлайн-цены наград реликвий прямо поверх экрана наград Warframe, "
            "считает дукаты, подсказывает, что уже есть в инвентаре и для каких сетов не хватает деталей. "
            "Использует EE.log, скриншот/OCR, HUD, публичный API Warframe.Market и локальный кэш AlecaFrame."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {theme.TEXT_DIM};")
        lay.addWidget(desc)
        root.addWidget(card)

        card2 = _card()
        l2 = QVBoxLayout(card2)
        l2.setContentsMargins(18, 14, 18, 14)
        l2.setSpacing(8)
        l2.addWidget(_section_title("ЧТО УМЕЕТ"))
        for line in (
            "• HUD с ценами и дукатами на экране наград (1080p/1440p, 1–4 игрока, UI 100–125%)",
            "• Инвентарь: прайм-хлам, моды, мистификаторы, предметы — сортировка по количеству и цене",
            "• Реликвии: все реликвии игры и твой запас, фильтр по эре, сортировка по золоту/серебру/бронзе/среднему",
            "• Профиль: платина, кредиты, дукаты, прогресс прайм-коллекции",
            "• Проверка готовности: каталог, EE.log/DBWIN, OCR, AlecaFrame, Market, путь к игре, экран",
        ):
            lab = QLabel(line)
            lab.setWordWrap(True)
            lab.setStyleSheet(f"color: {theme.TEXT_DIM};")
            l2.addWidget(lab)
        root.addWidget(card2)

        card3 = _card()
        l3 = QVBoxLayout(card3)
        l3.setContentsMargins(18, 14, 18, 14)
        l3.setSpacing(8)
        l3.addWidget(_section_title("ОБНОВЛЕНИЯ"))
        row = QHBoxLayout()
        self._btn_updates = QPushButton("Проверить обновления")
        self._btn_updates.setObjectName("ghost")
        self._btn_updates.clicked.connect(self._check_updates)
        row.addWidget(self._btn_updates)
        self._updates_label = QLabel(
            "Проверка обновлений — заглушка: в будущем будем смотреть GitHub Releases."
        )
        self._updates_label.setObjectName("muted")
        row.addWidget(self._updates_label, 1)
        l3.addLayout(row)
        row2 = QHBoxLayout()
        btn_logs = QPushButton("Открыть папку логов")
        btn_logs.setObjectName("ghost")
        btn_logs.clicked.connect(lambda: self._controller.open_logs_dir())
        row2.addWidget(btn_logs)
        btn_check = QPushButton("Проверить готовность")
        btn_check.setObjectName("ghost")
        btn_check.clicked.connect(lambda: self._window.open_selfcheck_dialog())
        row2.addWidget(btn_check)
        row2.addStretch(1)
        l3.addLayout(row2)
        root.addWidget(card3)

        root.addStretch(1)
        safety = QLabel(
            "HavvFrame не связан с Digital Extremes и Warframe.Market. Игра не изменяется; "
            "используются только EE.log, скриншоты, публичный API Warframe.Market и локальный кэш "
            "AlecaFrame. Стороннее ПО в Warframe — «use at your own risk»."
        )
        safety.setWordWrap(True)
        safety.setObjectName("hint")
        root.addWidget(safety)

    def _check_updates(self) -> None:
        self._updates_label.setText("Проверяю…")
        QTimer.singleShot(450, self._updates_done)

    def _updates_done(self) -> None:
        self._updates_label.setText(
            f"Установлена версия {__version__}. Автопроверка обновлений появится в одном из следующих "
            "обновлений (GitHub Releases)."
        )
