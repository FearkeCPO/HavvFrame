"""Offscreen UI smoke tests for v0.1.1: settings, self-check dialog, About, logs."""
from __future__ import annotations

from havvframe import __version__
from havvframe.core.config import HUD_OFFSET_MAX, HUD_OFFSET_MIN, AppConfig
from havvframe.ui.dialogs import (
    ABOUT_CHANGELOG,
    ABOUT_SAFETY,
    format_checks_html,
    format_level_mark,
    format_summary,
)

SAMPLE_CHECKS = [
    {
        "id": "catalog",
        "title": "Каталог предметов",
        "ok": True,
        "level": "ok",
        "detail": "предметов: 4009, наград реликвий: 618",
        "hint": "",
    },
    {
        "id": "alecaframe",
        "title": "Кэш AlecaFrame",
        "ok": False,
        "level": "warn",
        "detail": "кэш AlecaFrame не найден — пометок не будет",
        "hint": "Запусти AlecaFrame и войди в игру",
    },
    {
        "id": "ocr",
        "title": "Windows OCR (ru-RU)",
        "ok": False,
        "level": "fail",
        "detail": "язык ru-RU не найден",
        "hint": "Добавь русский язык в параметрах Windows",
    },
]


# ---------------------------------------------------------------------------
# Pure formatting helpers
# ---------------------------------------------------------------------------
def test_format_helpers():
    assert format_level_mark("ok") == "✓"
    assert format_level_mark("warn") == "⚠"
    assert format_level_mark("fail") == "✗"
    assert format_level_mark("???") == "•"

    html_text = format_checks_html(SAMPLE_CHECKS)
    # 0.8.0 (W6): текстовые метки ОК/ВНИМАНИЕ/ОШИБКА и «Совет: …» вместо глифов ✓/⚠/✗/→.
    assert ">ОК</span>" in html_text and "Каталог предметов" in html_text
    assert ">ВНИМАНИЕ</span>" in html_text and "Кэш AlecaFrame" in html_text
    assert ">ОШИБКА</span>" in html_text and "Windows OCR (ru-RU)" in html_text
    assert "Совет: Запусти AlecaFrame и войди в игру" in html_text
    assert "Совет: Добавь русский язык" in html_text
    assert "✓" not in html_text and "⚠" not in html_text and "✗" not in html_text
    assert "→" not in html_text
    assert "4009" in html_text
    assert format_checks_html([]).startswith("<span")

    # HTML is escaped (check titles/details/hints are plain data from selfcheck).
    evil = [
        {
            "id": "x",
            "title": "<script>alert(1)</script>",
            "ok": False,
            "level": "warn",
            "detail": "a & b <i>",
            "hint": "<b>hint</b>",
        }
    ]
    escaped = format_checks_html(evil)
    assert "<script>" not in escaped
    assert "&lt;script&gt;" in escaped
    assert "&lt;b&gt;hint&lt;/b&gt;" in escaped
    assert "a &amp; b &lt;i&gt;" in escaped

    assert format_summary([]) == "Проверка не выполнялась"
    assert "Есть проблемы" in format_summary(SAMPLE_CHECKS)
    assert "1 ошибка" in format_summary(SAMPLE_CHECKS)
    assert "1 предупреждение" in format_summary(SAMPLE_CHECKS)
    assert "1 ОК" in format_summary(SAMPLE_CHECKS)

    warn_only = [SAMPLE_CHECKS[0], SAMPLE_CHECKS[1]]
    assert "Почти готово" in format_summary(warn_only)
    ok_only = [SAMPLE_CHECKS[0]]
    assert "Всё готово" in format_summary(ok_only)


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------
def test_main_window_has_settings_and_v011_buttons(window, fake_controller):
    assert window.windowTitle() == "HavvFrame"
    for attr in (
        "_game_dir_edit",
        "_btn_game_browse",
        "_btn_game_autodetect",
        "_hud_x_spin",
        "_hud_y_spin",
        "_btn_hud_reset",
        "_btn_selfcheck",
        "_btn_logs",
        "_btn_about",
        "_crossplay_cb",
        "_overlay_cb",
        "_btn_launch",
        "_btn_demo",
    ):
        assert hasattr(window, attr), attr
    assert window._game_dir_edit.objectName() == "gameDirEdit"
    assert window._btn_selfcheck.objectName() == "btnSelfcheck"
    assert window._hud_x_spin.objectName() == "hudOffsetX"
    assert window._hud_y_spin.objectName() == "hudOffsetY"
    assert window._hud_x_spin.minimum() == HUD_OFFSET_MIN
    assert window._hud_x_spin.maximum() == HUD_OFFSET_MAX
    assert window._hud_x_spin.suffix() == " px"
    assert window._btn_selfcheck.text() == "Проверить готовность"
    assert window._btn_about.text() == "О программе"
    assert "логов" in window._btn_logs.text().lower()
    # Defaults reflect AppConfig: empty folder, zero HUD offset.
    assert window._game_dir_edit.text() == ""
    assert window._hud_x_spin.value() == 0 and window._hud_y_spin.value() == 0
    assert window._hud_x_spin.prefix() == "X: " and window._hud_y_spin.prefix() == "Y: "
    # Status is rendered (inventory line present even with no data).
    assert "Инвентарь" in window._status_label.text()


