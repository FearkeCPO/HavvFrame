"""Settings page, About page and the profile popover for the 0.3.0 user UI."""
from __future__ import annotations

import time
from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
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

        # mastery rank (0.4.9): just the rank — no bar, no «осталось N очков».
        # The old estimate came from XPInfo (item ranks) + intrinsics only; star-chart
        # nodes and junctions are not in the AlecaFrame payload, so the bar/remaining
        # numbers were misleading (the account MR 17 could show «just entered 17»).
        pc_row = QHBoxLayout()
        pc_cap = QLabel("Ранг мастерства")
        pc_cap.setObjectName("tileCaption")
        pc_row.addWidget(pc_cap)
        pc_row.addStretch(1)
        self._pc = QLabel("")
        self._pc.setStyleSheet(f"color: {theme.GOLD_BRIGHT}; font-weight: 600;")
        self._pc.setToolTip("Ранг мастерства аккаунта (PlayerLevel из AlecaFrame)")
        pc_row.addWidget(self._pc)
        lay.addLayout(pc_row)
        self._prime_line = QLabel("")
        self._prime_line.setObjectName("tileCaption")
        lay.addWidget(self._prime_line)

        self._stamp = QLabel("")
        self._stamp.setObjectName("tileCaption")
        lay.addWidget(self._stamp)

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
        self._pc.setText(f"MR {int(lvl)}" if lvl else "MR —")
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


