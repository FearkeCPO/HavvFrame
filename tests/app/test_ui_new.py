"""Offscreen smoke tests for the 0.3.0 user UI (sidebar shell, pages, admin access)."""
from __future__ import annotations

import pytest

from havvframe import __version__


@pytest.fixture
def new_window(qapp, fake_controller):
    from havvframe.ui.main_window import MainWindow

    win = MainWindow(fake_controller)
    yield win
    try:
        win._refresh_timer.stop()
        if win._profile_popup is not None:
            win._profile_popup.hide()
        if win._admin_window is not None:
            win._admin_window._refresh_timer.stop()
            win._admin_window.hide()
            win._admin_window.deleteLater()
        win.hide()
        win.deleteLater()
        qapp.processEvents()
    except Exception:  # noqa: BLE001
        pass


def test_new_window_shell_and_navigation(new_window):
    w = new_window
    assert w.windowTitle() == "HavvFrame"
    assert w.width() >= 1000 and w.height() >= 660
    for key in ("inventory", "relics", "settings", "about"):
        assert key in w._pages
        assert w._nav_buttons.get(key) is not None
    assert w._btn_launch.text().startswith("▶")
    assert "Запустить Warframe" in w._btn_launch.text()
    for key in ("relics", "settings", "about", "inventory"):
        w.show_page(key)
        assert w._current == key
        assert bool(w._nav_buttons[key].property("active")) is True
    # the launch button is wired to the controller
    w._btn_launch.click()
    assert ("launch_game",) in w._controller.calls


def test_profile_chip_and_popup(new_window):
    w = new_window
    assert "MR" in w._user_chip.text()
    w._show_profile()
    pop = w._profile_popup
    assert pop is not None
    assert pop._vals["endo"].text() == "—"
    assert pop._name.text() != ""
    assert "MR" in pop._pc.text()
    assert pop._prime_line.text().startswith("Прайм-сетов")
    assert "мастерств" in pop._pc_note.text() or "опыте" in pop._pc_note.text()
    assert pop._vals["platinum"].text() != ""
    pop.hide()


def test_settings_page_reflects_config(new_window, fake_controller):
    w = new_window
    page = w._settings_page
    w.show_page("settings")
    assert page._crossplay_cb.isChecked() is False
    page._crossplay_cb.setChecked(True)
    assert ("set_crossplay", True) in fake_controller.calls
    page._overlay_cb.setChecked(False)
    assert ("set_overlay_enabled", False) in fake_controller.calls
    page._game_dir_edit.setText(r"D:\Games\Warframe")
    page._game_dir_edit.editingFinished.emit()
    assert ("set_game_dir", r"D:\Games\Warframe") in fake_controller.calls
    page._hud_x_spin.setValue(25)
    page._hud_y_spin.setValue(-10)
    assert ("set_hud_offset", 25, -10) in fake_controller.calls
    page._btn_hud_reset.click()
    assert page._hud_x_spin.value() == 0 and page._hud_y_spin.value() == 0


def test_settings_has_service_buttons_and_admin_access(new_window):
    w = new_window
    page = w._settings_page
    for attr in ("_btn_selfcheck", "_btn_demo", "_btn_logs", "_btn_refresh", "_btn_import", "_btn_admin"):
        assert hasattr(page, attr), attr
    assert w._shortcut.key().toString() == "Ctrl+Shift+A"
    # Ctrl+Shift+A handler / Settings button open the legacy Admin window
    admin = w.open_admin_panel()
    assert admin is not None and w._admin_window is admin
    assert admin.windowTitle() == "HavvFrame"
    page._btn_admin.click()
    assert w._admin_window is admin


def test_about_page_and_update_stub(new_window):
    w = new_window
    w.show_page("about")
    page = w._about_page
    assert page._updates_label.text() != ""
    page._btn_updates.click()
    from PySide6.QtTest import QTest

    QTest.qWait(600)
    assert "Установлена версия" in page._updates_label.text()
    assert __version__ in page._updates_label.text()


def test_inventory_page_tabs_and_search_work_without_db(new_window):
    w = new_window
    page = w._inventory_page
    assert page._tab == "prime"
    page.set_tab("mods")
    assert page._tab == "mods"
    assert page._all_rows == []  # FakeController has no db -> empty, no crash
    page.set_tab("arcanes")
    page.set_tab("items")
    page._search.setText("ортос")
    assert page._query == "ортос"
    page._search.setText("")
    # sorting combo changes state without crashing on an empty list
    page._sort_box.setCurrentIndex(1)
    assert page._sort == "price"