def test_settings_reflect_external_config_changes(window, fake_controller, qapp):
    fake_controller.config = AppConfig(
        game_dir=r"D:\Games\Warframe", hud_offset_x=30, hud_offset_y=-15
    )
    window._refresh()
    qapp.processEvents()
    assert window._game_dir_edit.text() == r"D:\Games\Warframe"
    assert window._hud_x_spin.value() == 30
    assert window._hud_y_spin.value() == -15
    # Syncing widgets must NOT write the config back / call the controller.
    assert not any(call[0] in ("set_game_dir", "set_hud_offset") for call in fake_controller.calls)


def test_editing_game_dir_calls_controller(window, fake_controller):
    window._game_dir_edit.setText(r"D:\Games\Warframe")
    window._game_dir_edit.editingFinished.emit()
    assert ("set_game_dir", r"D:\Games\Warframe") in fake_controller.calls
    assert fake_controller.config.game_dir == r"D:\Games\Warframe"
    # Clearing the field means "auto-detect".
    window._game_dir_edit.setText("")
    window._game_dir_edit.editingFinished.emit()
    assert ("set_game_dir", "") in fake_controller.calls
    assert fake_controller.config.game_dir == ""


def test_browse_game_dir_sets_field_and_controller(window, fake_controller, monkeypatch, tmp_path, qapp):
    picked = tmp_path / "Warframe"
    picked.mkdir()

    class _FakeFileDialog:
        @staticmethod
        def getExistingDirectory(*args, **kwargs):
            return str(picked)

    monkeypatch.setattr("havvframe.ui.admin_window.QFileDialog", _FakeFileDialog)
    window._btn_game_browse.click()
    qapp.processEvents()
    assert window._game_dir_edit.text() == str(picked)
    assert ("set_game_dir", str(picked)) in fake_controller.calls

    # Cancelled dialog leaves everything untouched.
    fake_controller.calls.clear()
    _FakeFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: "")
    window._btn_game_browse.click()
    assert fake_controller.calls == []


def test_autodetect_game_dir(window, fake_controller, tmp_path, qapp):
    found = str(tmp_path / "AutoWarframe")
    fake_controller.autodetect_result = found
    window._btn_game_autodetect.click()
    qapp.processEvents()
    assert ("autodetect_game_dir",) in fake_controller.calls
    assert window._game_dir_edit.text() == found

    # Not found: field stays as it was, controller was still asked.
    fake_controller.autodetect_result = None
    window._game_dir_edit.setText(r"D:\Manual\Warframe")
    window._btn_game_autodetect.click()
    qapp.processEvents()
    assert window._game_dir_edit.text() == r"D:\Manual\Warframe"


def test_hud_offset_spinboxes_call_controller_and_reset(window, fake_controller):
    window._hud_x_spin.setValue(25)
    assert fake_controller.config.hud_offset_x == 25
    window._hud_y_spin.setValue(-10)
    assert fake_controller.config.hud_offset_y == -10
    assert ("set_hud_offset", 25, -10) in fake_controller.calls
    assert ("set_hud_offset", 25, 0) in fake_controller.calls

    window._btn_hud_reset.click()
    assert window._hud_x_spin.value() == 0 and window._hud_y_spin.value() == 0
    assert fake_controller.config.hud_offset_x == 0
    assert fake_controller.config.hud_offset_y == 0
    assert fake_controller.calls[-1] == ("set_hud_offset", 0, 0)

    # Range is clamped by the widget.
    window._hud_x_spin.setValue(999999)
    assert window._hud_x_spin.value() == HUD_OFFSET_MAX
    fake_controller.config.hud_offset_y = -999999  # not reachable via widget
    window._hud_y_spin.setValue(-999999)
    assert window._hud_y_spin.value() == HUD_OFFSET_MIN