# --------------------------------------------------------------------------- settings page
class SettingsPage(QWidget):
    """All app settings + service actions (moved from the old window)."""

    def __init__(self, controller: Any, window: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._window = window
        self._selfcheck_dialog: Optional[Any] = None
        # 0.5.0: settings tabs + Tesseract management state
        self._tab = "main"
        self._tab_buttons: dict[str, QPushButton] = {}
        self._panels: dict[str, QWidget] = {}
        self._tess_confirm = False
        self._tess_downloading = False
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
        try:
            sig = getattr(controller, "tesseract_done", None)
            if sig is not None:
                sig.connect(self._on_tesseract_done)
        except Exception:
            pass
        self.sync_from_config()

    #: 0.5.0: settings sections
    _TABS = [
        ("main", "Основные"),
        ("overlay", "Оверлей"),
        ("notify", "Оповещения"),
        ("ledger", "Инвентарь и учёт"),
        ("system", "Система"),
    ]

    @staticmethod
    def _hint(text: str) -> QLabel:
        lab = QLabel(text)
        lab.setObjectName("hint")
        lab.setWordWrap(True)
        return lab

    def _build(self, host: Optional[QWidget] = None) -> None:
        root = QVBoxLayout(host if host is not None else self)
        root.setContentsMargins(28, 22, 28, 18)
        root.setSpacing(10)

        title = QLabel("Настройки")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        # 0.5.0: «нормальные настройки» — четыре раздела вместо одной простыни.
        tab_row = QHBoxLayout()
        tab_row.setSpacing(2)
        for key, label in self._TABS:
            b = QPushButton(label)
            b.setObjectName("tab")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("active", key == self._tab)
            b.clicked.connect(lambda _=False, k=key: self.set_tab(k))
            self._tab_buttons[key] = b
            tab_row.addWidget(b)
        tab_row.addStretch(1)
        root.addLayout(tab_row)

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {theme.BORDER_SOFT}; border: none;")
        root.addWidget(line)

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 4, 0, 0)
        bl.setSpacing(0)
        for key, _label in self._TABS:
            panel = QWidget()
            panel.setObjectName("page")
            pl = QVBoxLayout(panel)
            pl.setContentsMargins(0, 6, 0, 0)
            pl.setSpacing(12)
            self._panels[key] = panel
            self._build_panel(key, pl)
            panel.setVisible(key == self._tab)
            bl.addWidget(panel)
        root.addWidget(body)

        root.addStretch(1)
        safety = QLabel(
            "Как это работает: EE.log, скриншот/OCR, HUD, публичный API Warframe.Market и локальный "
            "кэш AlecaFrame. Игра не изменяется — перехвата трафика и чтения памяти нет."
        )
        safety.setObjectName("hint")
        safety.setWordWrap(True)
        root.addWidget(safety)
        self._version_label = QLabel(
            f"v{__version__} · {getattr(controller_cfg(self._controller), 'market_ttl_seconds', 45)} с TTL цен"
        )
        self._version_label.setObjectName("muted")
        root.addWidget(self._version_label)

    def _build_panel(self, key: str, pl: QVBoxLayout) -> None:
        if key == "main":
            self._build_main_panel(pl)
        elif key == "overlay":
            self._build_overlay_panel(pl)
        elif key == "notify":
            self._build_notify_panel(pl)
        elif key == "ledger":
            self._build_ledger_panel(pl)
        else:
            self._build_system_panel(pl)

    # ---- Основные -----------------------------------------------------------
    def _build_main_panel(self, pl: QVBoxLayout) -> None:
        cfg = controller_cfg(self._controller)
        c = _card()
        l = QVBoxLayout(c)
        l.setContentsMargins(16, 12, 16, 12)
        l.setSpacing(8)
        l.addWidget(_section_title("БЫСТРЫЕ НАСТРОЙКИ"))
        self._autostart_cb = QCheckBox("Автозапуск HavvFrame при входе в Windows")
        self._autostart_cb.setChecked(bool(getattr(cfg, "autostart", False)))
        self._autostart_cb.toggled.connect(self._on_autostart_toggled)
        l.addWidget(self._autostart_cb)
        self._quick_overlay_cb = QCheckBox("Оверлей реликвий (EE.log + OCR)")
        self._quick_overlay_cb.setChecked(bool(getattr(cfg, "overlay_enabled", True)))
        self._quick_overlay_cb.toggled.connect(self._on_overlay_toggled)
        l.addWidget(self._quick_overlay_cb)
        self._quick_notif_cb = QCheckBox("Оповещения")
        self._quick_notif_cb.setChecked(bool(getattr(cfg, "notifications_enabled", True)))
        self._quick_notif_cb.toggled.connect(self._on_notif_toggled)
        l.addWidget(self._quick_notif_cb)
        self._quick_crossplay_cb = QCheckBox("Crossplay (консоли/мобильные — цены Warframe.Market)")
        self._quick_crossplay_cb.setChecked(bool(getattr(cfg, "crossplay", False)))
        self._quick_crossplay_cb.toggled.connect(self._on_crossplay_toggled)
        l.addWidget(self._quick_crossplay_cb)
        l.addWidget(
            self._hint(
                "Быстрые переключатели дублируют настройки из разделов «Оверлей», «Оповещения» и "
                "«Система» — меняй где удобнее, они синхронизированы. Здесь же будут появляться "
                "и другие основные настройки."
            )
        )
        pl.addWidget(c)
        pl.addStretch(1)

    # ---- Оверлей -------------------------------------------------------------
    def _build_overlay_panel(self, pl: QVBoxLayout) -> None:
        cfg = controller_cfg(self._controller)
        c1 = _card()
        l1 = QVBoxLayout(c1)
        l1.setContentsMargins(16, 12, 16, 12)
        l1.setSpacing(8)
        l1.addWidget(_section_title("ОВЕРЛЕЙ"))
        self._overlay_cb = QCheckBox("Оверлей реликвий (EE.log + OCR)")
        self._overlay_cb.setChecked(bool(getattr(cfg, "overlay_enabled", True)))
        self._overlay_cb.toggled.connect(self._on_overlay_toggled)
        l1.addWidget(self._overlay_cb)
        l1.addWidget(
            self._hint(
                "Показывает цены наград и дукаты поверх экрана Warframe. Выключишь — HUD скрыт, "
                "EE.log не читается (остальные разделы работают)."
            )
        )
        pl.addWidget(c1)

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
        l2.addWidget(
            self._hint("Эталонные px 2560×1440; на твоём разрешении масштабируется автоматически.")
        )
        pl.addWidget(c2)
        pl.addStretch(1)

    # ---- Оповещения ----------------------------------------------------------
    def _build_notify_panel(self, pl: QVBoxLayout) -> None:
        cfg = controller_cfg(self._controller)
        c = _card()
        l = QVBoxLayout(c)
        l.setContentsMargins(16, 12, 16, 12)
        l.setSpacing(8)
        l.addWidget(_section_title("ОПОВЕЩЕНИЯ"))
        self._notif_cb = QCheckBox("Оповещения HavvFrame")
        self._notif_cb.setChecked(bool(getattr(cfg, "notifications_enabled", True)))
        self._notif_cb.toggled.connect(self._on_notif_toggled)
        l.addWidget(self._notif_cb)
        l.addWidget(
            self._hint(
                "Информационные сообщения в сайдбаре (например, «Инвентарь обновлён», «Warframe.Market: "
                "ордер выставлен»). Ошибки показываются всегда, даже когда оповещения выключены."
            )
        )
        pl.addWidget(c)

        c2 = _card()
        l2 = QVBoxLayout(c2)
        l2.setContentsMargins(16, 12, 16, 12)
        l2.setSpacing(6)
        l2.addWidget(_section_title("СКОРО"))
        for label in (
            "Награды реликвий (новый ролик / кадр HUD)",
            "Warframe.Market: продажи и новые ордера",
            "Новые версии HavvFrame",
        ):
            cb = QCheckBox(label)
            cb.setEnabled(False)
            cb.setToolTip("Появится в будущих обновлениях")
            l2.addWidget(cb)
        l2.addWidget(
            self._hint("Тонкие настройки по типам оповещений появятся в будущих версиях.")
        )
        pl.addWidget(c2)
        pl.addStretch(1)

    # ---- Система -------------------------------------------------------------
    def _build_system_panel(self, pl: QVBoxLayout) -> None:
        cfg = controller_cfg(self._controller)

        # updates
        cu = _card()
        lu = QVBoxLayout(cu)
        lu.setContentsMargins(16, 12, 16, 12)
        lu.setSpacing(8)
        lu.addWidget(_section_title("ОБНОВЛЕНИЯ"))
        ur = QHBoxLayout()
        ur.setSpacing(6)
        self._btn_updates = QPushButton("Проверить обновления")
        self._btn_updates.setObjectName("ghost")
        self._btn_updates.clicked.connect(self._check_updates)
        ur.addWidget(self._btn_updates)
        ur.addStretch(1)
        lu.addLayout(ur)
        self._updates_label = QLabel(
            "Проверка обновлений — заглушка: в будущем будем смотреть GitHub Releases."
        )
        self._updates_label.setObjectName("hint")
        self._updates_label.setWordWrap(True)
        lu.addWidget(self._updates_label)
        pl.addWidget(cu)

        # OCR / Tesseract
        co = _card()
        lo = QVBoxLayout(co)
        lo.setContentsMargins(16, 12, 16, 12)
        lo.setSpacing(8)
        lo.addWidget(_section_title("OCR И TESSERACT"))
        self._winocr_label = QLabel("")
        self._winocr_label.setWordWrap(True)
        lo.addWidget(self._winocr_label)
        self._tess_label = QLabel("")
        self._tess_label.setWordWrap(True)
        lo.addWidget(self._tess_label)
        self._ocr_warn = QLabel("")
        self._ocr_warn.setWordWrap(True)
        self._ocr_warn.setStyleSheet(f"color: {theme.RED}; font-size: 12px; font-weight: 700;")
        self._ocr_warn.setVisible(False)
        lo.addWidget(self._ocr_warn)
        self._tess_cb = QCheckBox("Использовать Tesseract (запасной OCR)")
        self._tess_cb.setChecked(bool(getattr(cfg, "tesseract_enabled", True)))
        self._tess_cb.toggled.connect(self._on_tess_toggled)
        lo.addWidget(self._tess_cb)
        tr = QHBoxLayout()
        tr.setSpacing(6)
        self._btn_tess_download = QPushButton("Скачать Tesseract (~48 МБ)")
        self._btn_tess_download.setObjectName("ghost")
        self._btn_tess_download.setToolTip(
            "Скачает установщик Tesseract 5.4.0 (UB-Mannheim) и русскую модель (tessdata_fast)"
        )
        self._btn_tess_download.clicked.connect(self._tess_download_clicked)
        tr.addWidget(self._btn_tess_download)
        self._btn_tess_remove = QPushButton("Удалить Tesseract (~120 МБ)")
        self._btn_tess_remove.setObjectName("ghost")
        self._btn_tess_remove.setToolTip("Освободит ≈120 МБ; скачать обратно можно этой же кнопкой")
        self._btn_tess_remove.clicked.connect(self._tess_remove_clicked)
        tr.addWidget(self._btn_tess_remove)
        tr.addStretch(1)
        lo.addLayout(tr)
        self._tess_note = QLabel("")
        self._tess_note.setObjectName("hint")
        self._tess_note.setWordWrap(True)
        lo.addWidget(self._tess_note)
        lo.addWidget(
            self._hint(
                "Tesseract — запасной OCR, если в Windows нет русского языка OCR (ru-RU). Он вшит в "
                "сборку (~120 МБ). Можно удалить (место освободится) и скачать обратно: установщик "
                "UB-Mannheim 5.4.0 + rus.traineddata ставятся в папку данных HavvFrame. Выключатель "
                "Tesseract имеет смысл, только если Windows OCR найден."
            )
        )
        pl.addWidget(co)

        # game / crossplay
        cg = _card()
        lg = QVBoxLayout(cg)
        lg.setContentsMargins(16, 12, 16, 12)
        lg.setSpacing(8)
        lg.addWidget(_section_title("ИГРА"))
        g = QHBoxLayout()
        g.setSpacing(6)
        gl = QLabel("Папка Warframe:")
        gl.setObjectName("field")
        g.addWidget(gl)
        self._game_dir_edit = QLineEdit()
        self._game_dir_edit.setObjectName("field")
        self._game_dir_edit.setPlaceholderText("автоопределение (пусто = найти автоматически)")
        self._game_dir_edit.setText(str(getattr(cfg, "game_dir", "") or ""))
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
        lg.addLayout(g)
        lg.addWidget(
            self._hint("Где лежит Warframe.x64.exe. Применяется к кнопке «Запустить Warframe».")
        )
        cr = QHBoxLayout()
        cr.setSpacing(6)
        self._crossplay_cb = QCheckBox("Crossplay (консоли/мобильные — цены Warframe.Market)")
        self._crossplay_cb.setChecked(bool(getattr(cfg, "crossplay", False)))
        self._crossplay_cb.toggled.connect(self._on_crossplay_toggled)
        cr.addWidget(self._crossplay_cb)
        cr.addStretch(1)
        lg.addLayout(cr)
        pl.addWidget(cg)

        # service actions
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
        pl.addWidget(c3)

        # dev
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
        l4.addWidget(
            self._hint("Админ-панель открывается также по Ctrl+Shift+A из любого места окна.")
        )
        pl.addWidget(c4)

        pl.addStretch(1)
        self.refresh_system_status()

    # ------------------------------------------------------------------ 0.5.0 handlers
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

    @staticmethod
    def _set_cb(cb: Any, value: bool) -> None:
        try:
            if cb.isChecked() != bool(value):
                cb.blockSignals(True)
                cb.setChecked(bool(value))
                cb.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass

    def _refresh_toggles_from_config(self) -> None:
        cfg = controller_cfg(self._controller)
        fn = getattr(self._controller, "autostart_enabled", None)
        try:
            auto = bool(fn()) if callable(fn) else bool(getattr(cfg, "autostart", False))
        except Exception:  # noqa: BLE001
            auto = bool(getattr(cfg, "autostart", False))
        self._set_cb(self._autostart_cb, auto)
        ov = bool(getattr(cfg, "overlay_enabled", True))
        self._set_cb(self._overlay_cb, ov)
        self._set_cb(self._quick_overlay_cb, ov)
        nt = bool(getattr(cfg, "notifications_enabled", True))
        self._set_cb(self._notif_cb, nt)
        self._set_cb(self._quick_notif_cb, nt)
        cp = bool(getattr(cfg, "crossplay", False))
        self._set_cb(self._crossplay_cb, cp)
        self._set_cb(self._quick_crossplay_cb, cp)

    def _on_autostart_toggled(self, checked: bool) -> None:
        fn = getattr(self._controller, "set_autostart", None)
        if callable(fn):
            try:
                fn(bool(checked))
            except Exception:  # noqa: BLE001
                pass
        self._refresh_toggles_from_config()

    def _on_overlay_toggled(self, checked: bool) -> None:
        cfg = controller_cfg(self._controller)
        if bool(getattr(cfg, "overlay_enabled", True)) != bool(checked):
            fn = getattr(self._controller, "set_overlay_enabled", None)
            if callable(fn):
                try:
                    fn(bool(checked))
                except Exception:  # noqa: BLE001
                    pass
        self._refresh_toggles_from_config()

    def _on_crossplay_toggled(self, checked: bool) -> None:
        cfg = controller_cfg(self._controller)
        if bool(getattr(cfg, "crossplay", False)) != bool(checked):
            fn = getattr(self._controller, "set_crossplay", None)
            if callable(fn):
                try:
                    fn(bool(checked))
                except Exception:  # noqa: BLE001
                    pass
        self._refresh_toggles_from_config()

    def _on_notif_toggled(self, checked: bool) -> None:
        cfg = controller_cfg(self._controller)
        if bool(getattr(cfg, "notifications_enabled", True)) != bool(checked):
            fn = getattr(self._controller, "set_notifications_enabled", None)
            if callable(fn):
                try:
                    fn(bool(checked))
                except Exception:  # noqa: BLE001
                    pass
        self._refresh_toggles_from_config()

    def _on_tess_toggled(self, checked: bool) -> None:
        fn = getattr(self._controller, "set_tesseract_enabled", None)
        if callable(fn):
            try:
                fn(bool(checked))
            except Exception:  # noqa: BLE001
                pass
        self.refresh_system_status()

    # ---- Инвентарь и учёт (0.6.0 LedgerX) --------------------------------------
    def _build_ledger_panel(self, pl: QVBoxLayout) -> None:
        c = _card()
        l = QVBoxLayout(c)
        l.setContentsMargins(16, 12, 16, 12)
        l.setSpacing(8)
        l.addWidget(_section_title("ИНВЕНТАРЬ И УЧЁТ"))

        row = QHBoxLayout()
        row.setSpacing(8)
        cap = QLabel("Источник инвентаря:")
        cap.setObjectName("field")
        row.addWidget(cap)
        self._inv_mode_box = QComboBox()
        self._inv_mode_box.addItem("AlecaFrame — как раньше", "alecaframe")
        self._inv_mode_box.addItem("LedgerX — собственный учёт", "ledgerx")
        self._inv_mode_box.setToolTip(
            "Кто отвечает за инвентарь: AlecaFrame (её кэш) или LedgerX (наш учёт)."
        )
        self._inv_mode_box.currentIndexChanged.connect(self._on_inv_mode_changed)
        row.addWidget(self._inv_mode_box)
        row.addStretch(1)
        l.addLayout(row)

        self._ledger_cb = QCheckBox("Вести учёт LedgerX в фоне (рекомендуется)")
        self._ledger_cb.setChecked(True)
        self._ledger_cb.setToolTip(
            "LedgerX собирает данные всегда, даже когда активна AlecaFrame — "
            "чтобы переключение источника было мгновенным и без устаревших данных."
        )
        self._ledger_cb.toggled.connect(self._on_ledger_toggled)
        l.addWidget(self._ledger_cb)

        self._aleca_status_label = QLabel("")
        self._aleca_status_label.setWordWrap(True)
        l.addWidget(self._aleca_status_label)
        self._ledger_status_label = QLabel("")
        self._ledger_status_label.setWordWrap(True)
        l.addWidget(self._ledger_status_label)
        pl.addWidget(c)

        c2 = _card()
        l2 = QVBoxLayout(c2)
        l2.setContentsMargins(16, 12, 16, 12)
        l2.setSpacing(6)
        l2.addWidget(_section_title("ЧТО ТАКОЕ LEDGERX И ЗАЧЕМ ОН НУЖЕН"))
        for text in (
            "LedgerX — собственное ядро учёта HavvFrame. Оно хранит последний известный "
            "снимок инвентаря (из AlecaFrame или импорта) и ведёт журнал изменений: награды "
            "за релики из EE.log, сверку снимков. Пока AlecaFrame активна, LedgerX всё равно "
            "собирает данные в фоне — поэтому переключение источника мгновенное и ничего "
            "не устаревает.",
            "Зачем: если AlecaFrame сломается, отвалится, её удалят или она сменит формат — "
            "переключаешься на LedgerX и продолжаешь работать. Учёт идёт по последнему снимку "
            "+ событиям; часть операций (крафт, трейды, покупки) пока не учитывается — данные "
            "могут быть неполными.",
            "Автоопределение: если AlecaFrame не отвечает (файл не обновлялся 10 дн., ошибка "
            "чтения или файл не найден) — вверху окна появится баннер с кнопкой «Перейти на "
            "LedgerX». Выключить фоновый сбор можно чекбоксом выше — тогда LedgerX не пишет "
            "новые данные.",
        ):
            lab = QLabel(text)
            lab.setWordWrap(True)
            lab.setObjectName("hint")
            l2.addWidget(lab)
        pl.addWidget(c2)

        c3 = _card()
        l3 = QVBoxLayout(c3)
        l3.setContentsMargins(16, 12, 16, 12)
        l3.setSpacing(6)
        l3.addWidget(_section_title("ЖУРНАЛ LEDGERX"))
        self._ledger_events_label = QLabel("—")
        self._ledger_events_label.setWordWrap(True)
        self._ledger_events_label.setObjectName("hint")
        l3.addWidget(self._ledger_events_label)
        pl.addWidget(c3)

        # 0.7.0: «Сверка» — необъяснённые расхождения со снимком
        c4 = _card()
        l4 = QVBoxLayout(c4)
        l4.setContentsMargins(16, 12, 16, 12)
        l4.setSpacing(6)
        self._reconcile_title = _section_title("СВЕРКА")
        l4.addWidget(self._reconcile_title)
        l4.addWidget(
            self._hint(
                "Недостача: предметов в снимке меньше, чем по нашему учёту (награды/открытия "
                "реликов учтены, а реальность другая — например, крафт, продажа или трейд, "
                "которые пока не отслеживаются). Выбери причину и нажми «Применить» — строка "
                "уйдёт из списка, причина останется в журнале. Приход (лут/награды миссий) "
                "сюда не попадает — он пишется в журнал как «приход (лут/награда)»."
            )
        )
        self._reconcile_box = QVBoxLayout()
        self._reconcile_box.setSpacing(6)
        l4.addLayout(self._reconcile_box)
        pl.addWidget(c4)

        # 0.7.0: ручная правка количества
        c5 = _card()
        l5 = QVBoxLayout(c5)
        l5.setContentsMargins(16, 12, 16, 12)
        l5.setSpacing(6)
        l5.addWidget(_section_title("РУЧНАЯ ПРАВКА"))
        l5.addWidget(
            self._hint("Найди предмет и задай фактическое количество — LedgerX запишет это как событие «вручную».")
        )
        mrow = QHBoxLayout()
        mrow.setSpacing(6)
        self._manual_search = QLineEdit()
        self._manual_search.setObjectName("field")
        self._manual_search.setPlaceholderText("Поиск предмета: начни вводить название…")
        self._manual_search.textChanged.connect(self._on_manual_search_changed)
        mrow.addWidget(self._manual_search, 1)
        self._manual_qty = QSpinBox()
        self._manual_qty.setRange(0, 999999)
        self._manual_qty.setPrefix("Кол-во: ")
        mrow.addWidget(self._manual_qty)
        self._btn_manual_apply = QPushButton("Задать количество")
        self._btn_manual_apply.setObjectName("ghost")
        self._btn_manual_apply.clicked.connect(self._on_manual_apply)
        mrow.addWidget(self._btn_manual_apply)
        l5.addLayout(mrow)
        self._manual_results = QComboBox()
        self._manual_results.setVisible(False)
        self._manual_results.currentIndexChanged.connect(self._on_manual_pick)
        l5.addWidget(self._manual_results)
        pl.addWidget(c5)

        pl.addStretch(1)
        self._refresh_ledger_status()

    @staticmethod
    def _fmt_age(seconds: Any) -> str:
        try:
            s = float(seconds)
        except (TypeError, ValueError):
            return "?"
        if s < 60:
            return "только что"
        if s < 3600:
            return f"{int(s // 60)} мин назад"
        if s < 86400:
            return f"{int(s // 3600)} ч назад"
        return f"{int(s // 86400)} дн назад"

    def _refresh_ledger_status(self) -> None:
        try:
            fn = getattr(self._controller, "inventory_health", None)
            health = dict(fn() or {}) if callable(fn) else {}
        except Exception:  # noqa: BLE001
            health = {}
        mode = str(health.get("mode") or "alecaframe")
        try:
            idx = self._inv_mode_box.findData(mode)
            if idx >= 0 and idx != self._inv_mode_box.currentIndex():
                self._inv_mode_box.blockSignals(True)
                self._inv_mode_box.setCurrentIndex(idx)
                self._inv_mode_box.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass
        cfg = controller_cfg(self._controller)
        self._set_cb(self._ledger_cb, bool(getattr(cfg, "ledger_enabled", True)))

        aleca = health.get("alecaframe") or {}
        st = str(aleca.get("state") or "")
        age = aleca.get("age_s")
        if st == "ok":
            self._aleca_status_label.setText(
                f"AlecaFrame: свежая (обновлена {self._fmt_age(age)})"
            )
            self._aleca_status_label.setStyleSheet(f"color: {theme.GREEN}; font-weight: 600;")
        elif st == "missing":
            self._aleca_status_label.setText("AlecaFrame: не найдена (файл кэша отсутствует)")
            self._aleca_status_label.setStyleSheet(f"color: {theme.RED}; font-weight: 600;")
        elif st == "error":
            self._aleca_status_label.setText("AlecaFrame: ошибка чтения кэша (возможно, сменился формат)")
            self._aleca_status_label.setStyleSheet(f"color: {theme.RED}; font-weight: 600;")
        elif st == "stale":
            self._aleca_status_label.setText(
                f"AlecaFrame: не отвечает — данные старше {self._fmt_age(age)}"
            )
            self._aleca_status_label.setStyleSheet(f"color: {theme.RED}; font-weight: 600;")
        else:
            self._aleca_status_label.setText("AlecaFrame: состояние неизвестно")
            self._aleca_status_label.setStyleSheet(f"color: {theme.TEXT_DIM};")

        ledger = health.get("ledger") or {}
        items = int(ledger.get("items") or 0)
        events = int(ledger.get("events") or 0)
        snap_ts = ledger.get("last_snapshot_ts")
        enabled = bool(getattr(cfg, "ledger_enabled", True))
        if not enabled:
            self._ledger_status_label.setText("LedgerX: фоновый сбор выключен")
            self._ledger_status_label.setStyleSheet(f"color: {theme.TEXT_DIM}; font-weight: 600;")
        elif items:
            snap_txt = f" · снимок {self._fmt_ts(snap_ts)}" if snap_ts else ""
            active = " (активен)" if mode == "ledgerx" else ""
            self._ledger_status_label.setText(
                f"LedgerX: {items} позиций · событий {events}{snap_txt}{active}"
            )
            self._ledger_status_label.setStyleSheet(
                f"color: {theme.GREEN if mode == 'ledgerx' else theme.TEXT}; font-weight: 600;"
            )
        else:
            self._ledger_status_label.setText(
                "LedgerX: данных пока нет — появятся после первого снимка AlecaFrame или импорта"
            )
            self._ledger_status_label.setStyleSheet(f"color: {theme.TEXT_DIM}; font-weight: 600;")

        # журнал
        try:
            lst = getattr(self._controller, "ledger_status", None)
            st_data = dict(lst() or {}) if callable(lst) else {}
            recent = list(st_data.get("recent") or [])
        except Exception:  # noqa: BLE001
            recent = []
        if not recent:
            self._ledger_events_label.setText("— пока пусто")
        else:
            lines = []
            reasons = {
                "reward": "награда релика",
                "drop": "приход (лут/награда)",
                "relic_open": "открытие релика",
                "craft_start": "крафт (старт)",
                "craft_claim": "крафт (готово)",
                "sale": "продажа WFM",
                "snapshot": "сверка снимка",
                "manual": "вручную",
                "craft": "крафт",
                "sale": "продажа",
                "trade": "трейд",
                "other": "прочее",
            }
            for e in recent[:5]:
                try:
                    ts = float(e.get("ts") or 0)
                    clock = time.strftime("%H:%M", time.localtime(ts)) if ts else "--:--"
                    d = int(e.get("delta") or 0)
                    sign = "+" if d > 0 else "−"
                    ref = str(e.get("ref") or "")
                    name = ref.rsplit("/", 1)[-1] or ref
                    why = reasons.get(str(e.get("reason") or ""), str(e.get("reason") or ""))
                    lines.append(f"{clock} · {sign}{abs(d)} {name} · {why}")
                except Exception:  # noqa: BLE001
                    continue
            self._ledger_events_label.setText("\n".join(lines) or "—")
        try:
            self._refresh_reconcile()
        except Exception:  # noqa: BLE001
            pass

    def _refresh_reconcile(self) -> None:
        rows: list[dict[str, Any]] = []
        fn = getattr(self._controller, "reconcile_list", None)
        if callable(fn):
            try:
                rows = list(fn(limit=8) or [])
            except Exception:  # noqa: BLE001
                rows = []
        total = len(rows)
        try:
            stfn = getattr(self._controller, "ledger_status", None)
            st = dict(stfn() or {}) if callable(stfn) else {}
            if st.get("unresolved") is not None:
                total = int(st.get("unresolved") or 0)
        except Exception:  # noqa: BLE001
            pass
        sig = (total, tuple((r.get("id"), r.get("delta"), r.get("reason")) for r in rows))
        if sig == getattr(self, "_reconcile_sig", None):
            return
        self._reconcile_sig = sig
        try:
            while self._reconcile_box.count():
                it = self._reconcile_box.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.deleteLater()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._reconcile_title.setText(f"СВЕРКА ({total})" if total else "СВЕРКА")
        except Exception:  # noqa: BLE001
            pass
        if not rows:
            empty = QLabel("— расхождений нет")
            empty.setObjectName("hint")
            self._reconcile_box.addWidget(empty)
            return
        if total > len(rows):
            more = QLabel(f"показаны первые {len(rows)} из {total}")
            more.setObjectName("hint")
            self._reconcile_box.addWidget(more)
        neg_opts = [("craft", "крафт"), ("sale", "продажа"), ("trade", "трейд"), ("other", "другое")]
        pos_opts = [("reward", "награда"), ("trade", "трейд/подарок"), ("other", "другое")]
        for e in rows:
            try:
                d = int(e.get("delta") or 0)
                ts = float(e.get("ts") or 0)
                clock = time.strftime("%d.%m %H:%M", time.localtime(ts)) if ts else "?"
                name = str(e.get("name") or e.get("ref") or "")
                sign = "+" if d > 0 else "−"
                rw = QWidget()
                hl = QHBoxLayout(rw)
                hl.setContentsMargins(0, 0, 0, 0)
                hl.setSpacing(6)
                lab = QLabel(f"{sign}{abs(d)} · {name} · {clock}")
                lab.setStyleSheet(f"color: {theme.TEXT};")
                hl.addWidget(lab, 1)
                cb = QComboBox()
                for code, label in (pos_opts if d > 0 else neg_opts):
                    cb.addItem(label, code)
                hl.addWidget(cb)
                btn = QPushButton("Применить")
                btn.setObjectName("ghost")
                btn.clicked.connect(
                    lambda _=False, eid=e.get("id"), box=cb: self._on_reconcile_apply(eid, box)
                )
                hl.addWidget(btn)
                self._reconcile_box.addWidget(rw)
            except Exception:  # noqa: BLE001
                continue

    def _on_reconcile_apply(self, event_id: Any, box: Any) -> None:
        try:
            reason = box.currentData()
        except Exception:  # noqa: BLE001
            reason = "other"
        fn = getattr(self._controller, "resolve_reconcile", None)
        if callable(fn) and event_id is not None:
            try:
                fn(int(event_id), str(reason or "other"))
            except Exception:  # noqa: BLE001
                pass
        self._reconcile_sig = None
        self._refresh_ledger_status()

    def _on_manual_search_changed(self, text: str) -> None:
        fn = getattr(self._controller, "ledger_search_items", None)
        results: list[dict[str, Any]] = []
        if callable(fn) and len(str(text or "").strip()) >= 2:
            try:
                results = list(fn(str(text)) or [])
            except Exception:  # noqa: BLE001
                results = []
        try:
            self._manual_results.blockSignals(True)
            self._manual_results.clear()
            for r in results:
                self._manual_results.addItem(f"{r.get('name')} — сейчас {r.get('qty', 0)}", r.get("ref"))
            self._manual_results.blockSignals(False)
            self._manual_results.setVisible(bool(results))
            if results:
                self._manual_pick(0)
        except Exception:  # noqa: BLE001
            pass

    def _manual_pick(self, index: int) -> None:
        try:
            self._on_manual_pick_index(index)
        except Exception:  # noqa: BLE001
            pass

    def _on_manual_pick_index(self, index: int) -> None:
        try:
            ref = self._manual_results.itemData(index)
            if not ref:
                return
            # текущее количество — из текста «— сейчас N»
            txt = self._manual_results.itemText(index)
            cur = 0
            try:
                cur = int(txt.rsplit("сейчас ", 1)[1])
            except Exception:  # noqa: BLE001
                cur = 0
            self._manual_qty.blockSignals(True)
            self._manual_qty.setValue(cur)
            self._manual_qty.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass

    def _on_manual_pick(self, index: int) -> None:
        self._on_manual_pick_index(index)

    def _on_manual_apply(self) -> None:
        try:
            ref = self._manual_results.currentData()
        except Exception:  # noqa: BLE001
            ref = None
        if not ref:
            return
        fn = getattr(self._controller, "manual_set_qty", None)
        if callable(fn):
            try:
                fn(str(ref), int(self._manual_qty.value()))
            except Exception:  # noqa: BLE001
                pass
        self._manual_search.setText("")
        self._manual_results.setVisible(False)
        self._refresh_ledger_status()

    @staticmethod
    def _fmt_ts(ts: Any) -> str:
        try:
            return time.strftime("%d.%m %H:%M", time.localtime(float(ts)))
        except (TypeError, ValueError):
            return "?"

    def _on_inv_mode_changed(self, index: int) -> None:
        try:
            mode = self._inv_mode_box.itemData(index)
        except Exception:  # noqa: BLE001
            mode = None
        if not mode:
            return
        fn = getattr(self._controller, "set_inventory_mode", None)
        if callable(fn):
            try:
                fn(str(mode))
            except Exception:  # noqa: BLE001
                pass
        self._refresh_ledger_status()

    def _on_ledger_toggled(self, checked: bool) -> None:
        fn = getattr(self._controller, "set_ledger_enabled", None)
        if callable(fn):
            try:
                fn(bool(checked))
            except Exception:  # noqa: BLE001
                pass
        self._refresh_ledger_status()

    # ---- OCR / Tesseract status ------------------------------------------------
    def refresh_system_status(self) -> None:
        st: dict[str, Any] = {}
        fn = getattr(self._controller, "tesseract_status", None)
        if callable(fn):
            try:
                st = dict(fn() or {})
            except Exception:  # noqa: BLE001
                st = {}
        win_ocr = bool(st.get("windows_ocr"))
        installed = bool(st.get("installed"))
        enabled = bool(st.get("enabled", True))
        try:
            size = float(st.get("size_mb") or 0.0)
        except (TypeError, ValueError):
            size = 0.0
        if win_ocr:
            self._winocr_label.setText("Windows OCR (ru-RU): установлен")
            self._winocr_label.setStyleSheet(f"color: {theme.GREEN}; font-weight: 600;")
        else:
            self._winocr_label.setText(
                "Windows OCR (ru-RU): НЕ УСТАНОВЛЕН — русского языка OCR в Windows нет"
            )
            self._winocr_label.setStyleSheet(f"color: {theme.RED}; font-weight: 700;")
        size_txt = f"{size:.0f} МБ" if size >= 1 else "≈120 МБ"
        if not installed:
            self._tess_label.setText("Tesseract: не установлен")
            self._tess_label.setStyleSheet(
                f"color: {theme.RED if not win_ocr else theme.TEXT_DIM}; font-weight: 600;"
            )
        elif not enabled:
            self._tess_label.setText(f"Tesseract: установлен ({size_txt}), выключен")
            self._tess_label.setStyleSheet(f"color: {theme.TEXT_DIM}; font-weight: 600;")
        else:
            self._tess_label.setText(f"Tesseract: установлен ({size_txt}), включён")
            self._tess_label.setStyleSheet(f"color: {theme.GREEN}; font-weight: 600;")
        self._set_cb(self._tess_cb, bool(enabled and installed))
        self._tess_cb.setEnabled(bool(installed))
        self._btn_tess_download.setVisible(not installed)
        self._btn_tess_remove.setVisible(installed)
        if not self._tess_downloading:
            self._btn_tess_download.setEnabled(True)
            self._btn_tess_download.setText("Скачать Tesseract (~48 МБ)")
        # красное предупреждение, если OCR недоступен вовсе
        if not (win_ocr or (installed and enabled)):
            if not win_ocr and not installed:
                warn = (
                    "Распознавание наград недоступно: Windows OCR (ru-RU) не найден, Tesseract не "
                    "установлен. Скачай Tesseract кнопкой ниже или добавь русский язык OCR в Windows."
                )
            else:
                warn = (
                    "Распознавание наград недоступно: Windows OCR (ru-RU) не найден, а Tesseract "
                    "выключен. Включи Tesseract или установи русский язык OCR в Windows."
                )
            self._ocr_warn.setText(warn)
            self._ocr_warn.setVisible(True)
        else:
            self._ocr_warn.setVisible(False)

    def _tess_remove_clicked(self) -> None:
        if not getattr(self, "_tess_confirm", False):
            self._tess_confirm = True
            try:
                self._btn_tess_remove.setText("Точно удалить Tesseract?")
            except Exception:  # noqa: BLE001
                pass
            return
        self._tess_confirm = False
        fn = getattr(self._controller, "remove_tesseract", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        try:
            self._btn_tess_remove.setText("Удалить Tesseract (~120 МБ)")
        except Exception:  # noqa: BLE001
            pass
        self.refresh_system_status()

    def _tess_download_clicked(self) -> None:
        if getattr(self, "_tess_downloading", False):
            return
        fn = getattr(self._controller, "download_tesseract", None)
        if not callable(fn):
            return
        self._tess_downloading = True
        self._btn_tess_download.setEnabled(False)
        self._btn_tess_download.setText("Скачиваю Tesseract… (~48 МБ)")
        try:
            self._tess_note.setText("Скачиваю и устанавливаю Tesseract — это может занять пару минут…")
        except Exception:  # noqa: BLE001
            pass
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            self._tess_downloading = False
            self._btn_tess_download.setEnabled(True)
            self._btn_tess_download.setText("Скачать Tesseract (~48 МБ)")
            self._tess_note.setText(f"Не удалось запустить загрузку: {exc}")
            return

    def _on_tesseract_done(self, ok: bool) -> None:
        self._tess_downloading = False
        try:
            self._btn_tess_download.setEnabled(True)
            self._btn_tess_download.setText("Скачать Tesseract (~48 МБ)")
        except Exception:  # noqa: BLE001
            pass
        try:
            self._tess_note.setText(
                "Tesseract установлен — скачивание завершено." if ok else
                "Скачать Tesseract не удалось — подробности в сообщении об ошибке."
            )
        except Exception:  # noqa: BLE001
            pass
        self.refresh_system_status()

    def _check_updates(self) -> None:
        self._updates_label.setText("Проверяю…")
        QTimer.singleShot(450, self._updates_done)

    def _updates_done(self) -> None:
        self._updates_label.setText(
            f"Установлена версия {__version__}. Автопроверка обновлений появится в одном из следующих "
            "обновлений (GitHub Releases)."
        )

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
            # 0.5.0: mirrors in «Основные» + OCR/Tesseract state
            self._refresh_toggles_from_config()
            self.refresh_system_status()
            # 0.6.0: LedgerX status + journal
            self._refresh_ledger_status()
        except Exception:
            pass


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
