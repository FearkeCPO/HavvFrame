"""HavvFrame ADMIN window (dev/legacy UI, 0.1.x–0.2.x): status, settings, quick actions.

v0.1.1 additions: settings card with the Warframe folder + HUD offset spin boxes,
"Проверить готовность", "Открыть папку логов" and "О программе" buttons.
"""
from __future__ import annotations

import sys
import time
from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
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
from .dialogs import AboutDialog, SelfCheckDialog
from .icons import make_app_icon

_STYLE = """
QWidget { background: #0e121a; color: #e8e2d2; font-size: 13px; }
QLabel#title { font-size: 22px; font-weight: 700; color: #f0d79a; }
QLabel#subtitle { color: #9aa3b2; font-size: 12px; }
QLabel#section { color: #c8aa69; font-size: 12px; font-weight: 700; }
QLabel#field { color: #c8c2b2; font-size: 12px; }
QLabel#hint { color: #8a94a6; font-size: 11px; }
QFrame#card { background: #151b26; border: 1px solid #2a3342; border-radius: 10px; }
QLabel#status { color: #d8d2c0; font-size: 13px; }
QLabel#notice { color: #9ad0a0; font-size: 12px; }
QLabel#error { color: #e59a8a; font-size: 12px; }
QLabel#safety { color: #8a94a6; font-size: 11px; }
QPushButton { background: #1d2635; color: #e8e2d2; border: 1px solid #3a465a; border-radius: 8px; padding: 8px 12px; }
QPushButton:hover { background: #263349; }
QPushButton#primary { background: #3a2f17; border-color: #c8aa69; color: #f6e3b4; font-weight: 700; }
QPushButton#primary:hover { background: #4a3b1c; }
QCheckBox { color: #c8c2b2; }
QLineEdit { background: #0f141d; color: #e8e2d2; border: 1px solid #3a465a; border-radius: 6px; padding: 5px 8px; }
QLineEdit:focus { border-color: #c8aa69; }
QSpinBox { background: #0f141d; color: #e8e2d2; border: 1px solid #3a465a; border-radius: 6px; padding: 4px 6px; min-width: 96px; }
QSpinBox:focus { border-color: #c8aa69; }
QSpinBox::up-button, QSpinBox::down-button { width: 0px; height: 0px; border: none; background: transparent; }
QSpinBox::up-arrow, QSpinBox::down-arrow { width: 0px; height: 0px; image: none; }
QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: #0e121a; }
"""


def _fmt_time(ts: Any) -> str:
    try:
        return time.strftime("%H:%M:%S", time.localtime(int(ts)))
    except Exception:  # noqa: BLE001
        return "—"