def test_selfcheck_button_opens_dialog_shows_results_and_retries(
    window, fake_controller, qapp, wait_until
):
    window.show()
    fake_controller.selfcheck_checks = list(SAMPLE_CHECKS)
    window._btn_selfcheck.click()
    qapp.processEvents()
    dlg = window._selfcheck_dialog
    assert dlg is not None
    assert dlg.isVisible()
    assert fake_controller.selfcheck_calls == 1
    assert dlg.checks == SAMPLE_CHECKS
    summary = dlg._summary_label.text()
    assert "Есть проблемы" in summary
    assert "1 ошибка" in summary and "1 ОК" in summary
    body = dlg._content_label.text()
    assert ">ОК</span>" in body and "Каталог предметов" in body
    assert ">ВНИМАНИЕ</span>" in body and "Кэш AlecaFrame" in body
    assert ">ОШИБКА</span>" in body and "Windows OCR (ru-RU)" in body
    assert "Совет: Запусти AlecaFrame и войди в игру" in body
    assert "Совет: Добавь русский язык" in body
    assert "✓" not in body and "⚠" not in body and "✗" not in body and "→" not in body
    assert dlg.property("overall_level") == "fail"
    assert dlg._retry_button.isEnabled()

    # Retry asks again and renders the fresh (now all-ok) results.
    fake_controller.selfcheck_checks = [SAMPLE_CHECKS[0]]
    dlg._retry_button.click()
    qapp.processEvents()
    assert fake_controller.selfcheck_calls == 2
    assert dlg.checks == [SAMPLE_CHECKS[0]]
    assert "Всё готово" in dlg._summary_label.text()
    assert dlg.property("overall_level") == "ok"
    assert dlg._retry_button.isEnabled()

    # Re-opening reuses the same dialog and runs a fresh check.
    window._btn_selfcheck.click()
    qapp.processEvents()
    assert window._selfcheck_dialog is dlg
    assert fake_controller.selfcheck_calls == 3
    dlg.close()


def test_selfcheck_dialog_handles_empty_and_async_results(window, fake_controller, qapp):
    """No synchronous emit: running state, then results arrive on selfcheck_done."""
    from havvframe.ui.dialogs import SelfCheckDialog

    calls: list[int] = []

    class _DummySignal:
        def connect(self, fn):
            self._fn = fn

    class _SlowController:
        def run_selfcheck(self):
            calls.append(1)  # results arrive later

        selfcheck_done = _DummySignal()

    ctrl = _SlowController()
    dlg = SelfCheckDialog(ctrl, window)
    dlg.start()
    assert dlg.is_running is True
    assert dlg._retry_button.isEnabled() is False
    assert "Проверяем" in dlg._summary_label.text()
    assert calls == [1]
    # Results arrive asynchronously (simulating the app's queued signal).
    dlg._on_results([SAMPLE_CHECKS[0]])
    assert dlg.is_running is False
    assert dlg._retry_button.isEnabled() is True
    assert dlg.checks == [SAMPLE_CHECKS[0]]
    dlg.close()