def test_relics_page_modes_and_era_filters_without_db(new_window):
    w = new_window
    page = w._relics_page
    assert page._mode == "all"
    page.set_mode("mine")
    assert page._mode == "mine"
    page.set_era("Axi")
    assert page._era == "Axi"
    page.set_era("all")
    page._sort_box.setCurrentIndex(2)
    assert page._sort == "silver"
    assert page._relics == []


def test_admin_close_does_not_quit_the_app(new_window, monkeypatch):
    """ui-review 0.3.0: AdminWindow is secondary now — closing it must not quit."""
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtWidgets import QApplication

    w = new_window
    admin = w.open_admin_panel()
    assert admin._quits_app is False
    called: list[int] = []
    monkeypatch.setattr(QApplication, "quit", lambda *a, **k: called.append(1))
    ev = QCloseEvent()
    admin.closeEvent(ev)
    assert called == []
    assert ev.isAccepted()


# --------------------------------------------------------------------------- 0.3.2: block size + price badges
def test_size_selector_and_price_badges_units(qapp):
    from havvframe.ui.widgets import (
        SIZE_COLUMNS,
        PriceBadges,
        SizeSelector,
        columns_for,
        normalize_size,
        price_headers,
        price_legend,
    )

    assert SIZE_COLUMNS == {"small": 1, "medium": 2, "large": 3}
    assert normalize_size("medium") == "medium" and normalize_size("xxx") == "small"
    # responsive columns: 3 columns need >=824 px viewport (0.3.4, ui-review-032)
    assert columns_for("large", 902) == 3 and columns_for("large", 702) == 2
    assert columns_for("large", 822) == 2 and columns_for("large", 824) == 3
    assert columns_for("medium", 902) == 2 and columns_for("medium", 250) == 1
    assert columns_for("small", 902) == 1 and columns_for("large", 0) == 3
    sel = SizeSelector("small")
    got: list[str] = []
    sel.changed.connect(got.append)
    sel.set_value("large", emit=True)
    assert sel.value() == "large" and got == ["large"]
    sel.set_value("large", emit=True)
    assert got == ["large"]  # no duplicate signal
    badges = PriceBadges()
    badges.set_prices({"gold": 10, "silver": 5, "bronze": 2, "avg": 4.2, "have": 3})
    assert badges.texts() == {"gold": "● 10", "silver": "◆ 5", "bronze": "▲ 2", "avg": "≈ 4,2"}
    badges.set_prices({"gold": None, "silver": None, "bronze": None, "avg": None, "have": 0})
    assert badges.texts() == {"gold": "—", "silver": "—", "bronze": "—", "avg": "—"}
    assert price_headers() is not None and price_legend() is not None


def test_block_size_syncs_between_pages_and_config(new_window):
    w = new_window
    ip, rp = w._inventory_page, w._relics_page
    assert ip._size == "small" and rp._size == "small"
    ip._size_sel.set_value("medium", emit=True)
    assert ip._size == "medium"
    assert w._controller.config.item_view_size == "medium"
    w.show_page("relics")  # sync_size picks the config value up
    assert rp._size == "medium" and rp._size_sel.value() == "medium"
    rp._size_sel.set_value("large", emit=True)
    assert rp._size == "large" and w._controller.config.item_view_size == "large"
    w.show_page("inventory")
    assert ip._size == "large" and ip._size_sel.value() == "large"


def test_grid_modes_render_empty_without_db(new_window):
    w = new_window
    for page in (w._inventory_page, w._relics_page):
        for size in ("medium", "large", "small"):
            page._size_sel.set_value(size, emit=True)
            assert page._size == size
            # controllers without db: empty content, no crash
    w.show_page("relics")
    w._relics_page._size_sel.set_value("large", emit=True)
    assert w._relics_page._size == "large"


def test_user_chip_avatar_and_nav_icons(qapp):
    from havvframe.ui.icons import avatar_pixmap, nav_icon
    from havvframe.ui.widgets import UserChip

    chip = UserChip()
    chip.set_player("Tenno", 17, "8,30 млн кр.", online=True)
    assert "Tenno" in chip.text() and "MR 17" in chip.text() and "8,30 млн кр." in chip.text()
    assert not chip._avatar.pixmap().isNull()
    chip.set_player("Tenno", None, "нет данных", online=False)
    assert "MR —" in chip.text() and chip._mr.isVisible() is False
    for kind in ("inventory", "relics", "settings", "about"):
        pm = nav_icon(kind)
        assert pm is not None and not pm.isNull()
    assert not avatar_pixmap("T", 42, online=True).isNull()

def test_currency_icons_available(qapp):
    from havvframe.ui.icons import currency_pixmap

    for name in ("platinum", "credits", "ducats", "endo"):
        pm = currency_pixmap(name, 28)
        assert pm is not None and not pm.isNull(), name