class AdminWindow(QWidget):
    #: Emitted when the user clicks "Проверить готовность" (also used by tests).
    selfcheck_requested = Signal()

    def __init__(self, controller: Any, *, quits_app: bool = True) -> None:
        super().__init__()
        self._controller = controller
        #: Only the real main window may quit the app on close (0.3.1): this window
        #: is a secondary admin panel now, closing it must not kill HavvFrame.
        self._quits_app = bool(quits_app)
        self._tray: Optional[Any] = None
        self._tray_notified = False
        self._notice_until = 0.0
        self._notice_is_error = False
        self._selfcheck_dialog: Optional[SelfCheckDialog] = None
        self._about_dialog: Optional[AboutDialog] = None
        self.setWindowTitle("HavvFrame")
        self.setWindowIcon(make_app_icon(64))
        self.resize(680, 780)
        self.setMinimumWidth(640)
        self.setStyleSheet(_STYLE)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        # AsNeeded (not AlwaysOff): with very large fonts / a narrow screen the
        # settings card stays reachable via a horizontal scrollbar instead of
        # being clipped.
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        content = QWidget()
        content.setObjectName("content")
        scroll.setWidget(content)
        outer.addWidget(scroll)

        root = QVBoxLayout(content)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        head = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(make_app_icon(48).pixmap(48, 48))
        head.addWidget(icon)
        titles = QVBoxLayout()
        title = QLabel("HavvFrame")
        title.setObjectName("title")
        subtitle = QLabel("Warframe · цены реликвий поверх игры · безопасный режим")
        subtitle.setObjectName("subtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        head.addLayout(titles)
        head.addStretch(1)
        root.addLayout(head)

        card = QFrame()
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        self._status_label = QLabel()
        self._status_label.setObjectName("status")
        self._status_label.setTextFormat(Qt.TextFormat.RichText)
        self._status_label.setWordWrap(True)
        cl.addWidget(self._status_label)
        root.addWidget(card)

        # ------------------------------------------------------------ settings
        settings_card = QFrame()
        settings_card.setObjectName("card")
        sl = QVBoxLayout(settings_card)
        sl.setContentsMargins(14, 12, 14, 12)
        sl.setSpacing(8)

        section = QLabel("Настройки")
        section.setObjectName("section")
        sl.addWidget(section)

        toggles = QHBoxLayout()
        self._crossplay_cb = QCheckBox("Crossplay (консоли/мобильные)")
        self._crossplay_cb.setChecked(bool(controller.config.crossplay))
        self._crossplay_cb.toggled.connect(controller.set_crossplay)
        toggles.addWidget(self._crossplay_cb)
        self._overlay_cb = QCheckBox("Оверлей реликвий (EE.log + OCR)")
        self._overlay_cb.setChecked(bool(controller.config.overlay_enabled))
        self._overlay_cb.toggled.connect(controller.set_overlay_enabled)
        toggles.addWidget(self._overlay_cb)
        toggles.addStretch(1)
        sl.addLayout(toggles)

        # Warframe folder: line edit + browse + auto-detect
        game_row = QHBoxLayout()
        game_row.setSpacing(6)
        game_label = QLabel("Папка Warframe:")
        game_label.setObjectName("field")
        game_row.addWidget(game_label)
        self._game_dir_edit = QLineEdit()
        self._game_dir_edit.setObjectName("gameDirEdit")
        self._game_dir_edit.setPlaceholderText("автоопределение (пусто = найти автоматически)")
        self._game_dir_edit.setToolTip(
            "Папка, в которой лежит Warframe.x64.exe. Пусто — HavvFrame ищет игру сам "
            "(Steam-библиотеки, реестр, стандартные пути)."
        )
        self._game_dir_edit.setText(str(getattr(controller.config, "game_dir", "") or ""))
        self._game_dir_edit.editingFinished.connect(self._on_game_dir_edited)
        game_row.addWidget(self._game_dir_edit, 1)
        self._btn_game_browse = QPushButton("Обзор…")
        self._btn_game_browse.setObjectName("btnGameBrowse")
        self._btn_game_browse.setToolTip("Выбрать папку с Warframe.x64.exe")
        self._btn_game_browse.clicked.connect(self._browse_game_dir)
        game_row.addWidget(self._btn_game_browse)
        self._btn_game_autodetect = QPushButton("Автоопределить")
        self._btn_game_autodetect.setObjectName("btnGameAutodetect")
        self._btn_game_autodetect.setToolTip("Найти установленную Warframe автоматически")
        self._btn_game_autodetect.clicked.connect(self._autodetect_game_dir)
        game_row.addWidget(self._btn_game_autodetect)
        sl.addLayout(game_row)
        game_hint = QLabel(
            "Пусто — автоопределение. Нужна папка, где лежит Warframe.x64.exe. "
            "Настройка применяется к кнопке «Запустить Warframe»."
        )
        game_hint.setObjectName("hint")
        game_hint.setWordWrap(True)
        sl.addWidget(game_hint)

        # HUD offset: reference pixels 2560x1440
        hud_row = QHBoxLayout()
        hud_row.setSpacing(6)
        hud_label = QLabel("Сдвиг HUD:")
        hud_label.setObjectName("field")
        hud_row.addWidget(hud_label)
        self._hud_x_spin = QSpinBox()
        self._hud_x_spin.setObjectName("hudOffsetX")
        self._hud_x_spin.setRange(HUD_OFFSET_MIN, HUD_OFFSET_MAX)
        self._hud_x_spin.setSingleStep(5)
        self._hud_x_spin.setSuffix(" px")
        self._hud_x_spin.setPrefix("X: ")
        self._hud_x_spin.setToolTip("Сдвиг плашек HUD по горизонтали (эталонные px 2560×1440)")
        self._hud_y_spin = QSpinBox()
        self._hud_y_spin.setObjectName("hudOffsetY")
        self._hud_y_spin.setRange(HUD_OFFSET_MIN, HUD_OFFSET_MAX)
        self._hud_y_spin.setSingleStep(5)
        self._hud_y_spin.setSuffix(" px")
        self._hud_y_spin.setPrefix("Y: ")
        self._hud_y_spin.setToolTip("Сдвиг плашек HUD по вертикали (эталонные px 2560×1440)")
        try:
            self._hud_x_spin.setValue(int(getattr(controller.config, "hud_offset_x", 0) or 0))
            self._hud_y_spin.setValue(int(getattr(controller.config, "hud_offset_y", 0) or 0))
        except (TypeError, ValueError):
            pass
        self._hud_x_spin.valueChanged.connect(self._on_hud_offset_changed)
        self._hud_y_spin.valueChanged.connect(self._on_hud_offset_changed)
        hud_row.addWidget(self._hud_x_spin)
        hud_row.addWidget(self._hud_y_spin)
        self._btn_hud_reset = QPushButton("Сбросить")
        self._btn_hud_reset.setObjectName("btnHudReset")
        self._btn_hud_reset.setToolTip("Вернуть сдвиг HUD к 0, 0")
        self._btn_hud_reset.clicked.connect(self._reset_hud_offset)
        hud_row.addWidget(self._btn_hud_reset)
        hud_row.addStretch(1)
        sl.addLayout(hud_row)
        hud_hint = QLabel(
            "Сдвиг в эталонных пикселях 2560×1440; на твоём разрешении масштабируется "
            "автоматически. Подбери так, чтобы плашки не налезали на панель AlecaFrame."
        )
        hud_hint.setObjectName("hint")
        hud_hint.setWordWrap(True)
        sl.addWidget(hud_hint)
        root.addWidget(settings_card)

        # ------------------------------------------------------------- actions
        actions = QHBoxLayout()
        self._btn_launch = QPushButton("▶ Запустить Warframe")
        self._btn_launch.setObjectName("primary")
        self._btn_launch.clicked.connect(controller.launch_game)
        actions.addWidget(self._btn_launch)
        self._btn_demo = QPushButton("Демо HUD")
        self._btn_demo.setToolTip("Покажет HUD по эталонному скриншоту наград (без игры)")
        self._btn_demo.clicked.connect(lambda: controller.run_demo())
        actions.addWidget(self._btn_demo)
        actions.addStretch(1)
        root.addLayout(actions)

        actions2 = QHBoxLayout()
        btn_refresh = QPushButton("Обновить инвентарь")
        btn_refresh.setToolTip("Перечитать локальный кэш AlecaFrame")
        btn_refresh.clicked.connect(controller.refresh_inventory)
        actions2.addWidget(btn_refresh)
        btn_import = QPushButton("Импорт JSON…")
        btn_import.setToolTip("Импортировать инвентарь из файла (сырой JSON или конверт AlecaFrame)")
        btn_import.clicked.connect(self._import_inventory)
        actions2.addWidget(btn_import)
        actions2.addStretch(1)
        root.addLayout(actions2)

        actions3 = QHBoxLayout()
        self._btn_selfcheck = QPushButton("Проверить готовность")
        self._btn_selfcheck.setObjectName("btnSelfcheck")
        self._btn_selfcheck.setToolTip(
            "Проверить каталог, EE.log/DBWIN, OCR, AlecaFrame, Market, путь к игре и экран"
        )
        self._btn_selfcheck.clicked.connect(self.open_selfcheck_dialog)
        actions3.addWidget(self._btn_selfcheck)
        self._btn_logs = QPushButton("Открыть папку логов")
        self._btn_logs.setObjectName("btnLogs")
        self._btn_logs.setToolTip("Открыть %LOCALAPPDATA%\\HavvFrame\\logs")
        self._btn_logs.clicked.connect(self._open_logs)
        actions3.addWidget(self._btn_logs)
        self._btn_about = QPushButton("О программе")
        self._btn_about.setObjectName("btnAbout")
        self._btn_about.setToolTip("Версия, что нового и безопасность")
        self._btn_about.clicked.connect(self.open_about_dialog)
        actions3.addWidget(self._btn_about)
        actions3.addStretch(1)
        root.addLayout(actions3)

        self._notice_label = QLabel("")
        self._notice_label.setObjectName("notice")
        self._notice_label.setWordWrap(True)
        root.addWidget(self._notice_label)

        safety = QLabel(
            "Безопасный режим: только EE.log, скриншот/OCR, HUD, публичный API Warframe.Market "
            "и локальный кэш AlecaFrame. Без перехвата трафика, чтения памяти и изменения файлов игры. "
            "Стороннее ПО в Warframe — «use at your own risk»."
        )
        safety.setObjectName("safety")
        safety.setWordWrap(True)
        root.addStretch(1)
        root.addWidget(safety)

        version = QLabel(f"v{__version__} · {controller.config.market_ttl_seconds} с TTL цен")
        version.setObjectName("subtitle")
        root.addWidget(version)

        controller.status_changed.connect(self._schedule_refresh)
        controller.notice.connect(self._on_notice)
        controller.error.connect(self._on_error)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(1000)
        self._refresh_timer.timeout.connect(self._refresh)
        self._refresh_timer.start()
        self._refresh()

    # ------------------------------------------------------------------ tray hooks
    def set_tray(self, tray: Any) -> None:
        self._tray = tray

    def show_and_raise(self) -> None:
        """Show/restore the window and bring it to the foreground (2nd launch, tray)."""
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
        except Exception:  # noqa: BLE001 - best effort, never break the UI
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
                except Exception:  # noqa: BLE001
                    pass
        else:
            event.accept()
            if getattr(self, "_quits_app", True):
                from PySide6.QtWidgets import QApplication

                QApplication.quit()

    # ------------------------------------------------------------------ dialogs
    def open_selfcheck_dialog(self) -> SelfCheckDialog:
        """Open (or reuse) the readiness dialog and start a fresh check."""
        dialog = self._selfcheck_dialog
        if dialog is None:
            dialog = SelfCheckDialog(self._controller, self)
            self._selfcheck_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        dialog.start()
        self.selfcheck_requested.emit()
        return dialog

    def open_about_dialog(self) -> AboutDialog:
        """Open the "About" dialog (non-modal, reused)."""
        dialog = self._about_dialog
        if dialog is None:
            dialog = AboutDialog(self)
            self._about_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    # ------------------------------------------------------------------ settings slots
    def _on_game_dir_edited(self) -> None:
        self._controller.set_game_dir(self._game_dir_edit.text().strip())

    def _browse_game_dir(self) -> None:
        start = self._game_dir_edit.text().strip()
        try:
            path = QFileDialog.getExistingDirectory(
                self, "Папка Warframe (где лежит Warframe.x64.exe)", start
            )
        except Exception:  # noqa: BLE001
            path = ""
        if path:
            self._game_dir_edit.setText(path)
            self._controller.set_game_dir(path)

    def _autodetect_game_dir(self) -> None:
        try:
            from PySide6.QtWidgets import QApplication

            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        except Exception:  # noqa: BLE001
            pass
        try:
            found = self._controller.autodetect_game_dir()
        except Exception:  # noqa: BLE001
            found = None
        finally:
            try:
                from PySide6.QtWidgets import QApplication

                QApplication.restoreOverrideCursor()
            except Exception:  # noqa: BLE001
                pass
        if found:
            self._game_dir_edit.setText(str(found))

    def _on_hud_offset_changed(self, *_args: Any) -> None:
        self._controller.set_hud_offset(self._hud_x_spin.value(), self._hud_y_spin.value())

    def _reset_hud_offset(self) -> None:
        self._hud_x_spin.setValue(0)
        self._hud_y_spin.setValue(0)

    def _open_logs(self) -> None:
        try:
            self._controller.open_logs_dir()
        except Exception:  # noqa: BLE001
            pass

    def _sync_settings_from_config(self) -> None:
        """Reflect external config changes in the fields without re-triggering saves."""
        cfg = getattr(self._controller, "config", None)
        if cfg is None:
            return
        try:
            game_dir = str(getattr(cfg, "game_dir", "") or "")
            if not self._game_dir_edit.hasFocus() and self._game_dir_edit.text() != game_dir:
                self._game_dir_edit.setText(game_dir)
            hud_x = int(getattr(cfg, "hud_offset_x", 0) or 0)
            hud_y = int(getattr(cfg, "hud_offset_y", 0) or 0)
            if not self._hud_x_spin.hasFocus() and self._hud_x_spin.value() != hud_x:
                self._hud_x_spin.blockSignals(True)
                try:
                    self._hud_x_spin.setValue(hud_x)
                finally:
                    self._hud_x_spin.blockSignals(False)
            if not self._hud_y_spin.hasFocus() and self._hud_y_spin.value() != hud_y:
                self._hud_y_spin.blockSignals(True)
                try:
                    self._hud_y_spin.setValue(hud_y)
                finally:
                    self._hud_y_spin.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ messages
    def _on_notice(self, text: str) -> None:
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

    def _schedule_refresh(self) -> None:
        # Coalesce bursts of signals into one repaint.
        QTimer.singleShot(0, self._refresh)

    def _import_inventory(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Импорт инвентаря",
            "",
            "JSON / данные инвентаря (*.json *.dat *.txt);;Все файлы (*)",
        )
        if path:
            self._controller.import_inventory_file(path)

    # ------------------------------------------------------------------ status text
    def _refresh(self) -> None:
        if time.monotonic() > self._notice_until and self._notice_label.text():
            self._notice_label.setText("")
        self._sync_settings_from_config()
        try:
            st = self._controller.status()
        except Exception:  # noqa: BLE001
            return
        inv = st.get("inventory") or {}
        aleca = st.get("aleca") or {}
        ee = st.get("ee_log") or {}
        ov = st.get("overlay") or {}
        mkt = st.get("market") or {}
        lines: list[str] = []

        # --- inventory -------------------------------------------------------
        if inv.get("loaded"):
            src = {"alecaframe": "кэш AlecaFrame", "import": "импорт JSON", "db": "сохранённый снимок"}.get(
                str(inv.get("source") or ""), str(inv.get("source") or "—")
            )
            rw = inv.get("rewards") or {}
            sync_ts = inv.get("fetched_at")
            lines.append(
                f"<b>Инвентарь:</b> <span style='color:#9ad0a0'>✓ загружен</span> "
                f"({src}, обновлён {_fmt_time(sync_ts)})"
            )
            lines.append(
                f"&nbsp;&nbsp;наград в инвентаре: <b>{rw.get('owned', 0)}</b> · "
                f"в кузнице: <b>{rw.get('in_foundry', 0)}</b> · "
                f"сетов собрано: <b>{rw.get('set_complete', 0)}</b> · "
                f"реликвий: <b>{inv.get('relic_count', 0)}</b> шт."
            )
        else:
            lines.append(
                "<b>Инвентарь:</b> <span style='color:#e0b060'>— пока нет данных</span>. "
                "Запусти AlecaFrame до Warframe — кэш подхватится автоматически, либо импортируй JSON."
            )
        if aleca:
            if aleca.get("running") and aleca.get("exists"):
                lines.append(
                    "&nbsp;&nbsp;<span style='color:#8a94a6'>слежу за кэшем AlecaFrame · "
                    f"доставлено обновлений: {aleca.get('delivered', 0)}</span>"
                )
            elif not aleca.get("exists"):
                lines.append(
                    "&nbsp;&nbsp;<span style='color:#8a94a6'>кэш AlecaFrame не найден "
                    "(lastData.dat)</span>"
                )
            elif aleca.get("last_error"):
                lines.append(
                    "&nbsp;&nbsp;<span style='color:#e59a8a'>кэш AlecaFrame: ошибка чтения "
                    f"({aleca.get('last_error')})</span>"
                )

        # --- overlay ---------------------------------------------------------
        if ov.get("enabled"):
            state = str(ov.get("state") or "idle")
            state_ru = {
                "idle": "ожидание экрана наград",
                "screen_open": "экран наград загружается…",
                "ready": "экран наград распознаётся / HUD показан",
            }.get(state, state)
            log_txt = "✓ слушаю EE.log" if ee.get("running") else "✗ EE.log не читается"
            if ee.get("running") and ee.get("dbwin"):
                log_txt = "✓ слушаю EE.log + DBWIN (без задержки)"
            if not ee.get("exists"):
                log_txt = "EE.log ещё не найден (запусти Warframe)"
            lines.append(f"<b>Оверлей:</b> {log_txt} · {state_ru}")
            if ov.get("relic_pool"):
                lines.append(
                    f"&nbsp;&nbsp;<span style='color:#8a94a6'>реликвий в пуле миссии: {ov.get('relic_pool')} "
                    f"· HUD {'видим' if ov.get('visible') else 'скрыт'}</span>"
                )
        else:
            lines.append("<b>Оверлей:</b> выключен в настройках")
        lines.append(
            f"<b>Рынок:</b> Warframe.Market · типичная онлайн-цена · "
            f"{'PC + crossplay' if mkt.get('crossplay') else 'только PC'} · TTL {mkt.get('ttl')} с"
        )
        if st.get("demo_active"):
            lines.append("<span style='color:#e0b060'>Демо-режим: показан HUD по скриншоту</span>")

        self._status_label.setText("<br>".join(lines))
        self._btn_launch.setEnabled(True)
        self._btn_demo.setEnabled(bool(ov.get("available")))