def test_about_button_opens_about_dialog(window, qapp):
    from PySide6.QtWidgets import QLabel

    assert window._about_dialog is None
    window._btn_about.click()
    qapp.processEvents()
    dlg = window._about_dialog
    assert dlg is not None and dlg.isVisible()
    assert f"версия {__version__}" in dlg.version_text
    # 0.8.0 (B7/S12): канон «Что нового» — текущий выпуск, один список с About-страницей.
    assert f"v{__version__}" in dlg.changelog_text
    # 0.8.3: заголовок версии динамический — привязан к __version__, не к «v0.8.0».
    assert f"ЧТО НОВОГО В v{__version__}" in dlg.changelog_text
    # 0.9.0: «Что нового» закреплено за стабильным релизом, а не за бетой или 0.8.x.
    assert "v0.9.0" in dlg.changelog_text
    assert "LedgerX — самостоятельный учёт" in dlg.changelog_text
    assert "LedgerX: типизированные операции" in dlg.changelog_text
    assert "OCR: сканер инвентаря и реликвий" in dlg.changelog_text
    assert "Полный реестр предметов" in dlg.changelog_text
    assert "вкладка «Моды»" in dlg.changelog_text
    assert "уже открытого экрана" in dlg.changelog_text
    # бета-пункты заменены, а не дописаны к новым.
    assert "Ссылки на GitHub Releases теперь кликабельные" not in dlg.changelog_text
    assert "неполный ответ по рангам" not in dlg.changelog_text
    assert "У неактивных чипов-фильтров снова видна нижняя рамка" not in dlg.changelog_text
    # 0.8.3: старые пункты «Что нового» заменены, а не дописаны к новым.
    assert "Мистификаторы: цены по рангу" not in dlg.changelog_text
    assert "Максимальные и немаксимальные мистификаторы" not in dlg.changelog_text
    assert "Продажа мистиков: в ордер уходят ранг" not in dlg.changelog_text
    assert "Настройки: табы и шапка остаются на месте" not in dlg.changelog_text
    assert "Реликвии: при сортировке по золоту/серебру/бронзе" not in dlg.changelog_text
    assert "Мои ордера: поиск по русскому и английскому названию" not in dlg.changelog_text
    assert "Приветствие: без системной рамки" not in dlg.changelog_text
    assert "Вместо «Демо HUD» — проверка AlecaFrame" not in dlg.changelog_text
    assert "HUD и демо перерисованы в новом стиле" not in dlg.changelog_text
    assert "Реликвии открываются на «Моих реликвиях»" not in dlg.changelog_text
    assert "Новый облик" not in dlg.changelog_text
    assert "Журнал учёта" not in dlg.changelog_text
    for item in ABOUT_CHANGELOG:
        assert item in dlg.changelog_text
    assert "Один экземпляр" not in dlg.changelog_text
    texts = "\n".join(label.text() for label in dlg.findChildren(QLabel))
    assert ABOUT_SAFETY in texts
    assert "Безопасный режим" in texts
    assert "Digital Extremes" in texts
    assert len(ABOUT_CHANGELOG) == 6
    dlg.close()
    # Re-opening reuses the dialog.
    window._btn_about.click()
    qapp.processEvents()
    assert window._about_dialog is dlg
    dlg.close()


def test_logs_button_calls_controller(window, fake_controller):
    window._btn_logs.click()
    assert ("open_logs_dir",) in fake_controller.calls


def test_notice_and_error_messages_update_label(window, fake_controller, qapp):
    fake_controller.emit_notice("Папка Warframe сохранена")
    qapp.processEvents()
    assert window._notice_label.text() == "Папка Warframe сохранена"
    assert window._notice_label.objectName() == "notice"
    fake_controller.emit_error("Steam не запущен")
    qapp.processEvents()
    assert window._notice_label.text() == "Steam не запущен"
    assert window._notice_label.objectName() == "error"


def test_other_buttons_still_wired(window, fake_controller):
    window._btn_launch.click()
    window._btn_demo.click()
    assert ("launch_game",) in fake_controller.calls
    assert ("run_demo",) in fake_controller.calls
    window._crossplay_cb.setChecked(True)
    window._overlay_cb.setChecked(False)
    assert ("set_crossplay", True) in fake_controller.calls
    assert ("set_overlay_enabled", False) in fake_controller.calls


# --------------------------------------------------------------------------- M1: ссылка GitHub Releases
def test_m1_about_dialog_releases_link(qapp, monkeypatch):
    """M1: в AboutDialog появилась #linkBtn «GitHub Releases»; старые проверки целы."""
    from PySide6.QtCore import QUrl
    from PySide6.QtWidgets import QLabel

    from havvframe.core.links import RELEASES_URL
    from havvframe.ui import dialogs as dialogs_mod
    from havvframe.ui.dialogs import AboutDialog

    opened = []

    class _FakeDesktopServices:
        @staticmethod
        def openUrl(url):  # noqa: N802 - имя API Qt
            opened.append(url)
            return True

    monkeypatch.setattr(dialogs_mod, "QDesktopServices", _FakeDesktopServices)

    dlg = AboutDialog()
    try:
        btn = dlg._btn_releases
        assert btn.objectName() == "linkBtn"
        assert btn.text() == "GitHub Releases"
        assert btn.toolTip() == RELEASES_URL
        btn.click()
        assert [url.toString() for url in opened] == [QUrl(RELEASES_URL).toString()]
        # старые проверки AboutDialog после добавления ссылки не сломаны
        assert len(ABOUT_CHANGELOG) == 6
        assert f"v{__version__}" in dlg.changelog_text
        for item in ABOUT_CHANGELOG:
            assert item in dlg.changelog_text
        texts = "\n".join(label.text() for label in dlg.findChildren(QLabel))
        assert ABOUT_SAFETY in texts
    finally:
        dlg.close()
        dlg.deleteLater()
        qapp.processEvents()
