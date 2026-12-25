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
    # 0.4.9: no mastery bar / «осталось N очков» — the XP estimate was misleading
    assert pop._pc.text() == "MR —"  # fake controller has no player_level
    assert not hasattr(pop, "_pc_bar") and not hasattr(pop, "_pc_note")
    assert not hasattr(pop, "_pc_fill")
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
    # 0.8.0 r2 (B4): фиктивной «проверки обновлений» больше нет — статичная честная строка.
    assert not hasattr(page, "_btn_updates")
    text = page._updates_label.text()
    assert "Установлена версия" in text
    assert __version__ in text
    assert "Обновления ставятся вручную" in text
    assert "Проверяю" not in text and "появится позже" not in text
    # 0.8.1: «Что нового» на странице — тот же список, что и в AboutDialog.
    from PySide6.QtWidgets import QLabel

    from havvframe.ui.dialogs import ABOUT_CHANGELOG

    about_texts = " ".join(lab.text() for lab in page.findChildren(QLabel))
    for item in ABOUT_CHANGELOG:
        assert item in about_texts


def test_stable_version_and_about_changelog_are_pinned(new_window):
    """0.9.0: pinned-версия и «Что нового» на AboutPage — ровно ABOUT_CHANGELOG."""
    from PySide6.QtWidgets import QLabel

    from havvframe.ui.dialogs import ABOUT_CHANGELOG

    assert __version__ == "0.9.0"
    assert len(ABOUT_CHANGELOG) == 6
    w = new_window
    w.show_page("about")
    page = w._about_page
    labels = page.findChildren(QLabel)
    title = next(lab for lab in labels if lab.text() == "ЧТО НОВОГО")
    lay = title.parentWidget().layout()
    rendered: list[str] = []
    for i in range(lay.count()):
        widget = lay.itemAt(i).widget()
        if widget is not None:
            rendered.extend(lab.text() for lab in widget.findChildren(QLabel))
    assert tuple(rendered) == ABOUT_CHANGELOG
    all_text = "\n".join(lab.text() for lab in labels)
    for old in (
        "Ссылки на GitHub Releases теперь кликабельные",
        "неполный ответ по рангам",
        "У неактивных чипов-фильтров снова видна нижняя рамка",
        "Мистификаторы: цены по рангу",
        "Максимальные и немаксимальные мистификаторы",
        "Продажа мистиков: в ордер уходят ранг",
    ):
        assert old not in all_text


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
    # 0.8.1: по умолчанию «Мои реликвии» (первый таб), затем «Все реликвии»; вид — «Средний».
    assert page._mode == "mine"
    assert list(page._mode_buttons) == ["mine", "all"]
    assert page._mode_buttons["mine"].property("active") is True
    assert page._size == "medium" and page._size_sel.value() == "medium"
    page.set_mode("all")
    assert page._mode == "all"
    assert page._mode_buttons["all"].property("active") is True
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
    # 0.4.10: the rarity glyph is a drawn pixmap now — texts() returns just the numbers
    assert badges.texts() == {"gold": "10", "silver": "5", "bronze": "2", "avg": "≈ 4,2"}
    badges.set_prices({"gold": None, "silver": None, "bronze": None, "avg": None, "have": 0})
    assert badges.texts() == {"gold": "—", "silver": "—", "bronze": "—", "avg": "—"}
    assert price_headers() is not None and price_legend() is not None


def test_block_size_syncs_between_pages_and_config(new_window):
    w = new_window
    ip, rp = w._inventory_page, w._relics_page
    # 0.8.1: Inventory стартует со «Списка» (small), Relics — со «Среднего» (medium).
    assert ip._size == "small" and rp._size == "medium"
    assert rp._size_sel.value() == "medium"
    ip._size_sel.set_value("medium", emit=True)
    assert ip._size == "medium"
    assert w._controller.config.item_view_size == "medium"
    w.show_page("relics")  # 0.8.1: sync_size — no-op для RelicsPage, «Средний» сохраняется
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


# --------------------------------------------------------------------------- 0.3.8: ducat ratio + relic search
class _Q:
    def __init__(self, platinum, per_trade=1):
        self.platinum = platinum
        self.per_trade = per_trade
        self.unit_price = (platinum / per_trade) if platinum is not None else None
        self.stale = False


class _M:
    def __init__(self, quotes):
        self.quotes = quotes

    def cached_quote(self, item_id):
        return self.quotes.get(item_id)

    def peek_quote(self, item_id):
        return self.quotes.get(item_id)

    def prefetch(self, items, force=False):
        pass

    def warm_cache_from_store(self):
        pass


def _ratio_rows():
    return [
        {"id": "a", "ru_name": "Предмет A", "count": 1, "ducats": 15, "slug": "a"},
        {"id": "b", "ru_name": "Предмет B", "count": 2, "ducats": 45, "slug": "b"},
        {"id": "c", "ru_name": "Предмет C", "count": 1, "ducats": 100, "slug": "c"},
        {"id": "d", "ru_name": "Предмет D", "count": 1, "ducats": 25, "slug": "d"},  # price unknown
    ]


def test_ratio_slider_mapping_and_badge_text(qapp):
    from havvframe.ui.pages_inventory import InventoryPage

    assert InventoryPage._ratio_value(0) == 1
    assert InventoryPage._ratio_value(50) == 10
    assert InventoryPage._ratio_value(100) == 100
    assert InventoryPage._ratio_pos(1) == 0 and InventoryPage._ratio_pos(10) == 50
    assert InventoryPage._ratio_pos(100) == 100
    # near 10 the scale is finer: 9 -> 48, 11 -> 52
    assert InventoryPage._ratio_value(48) == 9 and InventoryPage._ratio_value(52) == 11
    assert InventoryPage._ratio_text(7.5) == "×7,5"
    assert InventoryPage._ratio_text(15.0) == "×15"
    assert InventoryPage._ratio_text(100.0) == "×100"
    assert InventoryPage._ratio_text(None) == "—"


def test_inventory_ducat_ratio_filter_and_threshold(new_window):
    w = new_window
    page = w._inventory_page
    page._controller.market = _M({"a": _Q(2), "b": _Q(4), "c": _Q(2)})
    page._all_rows = _ratio_rows()
    page._query = ""
    page._tab = "prime"
    assert page._min_ratio == 10  # community benchmark by default

    # 0.3.11: the slider/filter works ONLY in the ducat sort («По выгоде (дук./пл.)»).
    assert page._sort == "count"
    assert page._ratio_bar.isHidden() is True
    page._rebuild()
    assert [r["ru_name"] for r in page._rows] == ["Предмет B", "Предмет A", "Предмет C", "Предмет D"]
    assert page._filter_stats is None
    assert page._ratio_filter_active() is False

    # select the ducat sort -> the bar appears and the threshold applies
    page._sort = "ratio"
    page._sync_ratio_bar()
    page._rebuild()
    assert page._ratio_bar.isHidden() is False
    assert page._ratio_filter_active() is True
    names = [r["ru_name"] for r in page._rows]
    assert names == ["Предмет C", "Предмет B", "Предмет D"]  # 7.5 hidden; unknown price kept last
    assert page._filter_stats == {"threshold": 10, "passing": 2, "unknown": 1, "below": 1}
    assert "≥ 10 дук./пл" in page._count_label.text()
    assert "без цены: 1" in page._count_label.text()
    assert "скрыто порогом: 1" in page._count_label.text()
    green = [lab.text() for _, lab, _ in page._ratio_labels]
    assert green == ["×50", "×11,2", "—"]

    # spinbox path → 7 → «Предмет A» (×7,5) joins (sort by ratio: C, B, A; unknown last)
    page._ratio_spin.setValue(7)
    assert page._min_ratio == 7
    assert page._ratio_slider.value() == page._ratio_pos(7)
    assert w._controller.config.ducat_min_ratio == 7
    page._rebuild()
    assert [r["ru_name"] for r in page._rows] == ["Предмет C", "Предмет B", "Предмет A", "Предмет D"]

    # slider path → 11 → A (7.5) fails, B (11.25) and C (50) pass
    page._ratio_slider.setValue(page._ratio_pos(11))
    assert page._min_ratio == 11
    assert page._ratio_spin.value() == 11
    page._rebuild()
    assert [r["ru_name"] for r in page._rows] == ["Предмет C", "Предмет B", "Предмет D"]
    # 12 → B (11.25) fails too, C (50) stays
    page._apply_ratio(12)
    page._rebuild()
    assert [r["ru_name"] for r in page._rows] == ["Предмет C", "Предмет D"]

    # 100: nothing priced passes; the count explains the empty result
    page._apply_ratio(100)
    page._rebuild()
    assert page._min_ratio == 100
    assert [r["ru_name"] for r in page._rows] == ["Предмет D"]
    assert "≥ 100 дук./пл — 0 из 4" in page._count_label.text()

    # 1: everything priced passes, still sorted by ratio desc (unknown last)
    page._apply_ratio(1)
    page._rebuild()
    assert [r["ru_name"] for r in page._rows] == ["Предмет C", "Предмет B", "Предмет A", "Предмет D"]

    # leaving the ducat sort: slider hidden, filter off (all rows, count order)
    page._sort = "count"
    page._sync_ratio_bar()
    page._rebuild()
    assert page._ratio_bar.isHidden() is True
    assert page._filter_stats is None
    assert [r["ru_name"] for r in page._rows] == ["Предмет B", "Предмет A", "Предмет C", "Предмет D"]
    page._apply_ratio(10)


def test_inventory_ratio_filter_off_on_other_sorts_and_tabs(new_window):
    w = new_window
    page = w._inventory_page
    page._controller.market = _M({"a": _Q(2), "b": _Q(4), "c": _Q(1)})
    assert page._sort == "count"
    assert page._ratio_bar.isHidden() is True  # not a ducat sort at start
    page._all_rows = _ratio_rows()
    page._rebuild()
    assert page._filter_stats is None
    assert len(page._rows) == 4

    # choose the ducat sort -> the bar appears, filter is active
    page._sort_box.setCurrentIndex(page._sort_box.findData("ratio"))
    assert page._sort == "ratio"
    assert page._ratio_bar.isHidden() is False
    assert page._filter_stats is not None

    # platinum-price / name / count sorts -> bar hidden again, no ducat filtering
    for key in ("price", "name", "count"):
        page._sort_box.setCurrentIndex(page._sort_box.findData(key))
        assert page._sort == key
        assert page._ratio_bar.isHidden() is True, key
        assert page._filter_stats is None, key
        assert len(page._rows) == 4, key

    # back to the ducat sort -> bar returns and the filter applies again
    page._sort_box.setCurrentIndex(page._sort_box.findData("ratio"))
    assert page._ratio_bar.isHidden() is False
    assert page._filter_stats is not None

    # switching tab away resets the ducat sort and hides the bar
    page.set_tab("mods")  # reload() has no db here -> rows are empty, that's fine
    assert page._sort == "count"
    assert page._ratio_bar.isHidden() is True


def test_relics_search_by_name_era_and_reward(new_window):
    w = new_window
    page = w._relics_page
    page.set_mode("all")  # 0.8.1: по умолчанию «Мои реликвии»; в фикстуре owned=0
    page._relics = [
        {
            "base_name": "Axi A1", "era": "Axi", "code": "A1", "owned": 0, "vaulted": True,
            "rewards": [
                {"rarity": "Rare", "ru_name": "Никана Прайм (Чертеж)"},
                {"rarity": "Uncommon", "ru_name": "Акстилетто Прайм: Ствол"},
                {"rarity": "Common", "ru_name": "Брэйтон Прайм: Приклад"},
            ],
        },
        {
            "base_name": "Axi A10", "era": "Axi", "code": "A10", "owned": 1, "vaulted": False,
            "rewards": [{"rarity": "Rare", "ru_name": "Аксомати Прайм: Связь"}],
        },
        {
            "base_name": "Meso B1", "era": "Meso", "code": "B1", "owned": 0, "vaulted": False,
            "rewards": [{"rarity": "Rare", "ru_name": "Кува Прайм: Чертеж"}],
        },
    ]
    line = page._reward_line(page._relics[0])
    assert "Золото: Никана Прайм (Чертеж)" in line
    assert "Серебро: Акстилетто Прайм: Ствол" in line
    assert "Бронза: Брэйтон Прайм: Приклад" in line

    page._search.setText("axi a1")
    assert page._query == "axi a1"
    got = [r["base_name"] for r in page._filtered()]
    assert got[0] == "Axi A1" and "Axi A10" in got and "Meso B1" not in got
    assert "найдено 2" in page._count_label.text()

    page._search.setText("акси")
    assert sorted(r["base_name"] for r in page._filtered()) == ["Axi A1", "Axi A10"]

    page._search.setText("никана")
    assert [r["base_name"] for r in page._filtered()] == ["Axi A1"]
    page._search.setText("брэйтон")
    assert [r["base_name"] for r in page._filtered()] == ["Axi A1"]

    page._search.setText("нетакого")
    page._rebuild()
    assert page._filtered() == []
    assert "найдено 0" in page._count_label.text()

    page._search.setText("")
    assert len(page._filtered()) == 3
    assert "шт. · всего в игре 3" in page._count_label.text()


def test_relics_search_respects_era_and_mode(new_window):
    w = new_window
    page = w._relics_page
    page.set_mode("all")  # 0.8.1: по умолчанию «Мои реликвии»; в фикстуре owned=0
    page._relics = [
        {"base_name": "Axi A1", "era": "Axi", "code": "A1", "owned": 0, "rewards": []},
        {"base_name": "Meso B1", "era": "Meso", "code": "B1", "owned": 0, "rewards": []},
    ]
    page._search.setText("a1")
    assert [r["base_name"] for r in page._filtered()] == ["Axi A1"]
    page.set_era("Meso")
    assert page._filtered() == []
    page.set_era("all")
    page.set_mode("mine")
    assert page._filtered() == []
    page.set_mode("all")
    page._search.setText("")


# --------------------------------------------------------------------------- 0.3.10: reverse + «для фарма отголосков»
def test_relics_reverse_and_farm_sort(new_window):
    w = new_window
    page = w._relics_page
    prices = {
        "Axi A1": {"gold": 50.0, "silver": 10.0, "bronze": 2.0, "avg": 20.0, "have": 0},
        "Axi A2": {"gold": 5.0, "silver": 3.0, "bronze": 1.0, "avg": 3.0, "have": 0},
        "Axi A3": {"gold": 30.0, "silver": 15.0, "bronze": 4.0, "avg": 12.0, "have": 0},
        "Axi A4": {"gold": None, "silver": None, "bronze": None, "avg": None, "have": 0},
    }
    page._relics = [
        {"base_name": name, "era": "Axi", "code": name.split()[-1], "owned": 0, "rewards": []}
        for name in prices
    ]
    page._price_of = lambda r: prices[r["base_name"]]
    page._query = ""
    page._mode = "all"
    page._era = "all"

    def names():
        return [r["base_name"] for r in page._sorted(page._filtered())]

    # existing behaviour: highest first, unknown price last
    page._sort = "gold"
    page._reverse = False
    assert names() == ["Axi A1", "Axi A3", "Axi A2", "Axi A4"]

    # reverse: cheapest first = the junk relics for Void Traces farming
    page._reverse = True
    assert names() == ["Axi A2", "Axi A3", "Axi A1", "Axi A4"]
    for mode, order in (
        ("gold", ["Axi A2", "Axi A3", "Axi A1", "Axi A4"]),
        ("silver", ["Axi A2", "Axi A1", "Axi A3", "Axi A4"]),
        ("bronze", ["Axi A2", "Axi A1", "Axi A3", "Axi A4"]),
        ("avg", ["Axi A2", "Axi A3", "Axi A1", "Axi A4"]),
    ):
        page._sort = mode
        assert names() == order, mode

    # «Для фарма отголосков»: ascending by average, unknown last (toggle does not matter)
    for rev in (False, True):
        page._sort = "farm"
        page._reverse = rev
        assert names() == ["Axi A2", "Axi A3", "Axi A1", "Axi A4"]

    # farm tie-break: same average -> cheaper gold first
    prices["Axi A5"] = {"gold": 1.0, "silver": 1.0, "bronze": 1.0, "avg": 3.0, "have": 0}
    page._relics.append({"base_name": "Axi A5", "era": "Axi", "code": "A5", "owned": 0, "rewards": []})
    page._sort = "farm"
    assert names() == ["Axi A5", "Axi A2", "Axi A3", "Axi A1", "Axi A4"]


def test_relics_direction_toggle_ui(new_window):
    w = new_window
    page = w._relics_page
    page.set_mode("all")  # 0.8.1: по умолчанию «Мои реликвии»; в фикстуре owned=0
    page._relics = [
        {"base_name": "Axi A1", "era": "Axi", "code": "A1", "owned": 0, "rewards": []},
        {"base_name": "Axi A2", "era": "Axi", "code": "A2", "owned": 0, "rewards": []},
    ]
    page._price_of = lambda r: {
        "gold": 10.0 if r["base_name"] == "Axi A2" else 50.0,
        "silver": 1.0,
        "bronze": 1.0,
        "avg": 5.0,
        "have": 0,
    }
    assert page._sort == "default"
    assert page._dir_btn.isHidden() is True  # 0.3.12: no direction button for «По умолчанию»
    assert page._sort_box.findData("farm") >= 0

    page._sort_box.setCurrentIndex(page._sort_box.findData("gold"))
    assert page._sort == "gold"
    assert page._dir_btn.isHidden() is False and page._dir_btn.isEnabled() is True
    assert page._dir_btn.text() == "↓ дорогие"
    assert [r["base_name"] for r in page._view] == ["Axi A1", "Axi A2"]

    page._dir_btn.click()  # → ascending
    assert page._reverse is True and page._dir_btn.text() == "↑ дешёвые"
    assert [r["base_name"] for r in page._view] == ["Axi A2", "Axi A1"]

    page._dir_btn.click()  # → back to descending
    assert page._reverse is False and page._dir_btn.text() == "↓ дорогие"
    assert [r["base_name"] for r in page._view] == ["Axi A1", "Axi A2"]

    # silver / avg also get the direction button
    for key in ("silver", "avg"):
        page._sort_box.setCurrentIndex(page._sort_box.findData(key))
        assert page._dir_btn.isHidden() is False, key

    # «Для фарма отголосков»: fixed ascending, the button is hidden entirely
    page._sort_box.setCurrentIndex(page._sort_box.findData("farm"))
    assert page._sort == "farm"
    assert page._dir_btn.isHidden() is True
    assert [r["base_name"] for r in page._view] == ["Axi A2", "Axi A1"]

    # back to «По умолчанию» -> still hidden
    page._sort_box.setCurrentIndex(page._sort_box.findData("default"))
    assert page._sort == "default"
    assert page._dir_btn.isHidden() is True


def test_relics_tile_price_follows_active_sort(new_window):
    """0.8.2: _TilePrice — редкость+среднее для gold/silver/bronze, «СРЕДНЕЕ» для avg, «≈» для default/farm."""
    from PySide6.QtWidgets import QLabel

    from havvframe.ui.pages_relics import _TilePrice

    w = new_window
    page = w._relics_page
    page.set_mode("all")
    page._relics = [
        {"base_name": "Axi A1", "era": "Axi", "code": "A1", "owned": 2, "rewards": []},
        {"base_name": "Axi A2", "era": "Axi", "code": "A2", "owned": 0, "rewards": []},
    ]
    prices = {
        "Axi A1": {"gold": 60, "silver": 20, "bronze": 5, "avg": 11.5, "have": 0},
        "Axi A2": {"gold": 30, "silver": 10, "bronze": 2, "avg": 7.0, "have": 0},
    }
    page._price_of = lambda r: prices[r["base_name"]]
    page._rebuild()

    def tile_price(base):
        return dict(page._tile_price_labels)[base]

    def header_active_text():
        head = page._make_table_head()
        cols = [lab for lab in head.findChildren(QLabel) if lab.objectName() == "tblCol"]
        active = [lab for lab in cols if "Сортировка сейчас по этой колонке" in lab.toolTip()]
        assert len(active) == 1, [lab.text() for lab in cols]
        return active[0].text()

    # «По умолчанию» (= «Уже есть»): только среднее «≈ …»; подсвечена колонка «У тебя».
    tp = tile_price("Axi A1")
    assert isinstance(tp, _TilePrice)  # не старый QLabel
    assert page._sort == "default" and page._active_sort_col() == "owned"
    assert tp._two_line is False and tp._main_val is None
    assert tp._avg_val.text() == "≈ 11,5"
    labels = [lab.text() for lab in tp.findChildren(QLabel) if lab.text()]
    assert not any("СРЕДНЕЕ" in s or "ЗОЛОТО" in s for s in labels)
    assert header_active_text() == "У ТЕБЯ"

    # gold / silver / bronze: выбранная редкость + среднее; активна соответствующая колонка.
    for kind, cap, main, prep in (
        ("gold", "ЗОЛОТО", "60", "золоту"),
        ("silver", "СЕРЕБРО", "20", "серебру"),
        ("bronze", "БРОНЗА", "5", "бронзе"),
    ):
        page._sort_box.setCurrentIndex(page._sort_box.findData(kind))
        tp = tile_price("Axi A1")
        assert tp._kind == kind and tp._two_line is True
        assert tp._main_val.text() == main
        assert tp._avg_val.text() == "≈ 11,5"
        labels = [lab.text() for lab in tp.findChildren(QLabel) if lab.text()]
        assert cap in labels and "СРЕДНЕЕ" in labels, (kind, labels)
        assert page._active_sort_col() == kind
        assert header_active_text() == cap
        assert f"сортировка по {prep}" in page._tooltip(page._relics[0])
        assert f"Сортировка по {prep}" in page._sort_box.toolTip()

    # «Средняя цена»: одна строка «СРЕДНЕЕ ≈ …»; активна колонка «СРЕДНЯЯ ЦЕНА».
    page._sort_box.setCurrentIndex(page._sort_box.findData("avg"))
    tp = tile_price("Axi A1")
    assert tp._kind == "avg" and tp._two_line is False and tp._labelled_avg is True
    assert tp._main_val is None and tp._avg_val.text() == "≈ 11,5"
    labels = [lab.text() for lab in tp.findChildren(QLabel) if lab.text()]
    assert "СРЕДНЕЕ" in labels
    assert page._active_sort_col() == "avg"
    assert header_active_text() == "СРЕДНЯЯ ЦЕНА"
    assert "Сортировка по средней цене" in page._sort_box.toolTip()

    # «Фарм отголосков»: снова простое «≈ …» (без подписи «СРЕДНЕЕ»), активна средняя колонка.
    page._sort_box.setCurrentIndex(page._sort_box.findData("farm"))
    tp = tile_price("Axi A1")
    assert tp._kind == "avg" and tp._labelled_avg is False and tp._main_val is None
    assert tp._avg_val.text() == "≈ 11,5"
    labels = [lab.text() for lab in tp.findChildren(QLabel) if lab.text()]
    assert not any("СРЕДНЕЕ" in s for s in labels)
    assert page._active_sort_col() == "avg"
    assert header_active_text() == "СРЕДНЯЯ ЦЕНА"


# --------------------------------------------------------------------------- 0.3.14: arcanes sort/rank
def _arcane_rows():
    return [
        {"id": "a1", "ru_name": "Мистический Удар", "count": 5, "ducats": None,
         "ranks": {5: 1, 0: 4}, "rank": 5, "max_rank": 5},
        {"id": "a2", "ru_name": "Мистический Темп", "count": 11, "ducats": None,
         "ranks": {0: 11}, "rank": 0, "max_rank": 5},
        {"id": "a3", "ru_name": "Вспышка Каскадии", "count": 4, "ducats": None,
         "ranks": {4: 1, 0: 3}, "rank": 4, "max_rank": 5},
        {"id": "a4", "ru_name": "Основное Ослабление", "count": 2, "ducats": None,
         "ranks": {3: 2}, "rank": 3, "max_rank": 5},
    ]


def test_inventory_arcanes_sort_options_and_rank_badge(new_window):
    w = new_window
    page = w._inventory_page
    assert page._tab == "prime"
    prime_keys = [page._sort_box.itemData(i) for i in range(page._sort_box.count())]
    assert prime_keys == ["count", "price", "ratio", "name"]

    # the ducat sort belongs to «Прайм хлам»; arcanes have no ducats at all
    page._sort_box.setCurrentIndex(page._sort_box.findData("ratio"))
    assert page._sort == "ratio"
    page.set_tab("arcanes")
    keys = [page._sort_box.itemData(i) for i in range(page._sort_box.count())]
    labels = [page._sort_box.itemText(i) for i in range(page._sort_box.count())]
    assert keys == ["count", "price", "rank", "name"]
    assert "По выгоде (дук./пл.)" not in labels
    assert "По уровню прокачки" in labels
    assert page._sort == "count"  # ratio is not valid for arcanes -> reset

    page._all_rows = _arcane_rows()
    page._rebuild()
    # 0.8.3: арканы — отдельные ячейки (item, rank); «По количеству» сортирует по сумме копий
    # предмета (a2=11, a1=5, a3=4, a4=2), внутри предмета — старший ранг первым.
    assert [r["ru_name"] for r in page._rows] == [
        "Мистический Темп",
        "Мистический Удар", "Мистический Удар",
        "Вспышка Каскадии", "Вспышка Каскадии",
        "Основное Ослабление",
    ]
    assert [(r["ru_name"], r["rank"], r["count"]) for r in page._rows] == [
        ("Мистический Темп", 0, 11),
        ("Мистический Удар", 5, 1), ("Мистический Удар", 0, 4),
        ("Вспышка Каскадии", 4, 1), ("Вспышка Каскадии", 0, 3),
        ("Основное Ослабление", 3, 2),
    ]
    # rank badge in the list rows (0.8.3 r2: short «макс. · 5 ур.» / «N ур.»)
    holder = page._scroll.widget()
    from PySide6.QtWidgets import QLabel

    texts = [lab.text() for lab in holder.findChildren(QLabel)]
    assert "макс. · 5 ур." in texts
    assert "0 ур." in texts and "4 ур." in texts and "3 ур." in texts
    assert "ур. 5 (+4)" not in texts and "ур. 4 (+3)" not in texts
    # Legacy aggregate rows (no `is_maxed`) keep the old wording in _rank_text.
    assert page._rank_text({"ranks": {5: 1, 0: 4}}) == "ур. 5 (+4)"
    assert page._rank_text({"ranks": {0: 11}}) == "ур. 0"
    assert page._rank_text({"ranks": {3: 2}}) == "ур. 3"
    assert page._rank_text({}) == "" and page._rank_text({"ranks": {}}) == ""

    # sort by rank: highest first, ties by total copies; every (item, rank) cell is a row.
    page._sort_box.setCurrentIndex(page._sort_box.findData("rank"))
    assert page._sort == "rank"
    assert [(r["ru_name"], r["rank"]) for r in page._rows] == [
        ("Мистический Удар", 5),
        ("Вспышка Каскадии", 4),
        ("Основное Ослабление", 3),
        ("Мистический Темп", 0),
        ("Мистический Удар", 0),
        ("Вспышка Каскадии", 0),
    ]
    # rank badge is shown on cards too
    page._size_sel.set_value("large", emit=True)
    texts = [lab.text() for lab in holder.findChildren(QLabel)]
    assert "макс. · 5 ур." in texts and "4 ур." in texts

    # switching to mods: both rank and rarity sorts are available now
    page.set_tab("mods")
    mods_keys = [page._sort_box.itemData(i) for i in range(page._sort_box.count())]
    # mods have ranks + rarity tags, no ducats: rank is still valid, rarity is new
    assert mods_keys == ["count", "price", "rank", "rarity", "name"]
    assert page._sort == "rank"


# --------------------------------------------------------------------------- 0.4.1: Warframe.Market page, WFM marks
def test_market_page_sidebar_nav_and_login_states(new_window):
    w = new_window
    ctrl = w._controller
    page = w._market_page

    # 0.4.2: the Market is its own boxed card (MarketNavCard) inside the «ТОРГОВЛЯ»
    # section, right under the game profile chip; the sidebar is classified by headers.
    from PySide6.QtWidgets import QLabel as _QLabel

    from havvframe.ui.widgets import MarketNavCard

    assert isinstance(w._market_card, MarketNavCard)
    assert w._market_card._title.text() == "Warframe.Market"
    assert w._market_card._logo.pixmap() is not None and not w._market_card._logo.pixmap().isNull()
    assert "market" not in w._nav_buttons  # not a nav row anymore
    side_lay = w._user_chip.parentWidget().layout()
    assert (
        side_lay.indexOf(w._user_chip)
        < side_lay.indexOf(w._market_card)
        < side_lay.indexOf(w._nav_buttons["inventory"])
    )
    heads = [
        lab.text()
        for lab in w._user_chip.parentWidget().findChildren(_QLabel)
        if lab.objectName() == "navSection"
    ]
    assert "ТОРГОВЛЯ" in heads and "КОЛЛЕКЦИЯ" in heads and "СИСТЕМА" in heads
    assert "market" in w._pages

    ctrl.market_account_status = lambda: {
        "available": True, "logged_in": False, "name": "", "verified": False, "orders": 0,
    }
    w.show_page("market")
    assert w._current == "market" and w._stack.currentWidget() is page
    assert bool(w._market_card.property("active")) is True
    page.refresh_account_ui()
    w._sync_account_ui()
    assert w._market_card._status.text() == "Вход не выполнен"
    assert "Вход не выполнен" in page._status.text()
    # 0.8.0 r2 (B6/W7): бейдж — состояние «НЕ В СЕТИ», «Выйти» без входа не показывается.
    assert page._account_badge.text() == "НЕ В СЕТИ"
    assert page._account_badge.property("tone") == "muted"
    assert page._btn_logout.isHidden() is True
    assert page._login_row.isHidden() is False
    assert page._logged_row.isHidden() is True
    assert page._tab == "orders" and page._panels["orders"].isHidden() is False
    assert set(page._tab_buttons) == {"orders"}  # room for future tabs
    assert any(
        "Зайди в аккаунт" in lab.text() for lab in page._orders_body.findChildren(_QLabel)
    )

    calls = []
    ctrl.market_signin = lambda email, pw: calls.append((email, pw))
    page._email.setText("tenno@example.com")
    page._password.setText("hunter2")
    page._btn_login.click()
    assert calls == [("tenno@example.com", "hunter2")]
    assert page._password.text() == ""

    ctrl.market_account_status = lambda: {
        "available": True, "logged_in": True, "name": "Tenno", "verified": True, "orders": 2,
    }
    ctrl.my_sell_orders = lambda: [
        {"id": "o1", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True}
    ]
    page.refresh_account_ui()
    w._sync_account_ui()
    assert "Вход выполнен: Tenno" in page._status.text()
    assert "ордеров на продажу: 2" in page._status.text()
    assert w._market_card._status.text() == "Вход: Tenno"
    assert "ордеров на продажу: 2" in w._market_card.toolTip()
    assert page._account_badge.text() == "В СЕТИ"
    assert page._account_badge.property("tone") == "success"
    assert page._btn_logout.isHidden() is False
    assert page._logged_row.isHidden() is False
    assert page._login_row.isHidden() is True
    assert page._token_row.isHidden() is True
    assert "ордеров на продажу: 1" in page._orders_summary.text()
    assert len(page._order_rows) == 1
    row_labels = [lab.text() for lab in page._order_rows[0].findChildren(_QLabel)]
    assert any("8 пл." in s for s in row_labels) and any("×2 шт." in s for s in row_labels)
    assert any("видимый" in s for s in row_labels)

    tok = []
    ctrl.market_login_with_token = lambda value: tok.append(value)
    page._token_edit.setText("JWT browser-token")
    page._btn_token.click()
    assert tok == ["JWT browser-token"] and page._token_edit.text() == ""

    # «Выйти» calls the controller
    out = []
    ctrl.market_logout = lambda: out.append(1)
    page._btn_logout.click()
    assert out == [1]
    # выход возвращает бейдж «НЕ В СЕТИ» и убирает «Выйти»
    ctrl.market_account_status = lambda: {
        "available": True, "logged_in": False, "name": "", "verified": False, "orders": 0,
    }
    page.refresh_account_ui()
    assert page._account_badge.text() == "НЕ В СЕТИ"
    assert page._btn_logout.isHidden() is True
    assert page._login_row.isHidden() is False


def test_format_orders_html_groups_prime_junk_first():
    from havvframe.ui.pages_market import format_orders_html

    class _Cat:
        def get_item(self, item_id):
            return {
                "p1": {"ru_name": "Бёрстон Прайм: Приёмник", "category": "prime_part"},
                "x1": {"ru_name": "Мистический Удар", "category": "other"},
            }.get(item_id)

    class _C:
        catalog = _Cat()

    orders = [
        {"id": "o1", "itemId": "x1", "type": "sell", "platinum": 5, "quantity": 1, "visible": True},
        {"id": "o2", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True},
        {"id": "o3", "itemId": "p1", "type": "buy", "platinum": 3, "quantity": 1},
    ]
    text = format_orders_html(orders, _C())
    assert "ПРАЙМ ХЛАМ — 1" in text and "ДРУГОЕ — 1" in text
    assert text.index("ПРАЙМ ХЛАМ") < text.index("Бёрстон Прайм: Приёмник") < text.index("ДРУГОЕ")
    assert "8 пл." in text and "×2 шт." in text and "Мистический Удар" in text
    assert "buy" not in text and "3 пл." not in text
    assert "ордеров на продажу нет" in format_orders_html([], _C())


def test_inventory_marks_items_listed_on_wfm(new_window):
    w = new_window
    page = w._inventory_page
    ctrl = w._controller
    ctrl.market_account_status = lambda: {
        "available": True, "logged_in": True, "name": "Tenno", "verified": True, "orders": 1,
    }
    ctrl.my_sell_orders_by_item = lambda: {
        "p1": {"itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True}
    }
    page._all_rows = [
        {"id": "p1", "ru_name": "Бёрстон Прайм: Приёмник", "count": 3, "ducats": 15},
        {"id": "p2", "ru_name": "Брэйтон Прайм: Приклад", "count": 1, "ducats": 15},
    ]
    page.sync_account()
    # the orders button is always visible now (opens the Market page)
    assert page._btn_my_orders.isHidden() is False
    assert page._btn_my_orders.text() == "Мои ордера (1)"

    # the listed row is highlighted ([listed="true"]) and carries the WFM logo mark
    from PySide6.QtWidgets import QFrame

    frames = [f for f in page._scroll.widget().findChildren(QFrame) if f.objectName() == "row"]
    listed = [f for f in frames if bool(f.property("listed"))]
    assert len(listed) == 1
    mark = page._wfm_mark({"id": "p1"})
    assert mark is not None and mark.pixmap() is not None and not mark.pixmap().isNull()
    assert "8 пл." in mark.toolTip() and "×2" in mark.toolTip()
    assert page._wfm_mark({"id": "p2"}) is None
    assert page._listed_order({"id": "p1"}) is not None

    # hidden orders do not highlight the item (it is not listed publicly)
    ctrl.my_sell_orders_by_item = lambda: {
        "p1": {"itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": False}
    }
    page.sync_account()
    assert page._wfm_mark({"id": "p1"}) is None
    assert page._listed_order({"id": "p1"}) is None

    # the mark is a «Прайм хлам»-only feature (0.4.x scope)
    ctrl.my_sell_orders_by_item = lambda: {
        "p1": {"itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True}
    }
    page.sync_account()
    assert page._wfm_mark({"id": "p1"}) is not None
    page.set_tab("mods")
    assert page._listed_order({"id": "p1"}) is None and page._wfm_mark({"id": "p1"}) is None


def test_inventory_orders_button_opens_market_page(new_window):
    w = new_window
    page = w._inventory_page
    ctrl = w._controller
    ctrl.market_account_status = lambda: {"available": True, "logged_in": False, "orders": 0}
    page.sync_account()
    assert page._btn_my_orders.isHidden() is False, "button must be visible even when logged out"
    assert page._btn_my_orders.text() == "Мои ордера"
    page._btn_my_orders.click()
    assert w._current == "market"
    assert w._stack.currentWidget() is w._market_page
    assert w._market_page._tab == "orders"


def test_wfm_logo_pixmap_asset():
    from havvframe.ui.icons import wfm_logo_pixmap

    pm = wfm_logo_pixmap(20)
    assert pm is not None and not pm.isNull()
    assert pm.height() == 20 and pm.width() > 20
    dim = wfm_logo_pixmap(20, dim=True)
    assert dim is not None and not dim.isNull()


def test_market_card_click_opens_market_page(new_window):
    """0.4.2: the Market card is its own «window» — a click opens the Market page."""
    w = new_window
    assert w._current == "inventory"
    assert bool(w._market_card.property("active")) is False
    w._market_card.clicked.emit()
    assert w._current == "market" and w._stack.currentWidget() is w._market_page
    assert bool(w._market_card.property("active")) is True
    w.show_page("inventory")
    assert bool(w._market_card.property("active")) is False


# --------------------------------------------------------------------------- 0.4.3: «Продать» dialog
def test_sell_dialog_creates_order_at_our_price(new_window):
    from havvframe.ui.sell_dialog import SellDialog

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    calls = []
    ctrl.market_create_sell_order = lambda item_id, platinum, quantity, visible=True: calls.append(
        (item_id, platinum, quantity, visible)
    )
    row = {"id": "p1", "ru_name": "Бёрстон Прайм: Приёмник", "count": 3}
    dlg = SellDialog(ctrl, row, price=8, parent=w)
    try:
        assert dlg._price_spin.value() == 8  # our realistic price is the default
        assert dlg._qty_spin.value() == 1 and dlg._qty_spin.maximum() == 3
        assert dlg._visible_cb.isChecked() is True
        assert dlg._btn_primary.text() == "Выставить ордер"
        assert not hasattr(dlg, "_btn_delete")  # nothing to delete yet
        assert "8 пл." in dlg._summary.text() and "×1 шт." in dlg._summary.text()
        assert "всего 8 пл." in dlg._summary.text()
        dlg._qty_spin.setValue(2)
        assert "×2 шт." in dlg._summary.text() and "всего 16 пл." in dlg._summary.text()
        dlg._btn_primary.click()
        assert calls == [("p1", 8, 2, True)]
        assert dlg._busy is True
        # the controller reports success -> the dialog closes
        dlg._on_action("create", True, "")
        assert dlg._busy is False
        assert int(dlg.result()) == 1
    finally:
        dlg.close()


def test_sell_dialog_shows_error_and_stays_open(new_window):
    from havvframe.ui.sell_dialog import SellDialog

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.market_create_sell_order = lambda item_id, platinum, quantity, visible=True: None
    row = {"id": "p1", "ru_name": "Бёрстон Прайм: Приёмник", "count": 3}
    dlg = SellDialog(ctrl, row, price=8, parent=w)
    try:
        assert dlg._error.isHidden() is True
        dlg._btn_primary.click()
        assert dlg._busy is True
        dlg._on_action("create", False, "Достигнут лимит ордеров (100; больше — с подпиской Patreon).")
        assert dlg._busy is False
        assert dlg._error.isHidden() is False
        assert "лимит ордеров" in dlg._error.text()
        assert dlg._btn_primary.isEnabled() is True
        assert int(dlg.result()) == 0  # still open
    finally:
        dlg.close()


def test_sell_dialog_existing_order_update_and_hide(new_window):
    from havvframe.ui.sell_dialog import SellDialog

    w = new_window
    ctrl = w._controller
    order = {"id": "ord1", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True}
    ctrl.my_sell_orders_for = lambda item_id: [dict(order)]
    updates = []
    ctrl.market_update_order = lambda order_id, **kw: updates.append((order_id, kw))
    row = {"id": "p1", "ru_name": "Бёрстон Прайм: Приёмник", "count": 3}
    dlg = SellDialog(ctrl, row, price=8, parent=w)
    try:
        assert dlg._btn_primary.text() == "Сохранить"
        assert dlg._price_spin.value() == 8 and dlg._qty_spin.value() == 2
        # 0.8.0 r2: отдельной кнопки «Скрыть/Показать» нет — видимость только чекбоксом.
        assert not hasattr(dlg, "_btn_visible")
        assert dlg._visible_cb.isChecked() is True
        assert dlg._visible_cb.text() == "Показывать на Warframe.Market"
        assert "видимый" in dlg._summary.text()
        assert any(
            "Твой ордер уже есть" in lab.text() for lab in dlg.findChildren(type(dlg._summary))
        )
        dlg._price_spin.setValue(7)
        dlg._qty_spin.setValue(1)
        dlg._btn_primary.click()
        assert updates[-1] == ("ord1", {"platinum": 7, "quantity": 1, "visible": True})
        assert dlg._busy is True
        dlg._on_action("update", True, "")
        assert int(dlg.result()) == 1
    finally:
        dlg.close()

    # hide -> чекбокс + «Сохранить» отправляют visible=False (PATCH)
    dlg2 = SellDialog(ctrl, row, price=8, parent=w)
    try:
        assert not hasattr(dlg2, "_btn_visible")
        dlg2._visible_cb.setChecked(False)
        assert "скрытый" in dlg2._summary.text()
        dlg2._btn_primary.click()
        assert updates[-1] == ("ord1", {"platinum": 8, "quantity": 2, "visible": False})
        assert dlg2._busy is True
        dlg2._on_action("update", True, "")
        assert int(dlg2.result()) == 1
    finally:
        dlg2.close()

    # a hidden order -> the checkbox is unchecked and the summary says «скрытый»
    hidden = dict(order, visible=False)
    ctrl.my_sell_orders_for = lambda item_id: [dict(hidden)]
    dlg3 = SellDialog(ctrl, row, price=8, parent=w)
    try:
        assert not hasattr(dlg3, "_btn_visible")
        assert dlg3._visible_cb.isChecked() is False
        assert "скрытый" in dlg3._summary.text()
    finally:
        dlg3.close()


def test_sell_dialog_delete_needs_second_click(new_window):
    from havvframe.ui.sell_dialog import SellDialog

    w = new_window
    ctrl = w._controller
    order = {"id": "ord1", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True}
    ctrl.my_sell_orders_for = lambda item_id: [dict(order)]
    deletes = []
    ctrl.market_delete_order = lambda order_id: deletes.append(order_id)
    row = {"id": "p1", "ru_name": "Бёрстон Прайм: Приёмник", "count": 3}
    dlg = SellDialog(ctrl, row, price=8, parent=w)
    try:
        dlg._btn_delete.click()
        assert deletes == []  # first click only arms the confirmation
        assert "Точно снять" in dlg._btn_delete.text()
        dlg._btn_delete.click()
        assert deletes == ["ord1"]
        assert dlg._busy is True
    finally:
        dlg.close()


def test_sell_dialog_selects_requested_arcane_order(new_window):
    """0.8.3: order= выбирает конкретный ордер (r0/r5 одного item_id не путаются); без order — первый видимый."""
    from havvframe.ui.sell_dialog import SellDialog

    w = new_window
    ctrl = w._controller
    o0 = {"id": "o0", "itemId": "i1", "type": "sell", "platinum": 8,
          "quantity": 4, "visible": False, "rank": 0}
    o5 = {"id": "o5", "itemId": "i1", "type": "sell", "platinum": 90,
          "quantity": 1, "visible": True, "rank": 5}
    ctrl.my_sell_orders_for = lambda item_id: [dict(o0), dict(o5)]
    updates = []
    ctrl.market_update_order = lambda oid, **kw: updates.append((oid, kw))
    row5 = {"id": "i1", "ru_name": "Мистический Удар", "count": 1, "rank": 5}
    row0 = {"id": "i1", "ru_name": "Мистический Удар", "count": 5, "rank": 0}

    dlg5 = SellDialog(ctrl, row5, price=90, parent=w, order=dict(o5))
    try:
        assert dlg5._order["id"] == "o5" and dlg5._rank == 5
        assert dlg5._kicker == "Мистификаторы"
        assert dlg5._price_spin.value() == 90 and dlg5._qty_spin.value() == 1
        assert dlg5._subtitle_text() == (
            "Мистификаторы · ранг 5 · в наличии ×1 · наша цена: 90 пл."
        )
        assert dlg5._summary.text() == (
            "Ордер: продажа 90 пл. ×1 шт. · всего 90 пл. · ранг 5 · видимый"
        )
        texts = [lab.text() for lab in dlg5.findChildren(type(dlg5._summary))]
        assert any("Твой ордер уже есть" in s and "ранг 5" in s for s in texts)
        # PATCH — прежние поля, без rank/perTrade.
        dlg5._price_spin.setValue(100)
        dlg5._btn_primary.click()
        assert updates[-1] == ("o5", {"platinum": 100, "quantity": 1, "visible": True})
        dlg5._on_action("update", True, "")
    finally:
        dlg5.close()

    # Явный скрытый o0 выбирается по id, хотя первым видимым в списке идёт o5.
    dlg0 = SellDialog(ctrl, row0, price=8, parent=w, order=dict(o0))
    try:
        assert dlg0._order["id"] == "o0" and dlg0._rank == 0
        assert dlg0._kicker == "Мистификаторы"
        assert dlg0._price_spin.value() == 8 and dlg0._qty_spin.value() == 4
        assert "ранг 0" in dlg0._subtitle_text() and "ранг 0" in dlg0._summary.text()
        assert dlg0._visible_cb.isChecked() is False
    finally:
        dlg0.close()

    # Без order — прежний первый видимый (o5), а не первый в списке.
    dlg_auto = SellDialog(ctrl, row5, parent=w)
    try:
        assert dlg_auto._order["id"] == "o5" and dlg_auto._rank == 5
    finally:
        dlg_auto.close()

    # order отсутствует в списке WFM → используется сам переданный order.
    missing = {"id": "missing", "itemId": "i1", "type": "sell", "platinum": 77,
               "quantity": 2, "visible": True, "rank": 3}
    dlg_m = SellDialog(ctrl, {"id": "i1", "ru_name": "Мистический Удар", "count": 5},
                       parent=w, order=missing)
    try:
        assert dlg_m._order["id"] == "missing" and dlg_m._rank == 3
        assert dlg_m._price_spin.value() == 77 and dlg_m._qty_spin.value() == 2
    finally:
        dlg_m.close()


def test_sell_dialog_arcane_create_and_price_refresh(new_window):
    """0.8.3: создание арканы шлёт rank+per_trade=1; «Обновить цену» — цена ранга (half-up)."""
    from havvframe.core.models import PriceQuote
    from havvframe.ui.sell_dialog import SellDialog

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    creates = []

    def _create(*args, **kw):
        creates.append((args, kw))

    ctrl.market_create_sell_order = _create
    refreshes: list[str] = []
    ctrl.market_refresh_item_price = lambda item_id: refreshes.append(item_id)
    row5 = {"id": "i1", "ru_name": "Мистический Удар", "count": 3, "rank": 5}
    row0 = {"id": "i1", "ru_name": "Мистический Удар", "count": 5, "rank": 0}

    # Новая аркан-строка: rank=5, per_trade=1; не-арканский 4-арг путь не затронут.
    dlg = SellDialog(ctrl, row5, price=90, parent=w)
    try:
        assert dlg._order is None and dlg._rank == 5
        assert dlg._kicker == "Мистификаторы"
        assert dlg._subtitle_text() == (
            "Мистификаторы · ранг 5 · в наличии ×3 · наша цена: 90 пл."
        )
        assert dlg._summary.text() == (
            "Будет выставлен ордер: продажа 90 пл. ×1 шт. · всего 90 пл. · ранг 5 · видимый"
        )
        dlg._qty_spin.setValue(2)
        dlg._btn_primary.click()
        assert creates == [(("i1", 90, 2), {"visible": True, "rank": 5, "per_trade": 1})]
        assert dlg._busy is True
        dlg._on_action("create", True, "")
        assert int(dlg.result()) == 1
    finally:
        dlg.close()

    quote = PriceQuote(
        item_id="i1", available=True, arcane=True, max_rank=5,
        rank0_unit=7.5, max_unit=112.5, unit_price=7.5, platinum=8, per_trade=1,
    )
    # r5: max_unit 112.5 → 113 (half-up), note 90 → 113; «ранг 5» в summary.
    dlg5 = SellDialog(ctrl, row5, price=90, parent=w)
    try:
        dlg5._btn_refresh_price.click()
        assert refreshes == ["i1"]
        dlg5._on_price_updated("i1", quote)
        assert dlg5._price_spin.value() == 113
        assert "Цена обновлена: 90 → 113 пл." in dlg5._price_note.text()
        assert "всего 113 пл." in dlg5._summary.text() and "ранг 5" in dlg5._summary.text()
    finally:
        dlg5.close()

    # r0: rank0_unit 7.5 → 8 (half-up), note 5 → 8.
    dlg0 = SellDialog(ctrl, row0, price=5, parent=w)
    try:
        assert dlg0._rank == 0 and dlg0._subtitle_text().startswith("Мистификаторы · ранг 0")
        dlg0._btn_refresh_price.click()
        dlg0._on_price_updated("i1", quote)
        assert dlg0._price_spin.value() == 8
        assert "Цена обновлена: 5 → 8 пл." in dlg0._price_note.text()
    finally:
        dlg0.close()
    assert refreshes == ["i1", "i1"]


# --------------------------------------------------------------------------- 0.4.6: selection + bulk sell
def test_inventory_selection_bar_and_sell(new_window):
    from PySide6.QtWidgets import QPushButton

    w = new_window
    page = w._inventory_page
    ctrl = w._controller
    ctrl.market = _M({"p1": _Q(4), "p2": _Q(9)})
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.my_sell_orders = lambda: []
    ctrl.market_account_status = lambda: {"available": True, "logged_in": False, "orders": 0}
    page._all_rows = [
        {"id": "p1", "ru_name": "Бёрстон Прайм: Приёмник", "count": 2, "ducats": 15},
        {"id": "p2", "ru_name": "Брэйтон Прайм (Чертеж)", "count": 1, "ducats": 25},
    ]
    page._rebuild()
    # 0.4.6: no per-item «Продать» buttons any more — click selects
    assert [b for b in page._scroll.widget().findChildren(QPushButton) if b.objectName() == "sellBtn"] == []
    assert page._sel_bar.isHidden() is True
    assert page._size_sel.isHidden() is False

    row1 = page._item_widgets["p1"][0]
    row1.clicked.emit()
    assert row1.property("selected") is True
    assert page._selected == {"p1"}
    assert page._sel_bar.isHidden() is False
    assert page._size_sel.isHidden() is True  # «Вид:» replaced by the selection bar
    assert page._size_caption.isHidden() is True
    assert page._sel_label.text() == "1 позиция · 2 шт."  # 1 стек, а к продаже 2 шт.
    assert page._sel_total.text() == "≈ 8"  # 4 пл. × 2 шт. — 0.4.7: number + platinum icon
    assert page._sel_icon.isHidden() is False
    assert page._btn_sell_selected.text() == "Продать"  # 0.4.7: no item count on the button

    row2 = page._item_widgets["p2"][0]
    row2.clicked.emit()
    assert page._sel_label.text() == "2 позиции · 3 шт."
    assert page._sel_total.text() == "≈ 17"  # 4×2 + 9×1
    assert page._btn_sell_selected.text() == "Продать"

    # not logged in -> the Market page (login)
    page._btn_sell_selected.click()
    assert w._current == "market"
    w.show_page("inventory")

    # logged in, 2 selected -> «Вы хотите продать …» dialog
    ctrl.market_account_status = lambda: {
        "available": True, "logged_in": True, "name": "Tenno", "verified": True, "orders": 0,
    }
    page.sync_account()
    page._btn_sell_selected.click()
    dlg = page._batch_dialog
    assert dlg is not None and [it["item_id"] for it in dlg._items] == ["p1", "p2"]
    assert "17" in dlg._total.text()
    assert dlg._stat_copies.text() == "3"  # 2 + 1 копий
    assert dlg._stat_new.text() == "2"
    assert dlg._stat_total.text() == "2"
    dlg.close()
    page._batch_dialog = None

    # single selection -> the same confirmation dialog (0.4.7), with N=1
    page._item_widgets["p2"][0].clicked.emit()  # deselect p2 -> only p1
    assert page._selected == {"p1"}
    page._btn_sell_selected.click()
    sd = page._batch_dialog
    assert sd is not None and [it["item_id"] for it in sd._items] == ["p1"]
    assert sd._spins[0][1].value() == 4
    assert sd._stat_copies.text() == "2"  # p1: ×2 шт.
    assert sd._stat_new.text() == "1"
    sd.close()
    page._batch_dialog = None

    # «Снять выделение» -> the «Вид:» switcher comes back
    page._btn_clear_sel.click()
    assert page._selected == set()
    assert page._sel_bar.isHidden() is True
    assert page._size_sel.isHidden() is False

    # grid (cards): clicking a card selects it too
    page._size_sel.set_value("medium", emit=True)
    card = page._item_widgets["p2"][0]
    card.clicked.emit()
    assert page._selected == {"p2"} and card.property("selected") is True
    assert page._sel_bar.isHidden() is False
    assert page._sel_label.text() == "1 позиция · 1 шт."  # card p2: ×1 шт.

    # switching tab clears the selection
    page.set_tab("mods")
    assert page._selected == set()
    assert page._sel_bar.isHidden() is True


def test_inventory_listed_items_cannot_be_selected(new_window):
    """0.4.7: an item already on Warframe.Market (WFM mark + highlight) is not selectable."""
    w = new_window
    page = w._inventory_page
    ctrl = w._controller
    ctrl.market = _M({"p1": _Q(4), "p2": _Q(9)})
    ctrl.market_account_status = lambda: {
        "available": True, "logged_in": True, "name": "Tenno", "orders": 1,
    }
    listed = {"itemId": "p1", "type": "sell", "platinum": 4, "quantity": 2, "visible": True}
    ctrl.my_sell_orders_by_item = lambda: {"p1": dict(listed)}
    page._all_rows = [
        {"id": "p1", "ru_name": "Бёрстон Прайм: Приёмник", "count": 2, "ducats": 15},
        {"id": "p2", "ru_name": "Брэйтон Прайм (Чертеж)", "count": 1, "ducats": 25},
    ]
    page.sync_account()

    row1 = page._item_widgets["p1"][0]
    assert row1.property("listed") is True
    assert "уже на продаже" in row1.toolTip()
    row1.clicked.emit()
    assert page._selected == set()  # listed item is ignored
    assert page._sel_bar.isHidden() is True

    # a free item selects fine
    page._item_widgets["p2"][0].clicked.emit()
    assert page._selected == {"p2"}
    # …and if it becomes listed meanwhile (its order appeared), it drops out of the selection
    ctrl.my_sell_orders_by_item = lambda: {"p1": dict(listed), "p2": dict(listed, itemId="p2")}
    page.sync_account()
    assert page._selected == set()
    assert page._sel_bar.isHidden() is True


def test_batch_sell_dialog_builds_orders_and_reports(new_window):
    from havvframe.ui.batch_sell_dialog import BatchSellDialog

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.my_sell_orders = lambda: []
    calls = []
    ctrl.market_batch_sell = lambda items: calls.append(items)
    items = [
        {"item_id": "p1", "name": "Бёрстон Прайм: Приёмник", "count": 2, "price": 4},
        {"item_id": "p2", "name": "Брэйтон Прайм (Чертеж)", "count": 1, "price": 9},
    ]
    dlg = BatchSellDialog(ctrl, items, parent=w)
    try:
        # 0.4.8: stat tiles instead of the sentence — copies → new orders → total orders.
        # 0.8.0 r2: «шт. к продаже» и «ордер/ордера/ордеров» вместо «предметов»/«лотов».
        assert dlg._stat_copies.text() == "3"  # 2 + 1 шт. к продаже
        assert dlg._stat_copies_cap.text() == "шт. к продаже"  # число — в плитке _stat_copies
        assert dlg._stat_new.text() == "2" and dlg._stat_new_cap.text() == "новых ордера"
        assert dlg._stat_total.text() == "2" and dlg._stat_total_cap.text() == "ордера всего"
        assert dlg._sub.isHidden() is True  # no extra sentence
        assert dlg._btn_sell.text() == "Продать"
        assert "17" in dlg._total.text()
        assert "пл." not in dlg._total.text()  # 0.4.8: platinum icon instead of «пл.»
        assert [s.value() for _it, s, _l in dlg._spins] == [4, 9]
        dlg._spins[0][1].setValue(5)
        assert "19" in dlg._total.text()  # 5×2 + 9×1
        dlg._btn_sell.click()
        assert calls == [[
            {"item_id": "p1", "name": "Бёрстон Прайм: Приёмник", "platinum": 5, "quantity": 2, "visible": True},
            {"item_id": "p2", "name": "Брэйтон Прайм (Чертеж)", "platinum": 9, "quantity": 1, "visible": True},
        ]]
        assert dlg._busy is True and dlg._btn_sell.isEnabled() is False
        dlg._on_progress(0, 2, "Бёрстон Прайм: Приёмник")
        assert "1 из 2" in dlg._status.text()
        dlg._on_done([
            {"item_id": "p1", "name": "Бёрстон Прайм: Приёмник", "ok": True, "message": ""},
            {"item_id": "p2", "name": "Брэйтон Прайм (Чертеж)", "ok": False, "message": "Достигнут лимит ордеров"},
        ])
        assert dlg._done is True
        assert dlg._btn_sell.text() == "Закрыть"
        assert "1 из 2" in dlg._status.text() and "лимит ордеров" in dlg._status.text()
    finally:
        dlg.close()


def test_batch_sell_dialog_custom_quantity(new_window):
    """0.8.0 (B2): количество в строке (1..count) уходит в payload и показывает остаток."""
    from havvframe.ui.batch_sell_dialog import BatchSellDialog

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.my_sell_orders = lambda: []
    calls = []
    ctrl.market_batch_sell = lambda items: calls.append(items)
    dlg = BatchSellDialog(
        ctrl,
        [
            {"item_id": "p1", "name": "Бёрстон Прайм: Приёмник", "count": 2, "price": 4},
            {"item_id": "p2", "name": "Брэйтон Прайм (Чертеж)", "count": 2, "price": 9},
        ],
        parent=w,
    )
    try:
        # по умолчанию в ордер идут все копии: поле количества = count
        assert [(it["item_id"], spin.value(), spin.maximum()) for it, spin, _ in dlg._qty_spins] == [
            ("p1", 2, 2),
            ("p2", 2, 2),
        ]
        assert [sub.text() for _it, _spin, sub in dlg._qty_spins] == ["×2 шт.", "×2 шт."]
        assert dlg._stat_copies.text() == "4"
        assert dlg._stat_copies_cap.text() == "шт. к продаже"
        assert dlg._qty_hint.isHidden() is True
        assert "26" in dlg._total.text()  # 4×2 + 9×2

        # уменьшаем количество в первой строке до 1 → остаток 1 шт. и quantity=1 в payload
        dlg._qty_spins[0][1].setValue(1)
        assert dlg._qty_spins[0][2].text() == "×2 шт. · останется 1 шт."
        assert dlg._qty_spins[1][2].text() == "×2 шт."  # вторая строка не тронута
        assert dlg._qty_hint.isHidden() is False
        assert "Останется в инвентаре: 1 шт." in dlg._qty_hint.text()
        assert dlg._stat_copies.text() == "3"  # 1 + 2 к продаже
        assert dlg._stat_copies_cap.text() == "шт. к продаже"
        assert "22" in dlg._total.text()  # 4×1 + 9×2

        dlg._btn_sell.click()
        assert calls == [[
            {"item_id": "p1", "name": "Бёрстон Прайм: Приёмник", "platinum": 4,
             "quantity": 1, "visible": True},
            {"item_id": "p2", "name": "Брэйтон Прайм (Чертеж)", "platinum": 9,
             "quantity": 2, "visible": True},
        ]]
    finally:
        dlg.close()


def test_batch_sell_dialog_counts_existing_lots(new_window):
    """0.4.7: плитки «X шт. к продаже → Y новых ордеров → Z ордеров всего» = existing + new."""
    from havvframe.ui.batch_sell_dialog import BatchSellDialog

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.my_sell_orders = lambda: [{"id": f"o{i}", "type": "sell"} for i in range(7)]
    dlg = BatchSellDialog(
        ctrl,
        [
            {"item_id": "p1", "name": "A", "count": 2, "price": 4},
            {"item_id": "p2", "name": "B", "count": 1, "price": 9},
            {"item_id": "p3", "name": "C", "count": 1, "price": 1},
        ],
        parent=w,
    )
    try:
        assert dlg._stat_copies.text() == "4"  # 2+1+1 копий
        assert dlg._stat_copies_cap.text() == "шт. к продаже"
        assert dlg._stat_new.text() == "3" and dlg._stat_new_cap.text() == "новых ордера"
        assert dlg._stat_total.text() == "10" and dlg._stat_total_cap.text() == "ордеров всего"
        # 0.8.0 r2: подсказка плитки тоже говорит «ордера», а не «лоты».
        assert dlg._stat_total_tile.toolTip() == (
            "Всего 10 ордеров: 3 новых + 7 уже на продаже"
        )
    finally:
        dlg.close()


def test_batch_sell_dialog_skips_items_already_on_sale(new_window):
    from havvframe.ui.batch_sell_dialog import BatchSellDialog

    w = new_window
    ctrl = w._controller
    existing = [
        {"id": "o1", "itemId": "p1", "type": "sell", "platinum": 4, "quantity": 1, "visible": True}
    ]
    ctrl.my_sell_orders_for = lambda item_id: existing if item_id == "p1" else []
    ctrl.my_sell_orders = lambda: list(existing)
    calls = []
    ctrl.market_batch_sell = lambda items: calls.append(items)
    dlg = BatchSellDialog(
        ctrl,
        [
            {"item_id": "p1", "name": "Бёрстон Прайм: Приёмник", "count": 2, "price": 4},
            {"item_id": "p2", "name": "Брэйтон Прайм (Чертеж)", "count": 1, "price": 9},
        ],
        parent=w,
    )
    try:
        assert dlg._listed == {"p1"}
        assert len(dlg._spins) == 1  # only p2 gets a price spin
        assert dlg._btn_sell.text() == "Продать"
        # 0.4.8: X=1 new lot, Z=1 existing + 1 new = 2 lots, copies = only p2 (1 шт.)
        assert dlg._stat_copies.text() == "1"
        assert dlg._stat_copies_cap.text() == "шт. к продаже"
        assert dlg._stat_new.text() == "1"
        assert dlg._stat_new_cap.text() == "новый ордер"
        assert dlg._stat_total.text() == "2"
        assert dlg._stat_total_cap.text() == "ордера всего"
        assert dlg._sub.isHidden() is False and dlg._sub.text() == "Уже на продаже — пропуск: 1 шт."
        dlg._btn_sell.click()
        assert [it["item_id"] for it in calls[0]] == ["p2"]
    finally:
        dlg.close()


def test_batch_sell_dialog_arcane_listed_by_rank_and_labels(new_window):
    """0.8.3: аркан-ячейки — key/rank, «Мистификаторы», listed по тому же рангу, подписи с рангом."""
    from PySide6.QtWidgets import QLabel

    from havvframe.ui.batch_sell_dialog import BatchSellDialog

    w = new_window
    ctrl = w._controller
    orders = {
        "i1": [{"id": "o5", "itemId": "i1", "type": "sell", "platinum": 90,
                "quantity": 1, "visible": True, "rank": 5}],
        # ордер без rank не должен блокировать аркан-ячейку (старый/неполный ответ WFM).
        "i3": [{"id": "onorank", "itemId": "i3", "type": "sell", "platinum": 8,
                "quantity": 1, "visible": True}],
    }
    ctrl.my_sell_orders_for = lambda iid: [dict(o) for o in orders.get(iid, [])]
    ctrl.my_sell_orders = lambda: [dict(o) for lst in orders.values() for o in lst]
    calls = []
    ctrl.market_batch_sell = lambda items: calls.append(items)
    items = [
        {"item_id": "i1", "key": "i1:5", "rank": 5, "per_trade": 1,
         "name": "Мистический Удар", "count": 1, "price": 90,
         "is_maxed": True, "rank_label": "макс. · 5 ур."},
        {"item_id": "i1", "key": "i1:0", "rank": 0, "per_trade": 1,
         "name": "Мистический Удар", "count": 3, "price": 8,
         "is_maxed": False, "rank_label": "0 ур."},
        {"item_id": "i2", "key": "i2:0", "rank": 0, "per_trade": 1,
         "name": "Мистическая Точность", "count": 4, "price": 8,
         "is_maxed": False, "rank_label": "0 ур."},
        {"item_id": "i3", "rank": 0, "per_trade": 1,
         "name": "Охота Эксодии", "count": 1, "price": 8, "is_maxed": False},
    ]
    dlg = BatchSellDialog(ctrl, items, parent=w)
    try:
        assert dlg._kicker == "Мистификаторы"
        by_key = {it["key"]: it for it in dlg._items}
        # key по умолчанию = item_id; rank_label fallback = «N ур.»; поля ячейки сохранены.
        assert "i3" in by_key and by_key["i3"]["rank_label"] == "0 ур."
        assert by_key["i1:5"]["is_maxed"] is True
        assert by_key["i1:5"]["rank_label"] == "макс. · 5 ур."
        assert by_key["i1:5"]["per_trade"] == 1
        # listed: точное совпадение item_id + rank (r5 блокирует r5, но не r0;
        # ордер без rank не блокирует аркан).
        assert dlg._listed == {"i1:5"}
        assert [it["key"] for it in dlg._pending()] == ["i1:0", "i2:0", "i3"]
        assert len(dlg._spins) == 3

        texts = [lab.text() for lab in dlg.findChildren(QLabel)]
        assert "×1 шт. · макс. · 5 ур. · уже выставлен — пропустить" in texts
        assert [sub.text() for _it, _spin, sub in dlg._qty_spins] == [
            "×3 шт. · 0 ур.", "×4 шт. · 0 ур.", "×1 шт. · 0 ур.",
        ]
        assert dlg._stat_copies.text() == "8"  # 3 + 4 + 1 (listed r5 не считается)
        assert dlg._stat_new.text() == "3"
        assert dlg._stat_total.text() == "5"  # 2 существующих + 3 новых

        # qty < count у аркан-ячейки: «останется K шт.» после ранга.
        dlg._qty_spins[1][1].setValue(2)  # i2:0: 4 → 2
        assert dlg._qty_spins[1][2].text() == "×4 шт. · 0 ур. · останется 2 шт."
        assert dlg._qty_hint.isHidden() is False
        assert "Останется в инвентаре: 2 шт." in dlg._qty_hint.text()
        assert dlg._stat_copies.text() == "6"  # 3 + 2 + 1

        dlg._btn_sell.click()
        assert calls == [[
            {"item_id": "i1", "name": "Мистический Удар", "platinum": 8, "quantity": 3,
             "visible": True, "key": "i1:0", "rank": 0, "per_trade": 1},
            {"item_id": "i2", "name": "Мистическая Точность", "platinum": 8, "quantity": 2,
             "visible": True, "key": "i2:0", "rank": 0, "per_trade": 1},
            {"item_id": "i3", "name": "Охота Эксодии", "platinum": 8, "quantity": 1,
             "visible": True, "key": "i3", "rank": 0, "per_trade": 1},
        ]]
    finally:
        dlg.close()

    # Без rank — прежний «Прайм хлам».
    plain = BatchSellDialog(ctrl, [{"item_id": "p1", "name": "A", "count": 1, "price": 4}], parent=w)
    try:
        assert plain._kicker == "Прайм хлам"
    finally:
        plain.close()


def test_batch_sell_dialog_arcane_prices_and_payload(new_window):
    """0.8.3: refresh по уникальным item_id; цена ранга (half-up) во все строки; payload с key/rank/per_trade."""
    from types import SimpleNamespace

    from havvframe.core.models import PriceQuote
    from havvframe.ui.batch_sell_dialog import BatchSellDialog

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.my_sell_orders = lambda: []
    refreshes: list[list[str]] = []
    ctrl.market_refresh_prices = lambda ids: refreshes.append(list(ids))
    calls = []
    ctrl.market_batch_sell = lambda items: calls.append(items)
    items = [
        {"item_id": "i1", "key": "i1:5", "rank": 5, "per_trade": 1,
         "name": "Мистический Удар", "count": 1, "price": 1,
         "is_maxed": True, "rank_label": "макс. · 5 ур."},
        {"item_id": "i1", "key": "i1:0", "rank": 0, "per_trade": 1,
         "name": "Мистический Удар", "count": 4, "price": 1,
         "is_maxed": False, "rank_label": "0 ур."},
        {"item_id": "i2", "key": "i2:1", "rank": 1, "per_trade": 1,
         "name": "Мистическая Точность", "count": 1, "price": 1,
         "is_maxed": False, "rank_label": "1 ур."},
        {"item_id": "p2", "name": "Бёрстон Прайм: Приёмник", "count": 2, "price": 5},
    ]
    dlg = BatchSellDialog(ctrl, items, parent=w)
    try:
        assert dlg._kicker == "Мистификаторы"
        assert [sub.text() for _it, _spin, sub in dlg._qty_spins] == [
            "×1 шт. · макс. · 5 ур.",
            "×4 шт. · 0 ур.",
            "×1 шт. · 1 ур. · ≈ 1 (оценка)",  # r1..max−1 без unit → оценка, unit=price
            "×2 шт.",
        ]
        assert [s.value() for _it, s, _l in dlg._spins] == [1, 1, 1, 5]

        # «Проверить цены» шлёт уникальные item_id pending в порядке появления (i1 — один раз).
        dlg._btn_refresh.click()
        assert refreshes == [["i1", "i2", "p2"]]
        assert dlg._price_busy is True and dlg._price_wait == {"i1", "i2", "p2"}

        quote = PriceQuote(
            item_id="i1", available=True, arcane=True, max_rank=5,
            rank0_unit=7.5, max_unit=90.0, unit_price=7.5, platinum=8, per_trade=1,
        )
        dlg._on_price_updated("i1", quote)
        # одна строка item_id = один ответ: r5=90, r0=7.5→8 (half-up), r2=22.5→23.
        assert [s.value() for _it, s, _l in dlg._spins] == [90, 8, 1, 5]
        assert dlg._price_ok == 1 and dlg._price_busy is True
        assert "133" in dlg._total.text()  # 90×1 + 8×4 + 1×1 + 5×2
        assert [sub.text() for _it, _spin, sub in dlg._qty_spins] == [
            "×1 шт. · макс. · 5 ур.",
            "×4 шт. · 0 ур.\n7,5 → 8 при продаже",  # рыночный r0 с дробным unit — без «≈»
            "×1 шт. · 1 ур. · ≈ 1 (оценка)",
            "×2 шт.",
        ]

        dlg._on_price_updated("i2", quote)  # rank 1: rank0_unit × 3 = 22.5 → 23
        assert [s.value() for _it, s, _l in dlg._spins] == [90, 8, 23, 5]
        assert dlg._price_ok == 2 and dlg._price_busy is True
        assert "155" in dlg._total.text()
        assert [sub.text() for _it, _spin, sub in dlg._qty_spins] == [
            "×1 шт. · макс. · 5 ур.",
            "×4 шт. · 0 ур.\n7,5 → 8 при продаже",
            "×1 шт. · 1 ур. · ≈ 22,5 (оценка)\n22,5 → 23 при продаже",
            "×2 шт.",
        ]

        dlg._on_price_updated("p2", SimpleNamespace(unit_price=6.0, platinum=6, per_trade=1))
        assert [s.value() for _it, s, _l in dlg._spins] == [90, 8, 23, 6]
        assert dlg._price_ok == 3 and dlg._price_busy is False
        assert "157" in dlg._total.text()  # 90 + 32 + 23 + 12
        assert dlg._btn_refresh.text() == "Проверить цены"

        dlg._btn_sell.click()
        assert calls == [[
            {"item_id": "i1", "name": "Мистический Удар", "platinum": 90, "quantity": 1,
             "visible": True, "key": "i1:5", "rank": 5, "per_trade": 1},
            {"item_id": "i1", "name": "Мистический Удар", "platinum": 8, "quantity": 4,
             "visible": True, "key": "i1:0", "rank": 0, "per_trade": 1},
            {"item_id": "i2", "name": "Мистическая Точность", "platinum": 23, "quantity": 1,
             "visible": True, "key": "i2:1", "rank": 1, "per_trade": 1},
            {"item_id": "p2", "name": "Бёрстон Прайм: Приёмник", "platinum": 6, "quantity": 2,
             "visible": True},
        ]]
    finally:
        dlg.close()


# --------------------------------------------------------------------------- 0.4.4: «Мои ордера» rows
def test_market_orders_tab_rows_and_actions(new_window):
    from PySide6.QtWidgets import QLabel, QPushButton

    w = new_window
    page = w._market_page
    ctrl = w._controller

    class _Cat:
        def get_item(self, item_id):
            return {
                "p1": {"ru_name": "Бёрстон Прайм: Приёмник", "category": "prime_part"},
                "p2": {"ru_name": "Мистический Удар", "category": "other"},
            }.get(item_id)

    ctrl.catalog = _Cat()
    ctrl.market_account_status = lambda: {
        "available": True, "logged_in": True, "name": "Tenno", "verified": True, "orders": 2,
    }
    ctrl.my_sell_orders = lambda: [
        {"id": "o1", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True},
        {"id": "o2", "itemId": "p2", "type": "sell", "platinum": 5, "quantity": 1, "visible": False},
    ]
    ctrl.my_sell_orders_for = lambda item_id: [
        o for o in ctrl.my_sell_orders() if o["itemId"] == item_id
    ]
    w.show_page("market")
    page.refresh_account_ui()

    assert len(page._order_rows) == 2
    labels = [lab.text() for lab in page._orders_body.findChildren(QLabel)]
    assert "ПРАЙМ ХЛАМ — 1" in labels and "ДРУГОЕ — 1" in labels
    assert any("Бёрстон Прайм: Приёмник" in s for s in labels)
    assert any("8 пл." in s for s in labels) and any("×2 шт." in s for s in labels)
    assert any(s == "скрыт" for s in labels) and any(s == "видимый" for s in labels)
    assert "видимых: 1 · скрытых: 1" in page._orders_summary.text()

    updates = []
    ctrl.market_update_order = lambda order_id, **kw: updates.append((order_id, kw))
    row1 = page._order_rows[0]
    btns = {b.text(): b for b in row1.findChildren(QPushButton)}
    assert {"Изменить", "Скрыть", "Продано", "Отменить"} <= set(btns)
    btns["Скрыть"].click()
    assert updates[-1] == ("o1", {"visible": False})
    row2 = page._order_rows[1]
    btns2 = {b.text(): b for b in row2.findChildren(QPushButton)}
    assert "Показать" in btns2
    btns2["Показать"].click()
    assert updates[-1] == ("o2", {"visible": True})

    deletes = []
    ctrl.market_delete_order = lambda order_id: deletes.append(order_id)
    btn_del = btns["Отменить"]
    btn_del.click()
    assert deletes == [] and "Точно отменить" in btn_del.text()
    btn_del.click()
    assert deletes == ["o1"]

    # 0.6.10: «Продано» → диалог «сколько штук продано» → market_mark_sold(id, qty)
    solds = []
    ctrl.market_mark_sold = lambda order_id, qty=None: solds.append((order_id, qty))
    btn_sold = btns["Продано"]
    btn_sold.click()
    dlg = page._sold_dialog
    assert dlg is not None and dlg._order_id == "o1"
    assert dlg._qty_spin.value() == 1  # 0.7.0: по умолчанию 1 шт. (безопасно)
    dlg._qty_spin.setValue(2)
    assert "остаток" in dlg._hint.text().lower() or "всё" in dlg._hint.text().lower()
    dlg._qty_spin.setValue(1)
    dlg._btn_sold.click()
    assert solds == [("o1", 1)]

    # «Изменить» opens the sell dialog prefilled from the existing order
    page.refresh_account_ui()
    row1 = page._order_rows[0]
    edit_btn = next(b for b in row1.findChildren(QPushButton) if b.text() == "Изменить")
    edit_btn.click()
    dlg = page._sell_dialog
    assert dlg is not None and dlg._item_id == "p1"
    assert dlg._price_spin.value() == 8 and dlg._qty_spin.value() == 2
    dlg.close()

    # empty state: a pretty hint + «Открыть „Прайм хлам“» button
    ctrl.my_sell_orders = lambda: []
    page.refresh_account_ui()
    assert page._order_rows == []
    labels = [lab.text() for lab in page._orders_body.findChildren(QLabel)]
    assert any("ордеров на продажу пока нет" in s for s in labels)
    open_btn = next(b for b in page._orders_body.findChildren(QPushButton) if "Прайм хлам" in b.text())
    open_btn.click()
    assert w._current == "inventory"
    assert w._inventory_page._tab == "prime"


# --------------------------------------------------------------------------- 0.8.2: «Мои ордера» — поиск/сортировка/массовые действия
def _set_up_market_orders(w, orders, items):
    """Стенд 0.8.2: каталог (RU/EN имена), залогиненный аккаунт и заданный список ордеров."""
    ctrl = w._controller

    class _Cat:
        def get_item(self, item_id):
            return items.get(item_id)

    ctrl.catalog = _Cat()
    ctrl.market_account_status = lambda: {
        "available": True, "logged_in": True, "name": "Tenno", "verified": True,
        "orders": len(orders),
    }
    ctrl.my_sell_orders = lambda: list(orders)
    ctrl.my_sell_orders_for = lambda item_id: [
        o for o in ctrl.my_sell_orders() if o.get("itemId") == item_id
    ]
    w.show_page("market")
    page = w._market_page
    page.refresh_account_ui()
    return page


def test_market_orders_edit_opens_matching_arcane_order(new_window):
    """0.8.3: «Изменить» в каждой строке аркан-предмета открывает SellDialog своего ордера (r0/r5)."""
    from PySide6.QtWidgets import QPushButton

    w = new_window
    items = {"i1": {"ru_name": "Мистический Удар", "category": "other"}}
    orders = [
        {"id": "o5", "itemId": "i1", "type": "sell", "platinum": 90,
         "quantity": 1, "visible": True, "rank": 5},
        {"id": "o0", "itemId": "i1", "type": "sell", "platinum": 8,
         "quantity": 4, "visible": True, "rank": 0},
    ]
    page = _set_up_market_orders(w, orders, items)
    ctrl = w._controller
    updates = []
    ctrl.market_update_order = lambda oid, **kw: updates.append((oid, kw))
    assert [r.property("orderId") for r in page._order_rows] == ["o5", "o0"]

    # Строка r5 → диалог именно o5 (цена/кол-во/ранг из него), PATCH на o5.
    row5 = page._order_rows[0]
    next(b for b in row5.findChildren(QPushButton) if b.text() == "Изменить").click()
    dlg5 = page._sell_dialog
    assert dlg5 is not None
    try:
        assert dlg5._order["id"] == "o5" and dlg5._rank == 5
        assert dlg5._price_spin.value() == 90 and dlg5._qty_spin.value() == 1
        assert "ранг 5" in dlg5._summary.text()
        dlg5._price_spin.setValue(95)
        dlg5._btn_primary.click()
        assert updates[-1] == ("o5", {"platinum": 95, "quantity": 1, "visible": True})
        dlg5._on_action("update", True, "")
    finally:
        dlg5.close()
        page._sell_dialog = None

    # Строка r0 (тот же item_id!) → диалог o0, а не снова первый видимый o5; PATCH на o0.
    row0 = page._order_rows[1]
    next(b for b in row0.findChildren(QPushButton) if b.text() == "Изменить").click()
    dlg0 = page._sell_dialog
    assert dlg0 is not None
    try:
        assert dlg0._order["id"] == "o0" and dlg0._rank == 0
        assert dlg0._price_spin.value() == 8 and dlg0._qty_spin.value() == 4
        assert "ранг 0" in dlg0._summary.text()
        dlg0._price_spin.setValue(9)
        dlg0._qty_spin.setValue(3)
        dlg0._btn_primary.click()
        assert updates[-1] == ("o0", {"platinum": 9, "quantity": 3, "visible": True})
    finally:
        dlg0.close()
        page._sell_dialog = None


def test_market_orders_search_ru_en_and_yo(new_window):
    """0.8.2: поиск по RU/EN названию и slug, «ё»=«е», счётчики групп, пустое состояние и сброс."""
    w = new_window
    items = {
        "p1": {"ru_name": "Зефир Прайм: Приёмник", "en_name": "Zephyr Prime: Receiver",
               "category": "prime_part"},
        "p2": {"ru_name": "Бёрстон Прайм: Приёмник", "en_name": "Burston Prime: Receiver",
               "category": "prime_part"},
        "p3": {"ru_name": "Мистический Удар", "en_name": "Arcane Strike", "category": "other"},
    }
    orders = [
        {"id": "o1", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True},
        {"id": "o2", "itemId": "p2", "type": "sell", "platinum": 5, "quantity": 1, "visible": True},
        {"id": "o3", "itemId": "p3", "type": "sell", "platinum": 12, "quantity": 1, "visible": False},
    ]
    page = _set_up_market_orders(w, orders, items)

    # Хуки тулбара и свойства строк для тестов.
    assert page._toolbar.isHidden() is False
    assert page._search.isHidden() is False and page._sort_combo.isHidden() is False
    assert [r.property("orderId") for r in page._order_rows] == ["o1", "o2", "o3"]
    rows = {r.property("orderId"): r for r in page._order_rows}
    assert rows["o1"].property("groupKey") == "prime"
    assert rows["o3"].property("groupKey") == "other"
    assert rows["o1"].property("orderPrice") == 8
    assert rows["o1"].property("orderHidden") is False
    assert rows["o3"].property("orderHidden") is True
    assert "zephyr prime receiver" in rows["o1"].property("searchText")

    def shown():
        return [r.property("orderId") for r in page._order_rows if not r.isHidden()]

    # EN (имя/слова), RU, регистр и взаимозаменяемость «ё»/«е».
    for query, expected in (
        ("zephyr", ["o1"]),
        ("receiver", ["o1", "o2"]),
        ("ZEPHYR RECEIVER", ["o1"]),
        ("зефир", ["o1"]),
        ("зёфир", ["o1"]),
        ("приёмник", ["o1", "o2"]),
        ("приемник", ["o1", "o2"]),
        ("удар", ["o3"]),
    ):
        page._search.setText(query)
        assert shown() == expected, query
        assert page._no_results.isHidden() is True, query

    # Группа без совпадений скрыта; счётчик группы — по видимым строкам; сводка — «найдено».
    page._search.setText("zephyr")
    group_texts = {
        h.property("groupKey"): getattr(h, "_title_label").text() for h in page._group_headers
    }
    assert group_texts["prime"] == "ПРАЙМ ХЛАМ — 1"
    assert all(
        h.isHidden() for h in page._group_headers if h.property("groupKey") == "other"
    )
    assert page._orders_summary.text().endswith("найдено: 1")

    # Пустое состояние поиска: текст с запросом, кнопка сброса; шапка и группы скрыты.
    page._search.setText("нетакого")
    assert shown() == []
    assert page._no_results.isHidden() is False
    assert page._no_results_label.text() == "Ничего не найдено по запросу «нетакого»"
    assert page._no_results_btn.text() == "Сбросить поиск"
    assert page._table_head.isHidden() is True
    assert all(h.isHidden() for h in page._group_headers)
    assert "найдено: 0" in page._orders_summary.text()

    # «Сбросить поиск» возвращает все строки и убирает пустое состояние.
    page._no_results_btn.click()
    assert page._search.text() == "" and page._search_query == ""
    assert page._no_results.isHidden() is True
    assert shown() == ["o1", "o2", "o3"]
    assert "найдено:" not in page._orders_summary.text()


def test_market_orders_search_combines_with_visibility_filter(new_window):
    """0.8.2: поиск + чипы ВСЕ/ВИДИМЫЕ/СКРЫТЫЕ; пустые состояния и их кнопки сброса."""
    w = new_window
    items = {
        "p1": {"ru_name": "Зефир Прайм: Приёмник", "category": "prime_part"},
        "p2": {"ru_name": "Бёрстон Прайм: Приёмник", "category": "prime_part"},
        "p3": {"ru_name": "Мистический Удар", "category": "other"},
    }
    orders = [
        {"id": "o1", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True},
        {"id": "o2", "itemId": "p2", "type": "sell", "platinum": 5, "quantity": 1, "visible": True},
        {"id": "o3", "itemId": "p3", "type": "sell", "platinum": 12, "quantity": 1, "visible": False},
    ]
    page = _set_up_market_orders(w, orders, items)

    def shown():
        return [r.property("orderId") for r in page._order_rows if not r.isHidden()]

    # «удар» есть только у скрытого o3: при чипе «СКРЫТЫЕ» он виден, при «ВИДИМЫЕ» — пусто.
    page._search.setText("удар")
    assert shown() == ["o3"]
    assert page._orders_summary.text().endswith("найдено: 1")
    page._filter_buttons["hidden"].click()
    assert page._order_filter == "hidden"
    assert shown() == ["o3"]
    assert page._orders_summary.text().endswith("найдено во всех: 1 · показано: 1")
    page._filter_buttons["visible"].click()
    assert page._order_filter == "visible"
    assert shown() == []
    # MF2 (B): совпадение по всем есть (o3), но фильтр «ВИДИМЫЕ» его скрыл.
    assert page._no_results.isHidden() is False
    assert page._no_results_label.text() == "В этом фильтре совпадений нет"
    assert page._no_results_mode == "search_filter"
    assert page._no_results_btn.text() == "Сбросить поиск"
    assert page._no_results_btn.isHidden() is False
    assert page._no_results_all_btn.isHidden() is False
    assert page._no_results_all_btn.text() == "Искать во всех"
    # Порядок кнопок в B: [Искать во всех][Сбросить поиск].
    btns_row = page._no_results_btn.parentWidget()
    assert [
        btns_row.layout().itemAt(i).widget().text()
        for i in range(btns_row.layout().count())
    ] == ["Искать во всех", "Сбросить поиск"]
    assert page._orders_summary.text().endswith("найдено во всех: 1 · показано: 0")
    assert page._btn_hide_all.isEnabled() is False and page._btn_cancel_all.isEnabled() is False

    # «Искать во всех» снимает фильтр, поисковый запрос сохраняется → снова виден o3.
    page._no_results_all_btn.click()
    assert page._order_filter == "all" and page._search.text() == "удар"
    assert shown() == ["o3"]
    assert page._no_results.isHidden() is True
    assert page._orders_summary.text().endswith("найдено: 1")

    # Снова «ВИДИМЫЕ» → B; «Сбросить поиск» чистит запрос, но фильтр остаётся.
    page._filter_buttons["visible"].click()
    assert page._no_results_mode == "search_filter"
    page._no_results_btn.click()
    assert page._search.text() == "" and page._order_filter == "visible"
    assert shown() == ["o1", "o2"]
    assert page._no_results.isHidden() is True
    assert page._orders_summary.text().endswith("показано: 2")

    # Нет совпадений по всем ордерам (при активном фильтре) → старый label, all-btn скрыта.
    page._search.setText("нетакого")
    assert shown() == []
    assert page._no_results_mode == "search"
    assert page._no_results_label.text() == "Ничего не найдено по запросу «нетакого»"
    assert page._no_results_all_btn.isHidden() is True
    assert page._no_results_btn.isHidden() is False
    assert page._orders_summary.text().endswith("найдено во всех: 0 · показано: 0")
    page._no_results_btn.click()
    assert page._search.text() == "" and page._order_filter == "visible"
    assert shown() == ["o1", "o2"]

    # Пустое состояние фильтра без поиска (C): «В ЭТОМ ФИЛЬТРЕ ОРДЕРОВ НЕТ» + «Показать все».
    orders[2]["visible"] = True  # теперь скрытых ордеров нет вообще
    page.refresh_account_ui()
    page._filter_buttons["hidden"].click()
    assert page._order_filter == "hidden" and shown() == []
    assert page._no_results.isHidden() is False
    assert page._no_results_mode == "filter"
    assert page._no_results_label.text() == "В ЭТОМ ФИЛЬТРЕ ОРДЕРОВ НЕТ"
    assert page._no_results_btn.text() == "Показать все"
    assert page._no_results_all_btn.isHidden() is True
    page._no_results_btn.click()
    assert page._order_filter == "all"
    assert shown() == ["o1", "o2", "o3"]
    assert page._no_results.isHidden() is True
    assert page._no_results_mode == ""


def test_market_orders_bulk_scope_respects_search_and_filter(new_window, qapp):
    """0.8.2 r4 MF1/MF2: массовые — только показанные; адаптивные confirm-тексты/тултипы; disabled."""
    w = new_window
    items = {
        "p1": {"ru_name": "Зефир Прайм: Приёмник", "en_name": "Zephyr Prime: Receiver",
               "category": "prime_part"},
        "p2": {"ru_name": "Бёрстон Прайм: Приёмник", "en_name": "Burston Prime: Receiver",
               "category": "prime_part"},
        "p3": {"ru_name": "Зефир Прайм: Система", "en_name": "Zephyr Prime: Systems",
               "category": "prime_part"},
        "p4": {"ru_name": "Мистический Удар", "en_name": "Arcane Strike", "category": "other"},
    }
    orders = [
        {"id": "o1", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True},
        {"id": "o2", "itemId": "p2", "type": "sell", "platinum": 5, "quantity": 1, "visible": True},
        {"id": "o3", "itemId": "p3", "type": "sell", "platinum": 20, "quantity": 1, "visible": False},
        {"id": "o4", "itemId": "p4", "type": "sell", "platinum": 12, "quantity": 1, "visible": True},
    ]
    page = _set_up_market_orders(w, orders, items)
    ctrl = w._controller
    calls: list[tuple] = []
    ctrl.market_hide_all_orders = lambda ids: calls.append(("hide", list(ids)))
    ctrl.market_cancel_all_orders = lambda ids: calls.append(("cancel", list(ids)))

    # Без поиска/фильтра область — все показанные (= все ордера); старые confirm-тексты.
    assert page._bulk_scope_active() is False
    assert page._bulk_targets("hide") == ["o1", "o2", "o4"]
    assert page._bulk_targets("cancel") == ["o1", "o2", "o3", "o4"]
    assert page._bulk_armed_label("hide", 3) == "Точно скрыть все 3?"
    assert page._bulk_armed_label("cancel", 4) == "Точно отменить все 4?"

    # Поиск «zephyr» → показаны o1 (видимый) и o3 (скрытый): hide только o1, cancel o1+o3.
    page._search.setText("zephyr")
    assert page._bulk_scope_active() is True
    assert page._bulk_targets("hide") == ["o1"]
    assert page._bulk_targets("cancel") == ["o1", "o3"]
    assert page._bulk_armed_label("hide", 1) == "Точно скрыть 1 видимый?"
    assert page._bulk_armed_label("hide", 5) == "Точно скрыть 5 видимых?"
    assert page._bulk_armed_label("cancel", 1) == "Точно отменить 1 показанный?"
    assert page._bulk_armed_label("cancel", 2) == "Точно отменить 2 показанных?"
    assert page._bulk_armed_label("cancel", 5) == "Точно отменить 5 показанных?"
    hide_tip = page._btn_hide_all.toolTip()
    cancel_tip = page._btn_cancel_all.toolTip()
    assert "Скрыть 1 видимый среди показанных (поиск/фильтр)" in hide_tip
    assert "Отменить 2 показанных" in cancel_tip
    assert "действует на показанные (поиск/фильтр)" in cancel_tip
    assert "(в два клика)" in hide_tip and "(в два клика)" in cancel_tip
    assert page._btn_hide_all.isEnabled() is True and page._btn_cancel_all.isEnabled() is True

    # Armed-текст адаптивный; смена поиска сбрасывает armed, не вызывая контроллер.
    page._btn_hide_all.click()
    assert page._bulk_armed == "hide" and page._btn_hide_all.text() == "Точно скрыть 1 видимый?"
    assert calls == []
    page._search.setText("receiver")
    assert page._bulk_armed is None and page._btn_hide_all.text() == "Скрыть всё"
    assert calls == []

    # Подтверждение hide в области поиска: в контроллер уходит только видимый среди показанных o1.
    page._search.setText("zephyr")
    page._btn_hide_all.click()
    assert page._btn_hide_all.text() == "Точно скрыть 1 видимый?"
    page._btn_hide_all.click()
    assert calls == [("hide", ["o1"])]
    assert page._bulk_busy == "hide"
    ctrl.orders_bulk_done.emit(
        {"action": "hide_all", "ok": 1, "total": 1, "failed": [], "ok_ids": ["o1"]}
    )
    qapp.processEvents()
    assert page._bulk_busy == "" and page._bulk_armed is None

    # Фильтр «ВИДИМЫЕ» при поиске: показан только o1; cancel считает только показанные.
    page._filter_buttons["visible"].click()
    assert page._bulk_targets("hide") == ["o1"]
    assert page._bulk_targets("cancel") == ["o1"]
    assert page._orders_summary.text().endswith("найдено во всех: 2 · показано: 1")
    assert page._bulk_armed_label("cancel", 1) == "Точно отменить 1 показанный?"
    assert "Отменить 1 показанный" in page._btn_cancel_all.toolTip()

    # Фильтр «СКРЫТЫЕ» при поиске: показан только скрытый o3 → hide disabled, cancel enabled.
    page._filter_buttons["hidden"].click()
    assert page._bulk_targets("hide") == []
    assert page._bulk_targets("cancel") == ["o3"]
    assert page._btn_hide_all.isEnabled() is False
    assert page._btn_cancel_all.isEnabled() is True
    assert "уже скрыты" in page._btn_hide_all.toolTip()
    assert "(в два клика)" not in page._btn_hide_all.toolTip()  # disabled — без подсказки о 2 кликах
    page._btn_cancel_all.click()
    assert page._bulk_armed == "cancel"
    assert page._btn_cancel_all.text() == "Точно отменить 1 показанный?"
    page._btn_cancel_all.click()
    assert calls[-1] == ("cancel", ["o3"])
    ctrl.orders_bulk_done.emit(
        {"action": "cancel_all", "ok": 1, "total": 1, "failed": [], "ok_ids": ["o3"]}
    )
    qapp.processEvents()
    assert page._bulk_busy == ""

    # «удар» + «СКРЫТЫЕ»: совпадений в фильтре нет → B; обе массовые disabled, без «(в два клика)».
    page._search.setText("удар")
    assert page._order_filter == "hidden"
    assert page._no_results_mode == "search_filter"
    assert page._orders_summary.text().endswith("найдено во всех: 1 · показано: 0")
    assert page._btn_hide_all.isEnabled() is False and page._btn_cancel_all.isEnabled() is False
    assert "Нет показанных ордеров" in page._btn_hide_all.toolTip()
    assert "Нет показанных ордеров" in page._btn_cancel_all.toolTip()
    assert "(в два клика)" not in page._btn_hide_all.toolTip()
    assert "(в два клика)" not in page._btn_cancel_all.toolTip()

    # «Искать во всех»: фильтр all, запрос сохранён → виден o4, массовые снова активны.
    page._no_results_all_btn.click()
    assert page._order_filter == "all" and page._search.text() == "удар"
    assert page._bulk_targets("hide") == ["o4"]
    assert page._bulk_targets("cancel") == ["o4"]
    assert page._btn_hide_all.isEnabled() is True and page._btn_cancel_all.isEnabled() is True
    assert page._orders_summary.text().endswith("найдено: 1")

    # Смена фильтра тоже сбрасывает armed (подпись возвращается, контроллер не вызван).
    page._btn_hide_all.click()
    assert page._bulk_armed == "hide" and page._btn_hide_all.text() == "Точно скрыть 1 видимый?"
    before = list(calls)
    page._filter_buttons["hidden"].click()
    assert page._bulk_armed is None and page._btn_hide_all.text() == "Скрыть всё"
    assert calls == before


def test_market_orders_summary_tooltip_and_fit_at_1000(new_window, qapp):
    """0.8.2 r4b MF3: короткая сводка при поиске/фильтре, полный разбор — в tooltip; не обрезается на 1000×660."""
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest

    w = new_window
    w.resize(1000, 660)
    w.show()
    qapp.processEvents()
    items = {
        "p1": {"ru_name": "Зефир Прайм: Приёмник", "en_name": "Zephyr Prime: Receiver",
               "category": "prime_part"},
        "p2": {"ru_name": "Бёрстон Прайм: Приёмник", "en_name": "Burston Prime: Receiver",
               "category": "prime_part"},
        "p3": {"ru_name": "Мистический Удар", "en_name": "Arcane Strike", "category": "other"},
    }
    orders = [
        {"id": "o1", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True},
        {"id": "o2", "itemId": "p2", "type": "sell", "platinum": 5, "quantity": 1, "visible": True},
        {"id": "o3", "itemId": "p3", "type": "sell", "platinum": 12, "quantity": 1, "visible": False},
    ]
    page = _set_up_market_orders(w, orders, items)
    QTest.qWait(150)
    qapp.processEvents()

    base = "ордеров на продажу: 3 · видимых: 2 · скрытых: 1"
    summary = page._orders_summary

    def check_fit():
        qapp.processEvents()
        assert summary.isVisible() is True
        assert summary.width() >= summary.sizeHint().width(), (
            summary.text(), summary.width(), summary.sizeHint().width(),
        )
        for btn in (page._btn_hide_all, page._btn_cancel_all):
            assert btn.isVisible() is True
            assert btn.width() >= btn.sizeHint().width(), (
                btn.text(), btn.width(), btn.sizeHint().width(),
            )
            right = btn.mapTo(page, QPoint(0, 0)).x() + btn.width()
            assert right <= page.width() - 28 + 1, (btn.text(), right, page.width())

    # idle: базовая сводка, она же в tooltip.
    assert summary.text() == base
    assert summary.toolTip() == base
    check_fit()

    # Поиск при фильтре all: только «найдено: N»; полный разбор — в tooltip.
    page._search.setText("zephyr")
    assert summary.text() == "найдено: 1"
    assert summary.toolTip() == (
        base + "\nПоказано: 1 из 3 · найдено: 1 · поиск: «zephyr»"
    )
    check_fit()

    # Только фильтр «СКРЫТЫЕ»: только «показано: M».
    page._search.setText("")
    page._filter_buttons["hidden"].click()
    assert summary.text() == "показано: 1"
    assert summary.toolTip() == base + "\nПоказано: 1 из 3 · фильтр: СКРЫТЫЕ"
    check_fit()

    # Поиск + фильтр «ВИДИМЫЕ»: совпадения receiver есть в обоих видимых ордерах.
    page._search.setText("receiver")
    page._filter_buttons["visible"].click()
    assert summary.text() == "найдено во всех: 2 · показано: 2"
    assert summary.toolTip() == (
        base + "\nПоказано: 2 из 3 · найдено во всех: 2 · поиск: «receiver» · фильтр: ВИДИМЫЕ"
    )
    check_fit()

    # «удар» + «ВИДИМЫЕ»: совпадение (скрытый o3) есть, показано 0 → короткая сводка.
    page._search.setText("удар")
    assert summary.text() == "найдено во всех: 1 · показано: 0"
    assert summary.toolTip() == (
        base + "\nПоказано: 0 из 3 · найдено во всех: 1 · поиск: «удар» · фильтр: ВИДИМЫЕ"
    )
    check_fit()

    # Armed hide при поиске: сводка остаётся короткой, кнопка с адаптивным текстом не обрезается.
    page._filter_buttons["all"].click()
    page._search.setText("zephyr")
    page._btn_hide_all.click()
    assert page._bulk_armed == "hide"
    assert page._btn_hide_all.text() == "Точно скрыть 1 видимый?"
    assert summary.text() == "найдено: 1"
    check_fit()
    page._reset_bulk_arm()

    # Idle + armed cancel: длинная база и «Точно отменить все 3?» помещаются на 1000×660.
    page._search.setText("")
    page._filter_buttons["all"].click()
    assert summary.text() == base
    page._btn_cancel_all.click()
    assert page._btn_cancel_all.text() == "Точно отменить все 3?"
    check_fit()
    page._reset_bulk_arm()


def test_market_orders_sort_within_groups_price_and_created(new_window):
    """0.8.2: сортировка внутри групп — цена ↑/↓, createdAt (старые/новые), fallback порядка WFM."""
    w = new_window
    items = {
        "p1": {"ru_name": "A1", "category": "prime_part"},
        "p2": {"ru_name": "A2", "category": "prime_part"},
        "p3": {"ru_name": "A3", "category": "prime_part"},
        "p4": {"ru_name": "B1", "category": "other"},
        "p5": {"ru_name": "B2", "category": "other"},
    }
    orders = [
        {"id": "o1", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 1, "visible": True,
         "createdAt": "2026-01-02T10:00:00Z"},
        {"id": "o2", "itemId": "p2", "type": "sell", "platinum": 20, "quantity": 1, "visible": True,
         "createdAt": "2026-01-03T10:00:00Z"},
        {"id": "o3", "itemId": "p3", "type": "sell", "platinum": 5, "quantity": 1, "visible": True,
         "createdAt": "2026-01-01T10:00:00Z"},
        {"id": "o4", "itemId": "p4", "type": "sell", "platinum": 12, "quantity": 1, "visible": True,
         "createdAt": "2026-01-05T10:00:00Z"},
        {"id": "o5", "itemId": "p5", "type": "sell", "platinum": 3, "quantity": 1, "visible": True,
         "createdAt": "2026-01-04T10:00:00Z"},
    ]
    page = _set_up_market_orders(w, orders, items)
    assert [page._sort_combo.itemData(i) for i in range(page._sort_combo.count())] == [
        "wf", "price_asc", "price_desc", "oldest", "newest",
    ]
    assert page._order_sort == "wf"

    def ids():
        return [r.property("orderId") for r in page._order_rows]

    def pick(key):
        idx = page._sort_combo.findData(key)
        assert idx >= 0, key
        page._sort_combo.setCurrentIndex(idx)
        assert page._order_sort == key

    assert ids() == ["o1", "o2", "o3", "o4", "o5"]  # группы: ПРАЙМ ХЛАМ → ДРУГОЕ (как на WFM)
    pick("price_asc")
    assert ids() == ["o3", "o1", "o2", "o5", "o4"]
    pick("price_desc")
    assert ids() == ["o2", "o1", "o3", "o4", "o5"]
    pick("oldest")
    assert ids() == ["o3", "o1", "o2", "o5", "o4"]
    pick("newest")
    assert ids() == ["o2", "o1", "o3", "o4", "o5"]
    # Группы не смешиваются: все prime-строки раньше other-строк.
    assert [r.property("groupKey") for r in page._order_rows] == (
        ["prime"] * 3 + ["other"] * 2
    )

    # createdAt нет ни у одного ордера → fallback: порядок WFM (новые первыми).
    for o in orders:
        o.pop("createdAt")
    page.refresh_account_ui()
    assert page._order_sort == "newest"
    assert ids() == ["o1", "o2", "o3", "o4", "o5"]
    pick("oldest")
    assert ids() == ["o3", "o2", "o1", "o5", "o4"]


def test_market_orders_bulk_hide_and_cancel_two_step(new_window, qapp):
    """0.8.2: «Скрыть всё» (только видимые) / «Отменить всё» (все) — armed→confirm, busy, прогресс, сброс."""
    w = new_window
    items = {
        "p1": {"ru_name": "A1", "category": "prime_part"},
        "p2": {"ru_name": "A2", "category": "prime_part"},
        "p3": {"ru_name": "B1", "category": "other"},
    }
    orders = [
        {"id": "o1", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True},
        {"id": "o2", "itemId": "p2", "type": "sell", "platinum": 5, "quantity": 1, "visible": False},
        {"id": "o3", "itemId": "p3", "type": "sell", "platinum": 12, "quantity": 1, "visible": True},
    ]
    page = _set_up_market_orders(w, orders, items)
    ctrl = w._controller
    calls: list[tuple] = []
    # Batch-методы не эмитят orders_bulk_done: busy/прогресс проверяем до ручного завершения.
    ctrl.market_hide_all_orders = lambda ids: calls.append(("hide", list(ids)))
    ctrl.market_cancel_all_orders = lambda ids: calls.append(("cancel", list(ids)))

    assert page._order_counts == (3, 2, 1)
    assert page._btn_hide_all.isEnabled() is True and page._btn_cancel_all.isEnabled() is True
    assert page._btn_hide_all.text() == "Скрыть всё"
    assert page._btn_cancel_all.text() == "Отменить всё"

    # 1-й клик — armed-подтверждение, контроллер не вызван; число = только видимые (2).
    page._btn_hide_all.click()
    assert page._bulk_armed == "hide" and calls == []
    assert page._btn_hide_all.text() == "Точно скрыть все 2?"

    # Переключение на «Отменить всё» сбрасывает прежний armed и считает все 3 ордера.
    page._btn_cancel_all.click()
    assert page._bulk_armed == "cancel" and calls == []
    assert page._btn_hide_all.text() == "Скрыть всё"
    assert page._btn_cancel_all.text() == "Точно отменить все 3?"

    qapp.processEvents()
    page._btn_cancel_all.click()
    assert calls == [("cancel", ["o1", "o2", "o3"])]
    assert page._bulk_busy == "cancel" and page._btn_cancel_all.text() == "Отменяю…"
    assert page._btn_hide_all.isEnabled() is False and page._btn_cancel_all.isEnabled() is False
    assert "Отменяю ордера…" in page._orders_summary.text()

    # Busy: повторные клики игнорируются; прогресс контроллера идёт в строку сводки.
    page._btn_hide_all.click()
    page._btn_cancel_all.click()
    assert calls == [("cancel", ["o1", "o2", "o3"])]
    page._on_bulk_progress(1, 3, "o2")
    assert "Отменяю ордера… 2 из 3" in page._orders_summary.text()

    # orders_bulk_done: busy/armed сняты, подписи и доступность кнопок восстановлены.
    ctrl.orders_bulk_done.emit(
        {"action": "cancel_all", "ok": 3, "total": 3, "failed": [], "ok_ids": ["o1", "o2", "o3"]}
    )
    qapp.processEvents()
    assert page._bulk_busy == "" and page._bulk_armed is None
    assert page._btn_cancel_all.text() == "Отменить всё"
    assert page._btn_hide_all.text() == "Скрыть всё"
    assert page._btn_hide_all.isEnabled() is True and page._btn_cancel_all.isEnabled() is True
    assert "Отменяю" not in page._orders_summary.text()

    # «Скрыть всё»: armed → confirm; в контроллер уходят ТОЛЬКО видимые id (o1, o3).
    page._btn_hide_all.click()
    assert page._bulk_armed == "hide" and page._btn_hide_all.text() == "Точно скрыть все 2?"
    assert calls == [("cancel", ["o1", "o2", "o3"])]
    page._btn_hide_all.click()
    assert calls[-1] == ("hide", ["o1", "o3"])
    assert page._bulk_busy == "hide" and page._btn_hide_all.text() == "Скрываю…"
    assert page._btn_hide_all.isEnabled() is False
    assert "Скрываю ордера…" in page._orders_summary.text()
    page._on_bulk_progress(0, 2, "o1")
    assert "Скрываю ордера… 1 из 2" in page._orders_summary.text()
    ctrl.orders_bulk_done.emit(
        {"action": "hide_all", "ok": 2, "total": 2, "failed": [], "ok_ids": ["o1", "o3"]}
    )
    qapp.processEvents()
    assert page._bulk_busy == "" and page._bulk_armed is None
    assert page._btn_hide_all.text() == "Скрыть всё" and page._btn_hide_all.isEnabled() is True

    # Armed сбрасывается по таймеру/вручную, подпись возвращается, контроллер не вызывается.
    page._btn_cancel_all.click()
    assert page._bulk_armed == "cancel" and page._btn_cancel_all.text() == "Точно отменить все 3?"
    page._reset_bulk_arm()
    assert page._bulk_armed is None and page._btn_cancel_all.text() == "Отменить всё"
    assert calls[-1] == ("hide", ["o1", "o3"])

    # Если видимых ордеров не осталось — «Скрыть всё» disabled; «Отменить всё» доступна.
    orders[0]["visible"] = False
    orders[2]["visible"] = False
    page.refresh_account_ui()
    assert page._btn_hide_all.isEnabled() is False
    assert page._btn_cancel_all.isEnabled() is True


def test_market_orders_bulk_fallback_to_single_actions(new_window):
    """0.8.2: без batch-методов UI идёт по одному через market_update_order/market_delete_order."""
    w = new_window
    items = {
        "p1": {"ru_name": "A1", "category": "prime_part"},
        "p2": {"ru_name": "A2", "category": "other"},
    }
    orders = [
        {"id": "o1", "itemId": "p1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True},
        {"id": "o2", "itemId": "p2", "type": "sell", "platinum": 5, "quantity": 1, "visible": False},
    ]
    page = _set_up_market_orders(w, orders, items)
    ctrl = w._controller
    ctrl.market_hide_all_orders = None
    ctrl.market_cancel_all_orders = None
    updates: list[tuple] = []
    deletes: list[str] = []
    ctrl.market_update_order = lambda oid, **kw: updates.append((oid, kw))
    ctrl.market_delete_order = lambda oid: deletes.append(oid)

    # hide: только видимые (o1), по одному; busy не зависает.
    page._btn_hide_all.click()
    assert page._bulk_armed == "hide"
    page._btn_hide_all.click()
    assert updates == [("o1", {"visible": False})]
    assert page._bulk_busy == "" and page._bulk_armed is None
    assert page._btn_hide_all.text() == "Скрыть всё"

    # cancel: все ордера (включая скрытый) — по одному DELETE.
    page._btn_cancel_all.click()
    page._btn_cancel_all.click()
    assert deletes == ["o1", "o2"]
    assert page._bulk_busy == "" and page._btn_cancel_all.text() == "Отменить всё"

    # Нет ни batch-, ни одиночных методов → спокойное сообщение, без падения и зависшего busy.
    ctrl.market_update_order = None
    ctrl.market_delete_order = None
    page._btn_hide_all.click()
    page._btn_hide_all.click()
    assert page._bulk_busy == "" and page._bulk_armed is None
    assert "Массовые действия недоступны" in page._orders_summary.text()


# --------------------------------------------------------------------------- 0.4.4: responsive grid
def test_inventory_large_grid_fits_viewport_after_resize(new_window):
    from PySide6.QtTest import QTest

    w = new_window
    w.resize(1130, 821)
    w.show()
    page = w._inventory_page
    page._all_rows = [
        {"id": f"p{i}", "ru_name": f"Бёрстон Прайм: Приёмник {i}", "count": 1, "ducats": 15}
        for i in range(9)
    ]
    page._rebuild()
    page._size_sel.set_value("large", emit=True)
    QTest.qWait(350)

    def _check():
        vw = page._viewport_width()
        wrap = page._list_layout.itemAt(0).widget()
        grid = wrap.layout()
        right = max(grid.itemAt(i).widget().geometry().right() for i in range(grid.count()))
        assert right <= wrap.width(), "a card sticks out of the grid wrapper"
        assert wrap.width() <= vw + 1, "the grid wrapper is wider than the viewport"
        return vw

    vw = _check()
    assert vw > 500
    assert page._cols == 3  # the 3 columns fit again at 1130 px (sell button moved out of meta)
    assert page._grid_need > 0

    # shrink the window -> fewer columns, still nothing clipped
    w.setMinimumSize(900, 600)  # MainWindow min is 1000x660 — снимаем ограничение на время теста
    w.resize(930, 700)
    QTest.qWait(600)
    vw2 = _check()
    assert vw2 < vw
    assert page._cols < 3

    # and back
    w.resize(1130, 821)
    QTest.qWait(600)
    _check()
    assert page._cols == 3


def test_inventory_reconcile_actions_fit_header_at_1000x660(new_window):
    """0.9.x: LedgerX reconcile actions live in a separate 3+2 area below the header."""
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton

    w = new_window
    w.resize(1000, 660)
    w.show()
    w.show_page("inventory")
    page = w._inventory_page
    reconcile = (
        page._btn_stack_reconcile,
        page._btn_upgrade_reconcile,
        page._btn_equip_reconcile,
        page._btn_profile_reconcile,
        page._btn_foundry_reconcile,
    )
    ghosts = page.findChildren(QPushButton)
    inner_right = page.width() - page.layout().contentsMargins().right()

    def _assert_fit(mode: str) -> None:
        for label in (page._title_label, page._sub_label):
            assert label.width() >= label.sizeHint().width(), (mode, label.text())
        assert page._btn_refresh.isVisible() is True, mode
        assert page._btn_my_orders.isVisible() is True, mode
        for btn in ghosts:
            if btn.objectName() != "ghost" or not btn.isVisible():
                continue
            assert btn.width() >= btn.sizeHint().width(), (mode, btn.text())
            right = btn.mapTo(page, QPoint(btn.width() - 1, 0)).x()
            assert right <= inner_right, (mode, btn.text(), right, inner_right)

    w._controller.set_inventory_mode("ledgerx")
    page.reload()
    QTest.qWait(50)
    _assert_fit("ledgerx")
    assert page._btn_refresh_prices.isHidden() is True
    assert all(btn.isVisible() and btn.isHidden() is False for btn in reconcile)
    assert all(btn.parentWidget() is page._reconcile_actions for btn in reconcile)
    assert page._btn_refresh.parentWidget() is page
    assert page._reconcile_actions.isVisible() is True
    sub_bottom = page._sub_label.mapTo(page, QPoint(0, page._sub_label.height())).y()
    assert min(btn.mapTo(page, QPoint(0, 0)).y() for btn in reconcile) >= sub_bottom
    tabs_ledgerx = next(iter(page._tab_buttons.values())).mapTo(page, QPoint(0, 0)).y()

    w._controller.set_inventory_mode("alecaframe")
    page.reload()
    QTest.qWait(50)
    _assert_fit("alecaframe")
    assert page._btn_refresh_prices.isVisible() is True
    assert all(btn.isHidden() is True and btn.isVisible() is False for btn in reconcile)
    assert page._reconcile_actions.isHidden() is True
    tabs_alecaframe = next(iter(page._tab_buttons.values())).mapTo(page, QPoint(0, 0)).y()
    assert tabs_alecaframe < tabs_ledgerx  # the empty action area reserves no height

    w._controller.set_inventory_mode("ledgerx")
    page.reload()
    QTest.qWait(50)
    _assert_fit("ledgerx")
    assert page._btn_refresh_prices.isHidden() is True
    assert all(btn.isVisible() and btn.isHidden() is False for btn in reconcile)
    assert page._reconcile_actions.isVisible() is True


def test_sell_dialog_refresh_price(new_window):
    from types import SimpleNamespace

    from havvframe.ui.sell_dialog import SellDialog

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    refreshes = []
    ctrl.market_refresh_item_price = lambda item_id: refreshes.append(item_id)
    dlg = SellDialog(ctrl, {"id": "p1", "ru_name": "Бёрстон Прайм: Приёмник", "count": 3}, price=8, parent=w)
    try:
        assert dlg._btn_refresh_price.text() == "Обновить цену"
        dlg._btn_refresh_price.click()
        assert refreshes == ["p1"]
        assert dlg._btn_refresh_price.isEnabled() is False
        assert dlg._btn_refresh_price.text() == "Обновляю…"
        # the controller reports a fresh quote -> the spin box follows it
        dlg._on_price_updated("p1", SimpleNamespace(unit_price=11.0, platinum=11, per_trade=1))
        assert dlg._price_spin.value() == 11
        assert dlg._btn_refresh_price.isEnabled() is True
        assert "наша цена: 11 пл." in dlg._sub_label.text()
        assert dlg._price_note.isHidden() is False and "обновлена" in dlg._price_note.text()
        assert "продажа 11 пл." in dlg._summary.text()
        # same price -> «без изменений»
        dlg._btn_refresh_price.click()
        dlg._on_price_updated("p1", SimpleNamespace(unit_price=11.0, platinum=11, per_trade=1))
        assert "без изменений" in dlg._price_note.text()
        # failure -> a note, the price stays as it was
        dlg._btn_refresh_price.click()
        dlg._on_price_updated(
            "p1", SimpleNamespace(unit_price=None, platinum=None, per_trade=1, error="нет сети")
        )
        assert "Не удалось" in dlg._price_note.text()
        assert dlg._price_spin.value() == 11
        # another item's quote is ignored
        dlg._on_price_updated("other", SimpleNamespace(unit_price=99.0, platinum=99, per_trade=1))
        assert dlg._price_spin.value() == 11
    finally:
        dlg.close()


# --------------------------------------------------------------------------- 0.4.5: component sub-icons
def test_inventory_and_order_icons_prefer_component_sub_icon(new_window):
    from havvframe.ui.item_icons import key_for

    w = new_window
    page = w._inventory_page
    row = {
        "id": "p1",
        "ru_name": "Октавия Прайм: Система (Чертеж)",
        "count": 1,
        "thumb": "items/images/en/thumbs/octavia_prime_systems.4e24ab1ec9ff333596952d391e69b397.128x128.png",
        "sub_icon": "sub_icons/warframe/prime_systems_128x128.png",
    }

    class _Icons:
        def __init__(self):
            self.req = []

        def request(self, path):
            self.req.append(path)
            return None

        def pixmap(self, key):
            return None

    icons = _Icons()
    page._icons = icons
    page._icon_labels = {}
    page._make_icon(row)
    # 0.4.5: «Система» shows the systems sub-icon instead of the Octavia picture
    assert icons.req == ["sub_icons/warframe/prime_systems_128x128.png"]
    assert key_for("sub_icons/warframe/prime_systems_128x128.png") in page._icon_labels

    # a full blueprint uses the generic blueprint sub-icon (not the "?" placeholder thumb)
    icons.req.clear()
    page._icon_labels = {}
    page._make_icon(
        {
            "id": "p2",
            "thumb": "items/images/en/thumbs/sevagoth_prime_blueprint.a81cadf3c1f6e67c92c188534ced77b2.128x128.webp",
            "sub_icon": "sub_icons/blueprint_128x128.png",
        }
    )
    assert icons.req == ["sub_icons/blueprint_128x128.png"]
    # an item without a sub-icon keeps its thumb
    icons.req.clear()
    page._icon_labels = {}
    page._make_icon({"id": "p3", "thumb": "items/images/en/thumbs/x.4e24ab1ec9ff333596952d391e69b397.128x128.png"})
    assert icons.req == ["items/images/en/thumbs/x.4e24ab1ec9ff333596952d391e69b397.128x128.png"]

    # «Мои ордера» rows follow the same rule
    class _Db:
        def query(self, sql, params=()):
            return [
                {
                    "thumb": "items/images/en/thumbs/n.4e24ab1ec9ff333596952d391e69b397.128x128.webp",
                    "sub_icon": "sub_icons/weapon/prime_carapace_128x128.png",
                }
            ]

    w._controller.db = _Db()
    assert w._market_page._item_thumb("p1") == "sub_icons/weapon/prime_carapace_128x128.png"


def test_batch_sell_dialog_refresh_prices(new_window):
    """0.4.8: «Проверить цены» refreshes only the items being sold."""
    from types import SimpleNamespace

    from havvframe.ui.batch_sell_dialog import BatchSellDialog

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.my_sell_orders = lambda: []
    calls = []
    ctrl.market_refresh_prices = lambda ids: calls.append(list(ids))
    items = [
        {"item_id": "p1", "name": "A", "count": 2, "price": 4, "icon": ""},
        {"item_id": "p2", "name": "B", "count": 1, "price": 9, "icon": ""},
    ]
    dlg = BatchSellDialog(ctrl, items, parent=w)
    try:
        assert dlg._btn_refresh.text() == "Проверить цены"
        assert dlg._btn_refresh.isEnabled() is True
        dlg._btn_refresh.click()
        assert calls == [["p1", "p2"]]
        assert dlg._price_busy is True
        assert dlg._btn_refresh.isEnabled() is False
        assert dlg._btn_sell.isEnabled() is False
        dlg._on_price_updated("p1", SimpleNamespace(unit_price=6.0, platinum=6, per_trade=1))
        assert dlg._spins[0][1].value() == 6
        assert "21" in dlg._total.text()  # 6×2 + 9
        dlg._on_price_updated(
            "p2", SimpleNamespace(unit_price=None, platinum=None, per_trade=1, error="нет сети")
        )
        assert dlg._price_busy is False
        assert dlg._btn_refresh.isEnabled() is True
        assert "Проверить цены" in dlg._btn_refresh.text()
        assert dlg._btn_sell.isEnabled() is True
        assert "не удалось" in dlg._status.text() and "1" in dlg._status.text()
        # an unknown item id is ignored
        dlg._on_price_updated("zzz", SimpleNamespace(unit_price=99.0, platinum=99, per_trade=1))
        assert dlg._spins[0][1].value() == 6
    finally:
        dlg.close()


def test_batch_sell_dialog_shows_item_icons(new_window):
    """0.4.8: the dialog shows the picture of every item being sold."""
    from havvframe.ui.batch_sell_dialog import BatchSellDialog
    from havvframe.ui.item_icons import key_for

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.my_sell_orders = lambda: []

    class _Icons:
        def __init__(self):
            self.req = []

        def request(self, path):
            self.req.append(path)
            return None

        def pixmap(self, key):
            return None

    icons = _Icons()
    ctrl.icons = icons
    path = "sub_icons/warframe/prime_helmet_128x128.png"
    dlg = BatchSellDialog(
        ctrl,
        [{"item_id": "p1", "name": "A", "count": 1, "price": 4, "icon": path}],
        parent=w,
    )
    try:
        assert icons.req == [path]
        assert key_for(path) in dlg._icon_labels
    finally:
        dlg.close()


def test_page_subtitles_removed(new_window):
    """0.4.9: no page subtitle under «Инвентарь», «Реликвии» and «Warframe.Market»."""
    from PySide6.QtWidgets import QLabel

    w = new_window
    for page in (w._inventory_page, w._relics_page, w._market_page, w._settings_page):
        assert [lab.text() for lab in page.findChildren(QLabel) if lab.objectName() == "pageSub"] == []
    # …only the About page keeps its one-line description
    assert any(
        lab.objectName() == "pageSub" for lab in w._about_page.findChildren(QLabel)
    )


# --------------------------------------------------------------------------- 0.4.10: relics polish
def test_rarity_glyphs_same_size_and_platinum_marker(qapp):
    """0.4.10/0.4.11: drawn glyphs (same size, bigger), platinum icon only after «≈»."""
    from PySide6.QtWidgets import QLabel

    from havvframe.ui.widgets import PriceBadges, PriceLegend, rarity_glyph_pixmap

    glyphs = [rarity_glyph_pixmap(k, 14) for k in ("gold", "silver", "bronze")]
    for pm in glyphs:
        assert pm is not None and not pm.isNull()
        assert pm.size().width() == 14 and pm.size().height() == 14  # same size for all three

    badges = PriceBadges()
    badges.set_prices({"gold": 10, "silver": 5, "bronze": 2, "avg": 4.2})
    for key in ("gold", "silver", "bronze"):
        b = badges._badges[key]
        assert b._glyph is not None and not b._glyph.pixmap().isNull()
        assert b._glyph.pixmap().size().width() == 14  # 0.4.11: bigger glyph
        assert b._plat is None  # 0.4.11: no platinum icon inside the metal badges
        # 0.4.11: the frame QSS is scoped to #priceBadge — QLabel (a QFrame subclass!)
        # must not inherit the badge border (that outlined the number in 0.4.10)
        style = b.styleSheet()
        assert "QFrame#priceBadge" in style and "QFrame {" not in style
    avg = badges._badges["avg"]
    assert avg._glyph is None and avg._plat is not None and not avg._plat.pixmap().isNull()
    badges.set_prices({"gold": None, "silver": None, "bronze": None, "avg": None})
    assert badges.texts() == {"gold": "—", "silver": "—", "bronze": "—", "avg": "—"}
    assert badges._badges["gold"]._glyph.isHidden() is True  # empty badge: only the dash

    legend = PriceLegend()
    texts = [lab.text() for lab in legend.findChildren(QLabel)]
    assert "золото" in texts and "серебро" in texts and "бронза" in texts
    assert "≈ среднее" in texts
    icons = [lab for lab in legend.findChildren(QLabel) if not lab.pixmap().isNull()]
    assert len(icons) == 4  # 3 rarity glyphs + one platinum icon (after «≈ среднее»)
    # the platinum icon is the last thing in the legend (after «≈ среднее»)
    assert icons[-1] is legend.findChildren(QLabel)[-1]


def test_relic_icons_reflect_actual_tier(new_window):
    """0.4.10: a relic's icon shows its real refinement (not always the Radiant picture)."""
    import pathlib as _pathlib

    w = new_window
    page = w._relics_page

    def norm(p):
        return str(p).replace("\\", "/")

    # mostly Intact owned → Intact art
    r = {"era": "Meso", "tiers": {"Intact": 15, "Radiant": 4}}
    assert page._relic_tier(r) == "Intact"
    p = page._relic_icon_file(r)
    assert norm(p).endswith("ui/relics/RelicMesoD.png") and _pathlib.Path(p).is_file()
    # only Radiant owned → Radiant art
    r2 = {"era": "Requiem", "tiers": {"Radiant": 2}}
    assert page._relic_tier(r2) == "Radiant"
    assert norm(page._relic_icon_file(r2)).endswith("ui/relics/RelicImmortalC.png")
    # not owned → the base/intact look
    r3 = {"era": "Neo", "tiers": {}}
    assert page._relic_icon_file(r3).replace("\\", "/").endswith("ui/relics/RelicNeoD.png")
    # Vanguard relics use the Axi art (as in WFCD), unknown era → no bundled art
    assert norm(page._relic_icon_file({"era": "Vanguard", "tiers": {}})).endswith("ui/relics/RelicAxiD.png")
    assert page._relic_icon_file({"era": "???", "tiers": {}}) == ""
    # the widget shows the bundled tier art (WFM cache is not involved)
    page._icons = None
    icon = page._make_icon(r)
    assert not icon.pixmap().isNull()
    # tooltip lists the owned tiers
    tip = page._tooltip({"tiers": {"Intact": 15, "Radiant": 4}, "rewards": []})
    assert "Твои:" in tip and "Intact ×15" in tip and "Radiant ×4" in tip


def test_relics_view_selector_is_right_aligned(new_window):
    """0.4.10: «Вид:» sits at the right edge of the sort row, like on the inventory page."""
    w = new_window
    page = w._relics_page
    root = page.layout()
    sort_row = None
    for i in range(root.count()):
        it = root.itemAt(i)
        if it is not None and it.layout() is not None and it.layout().indexOf(page._size_sel) >= 0:
            sort_row = it.layout()
            break
    assert sort_row is not None
    idx = sort_row.indexOf(page._size_sel)
    assert idx >= 2
    assert sort_row.itemAt(idx - 1).widget() is not None  # caption «Вид:»
    assert sort_row.itemAt(idx - 2).spacerItem() is not None  # stretch → pushed to the right


# --------------------------------------------------------------------------- 0.5.0: normal settings
def test_settings_tabs_and_quick_toggles(new_window):
    w = new_window
    page = w._settings_page
    ctrl = w._controller
    assert [b.text() for b in page._tab_buttons.values()] == [
        "Основные", "Оверлей", "Оповещения", "Инвентарь и учёт", "Система"
    ]
    assert set(page._tab_buttons) == {"main", "overlay", "notify", "ledger", "system"}
    assert page._tab == "main" and page._panels["main"].isHidden() is False
    assert page._panels["overlay"].isHidden() is True
    page.set_tab("overlay")
    assert page._panels["overlay"].isHidden() is False and page._panels["main"].isHidden() is True
    page.set_tab("main")

    # «Основные» mirrors the source checkboxes (two-way, without signal loops)
    page._quick_overlay_cb.setChecked(False)
    assert ("set_overlay_enabled", False) in ctrl.calls
    assert page._overlay_cb.isChecked() is False
    page._quick_notif_cb.setChecked(False)
    assert ("set_notifications_enabled", False) in ctrl.calls
    assert page._notif_cb.isChecked() is False
    page._quick_crossplay_cb.setChecked(True)
    assert ("set_crossplay", True) in ctrl.calls and page._crossplay_cb.isChecked() is True
    page._quick_overlay_cb.setChecked(True)
    assert ("set_overlay_enabled", True) in ctrl.calls and page._overlay_cb.isChecked() is True
    # …and the other way round: the source checkbox updates the mirror
    page.set_tab("overlay")
    page._overlay_cb.setChecked(False)
    assert page._quick_overlay_cb.isChecked() is False


def test_settings_tabs_stay_fixed_and_body_scroll_resets(new_window, qapp):
    """0.8.2: шапка/табы/футер вне скролла; скроллится только тело; set_tab сбрасывает скролл в 0."""
    w = new_window
    w.resize(1000, 660)
    w.show()
    w.show_page("settings")
    qapp.processEvents()
    page = w._settings_page
    page.set_tab("ledger")
    qapp.processEvents()

    bar = page._body_scroll.verticalScrollBar()
    assert bar.maximum() > 0  # высокая вкладка «Инвентарь и учёт» действительно скроллится
    bar.setValue(bar.maximum())
    qapp.processEvents()
    assert bar.value() > 0

    # Табы — фиксированная рамка страницы: не внутри скролла, видимы и не сжаты (fixed 35 px).
    for key, btn in page._tab_buttons.items():
        assert btn.isVisible() is True, key
        assert btn.height() >= 30, (key, btn.height())
        assert page._body_scroll.isAncestorOf(btn) is False, key
    assert page._body_scroll.isAncestorOf(page._panels["ledger"]) is True
    assert page._version_label.isVisible() is True
    assert page._body_scroll.isAncestorOf(page._version_label) is False

    # Переключение вкладки открывает её с начала — чужой scroll-offset не наследуется.
    page.set_tab("system")
    qapp.processEvents()
    assert bar.value() == 0
    assert page._panels["system"].isVisible() is True
    for key, btn in page._tab_buttons.items():
        assert btn.isVisible() is True and btn.height() >= 30, key


def test_settings_autostart_and_notifications_gating(new_window):
    w = new_window
    page = w._settings_page
    ctrl = w._controller
    assert page._autostart_cb.isChecked() is False
    page._autostart_cb.setChecked(True)
    assert ("set_autostart", True) in ctrl.calls
    assert page._autostart_cb.isChecked() is True
    page._autostart_cb.setChecked(False)
    assert ("set_autostart", False) in ctrl.calls

    # notifications off → informational notices are hidden, errors are always shown
    ctrl.set_notifications_enabled(False)
    w._notice_label.setText("")
    w._on_notice("Инвентарь обновлён")
    assert w._notice_label.text() == ""
    w._on_error("Ошибка!")
    assert "Ошибка!" in w._notice_label.text()
    ctrl.set_notifications_enabled(True)
    w._on_notice("Инвентарь обновлён")
    assert "Инвентарь обновлён" in w._notice_label.text()


def test_settings_tesseract_block_states(new_window):
    w = new_window
    page = w._settings_page
    ctrl = w._controller
    page.set_tab("system")

    # Windows OCR missing + Tesseract missing → red warning, «Скачать» is offered
    ctrl.tesseract_state = {"installed": False, "enabled": True, "size_mb": 0.0, "windows_ocr": False}
    page.refresh_system_status()
    assert "НЕ УСТАНОВЛЕН" in page._winocr_label.text()
    assert "не установлен" in page._tess_label.text()
    assert page._ocr_warn.isHidden() is False
    assert "Windows OCR" in page._ocr_warn.text()
    assert page._btn_tess_download.isHidden() is False and page._btn_tess_remove.isHidden() is True
    assert page._tess_cb.isEnabled() is False

    # installed → remove button, toggle enabled; no warning while it is ON
    ctrl.tesseract_state = {"installed": True, "enabled": True, "size_mb": 120.0, "windows_ocr": False}
    page.refresh_system_status()
    assert page._btn_tess_remove.isHidden() is False and page._btn_tess_download.isHidden() is True
    assert page._ocr_warn.isHidden() is True
    assert page._tess_cb.isEnabled() is True and page._tess_cb.isChecked() is True
    page._tess_cb.setChecked(False)
    assert ("set_tesseract_enabled", False) in ctrl.calls
    assert page._ocr_warn.isHidden() is False  # Windows OCR absent + Tesseract OFF → warning

    # Windows OCR present → no warning even without Tesseract
    ctrl.tesseract_state = {"installed": False, "enabled": True, "size_mb": 0.0, "windows_ocr": True}
    page.refresh_system_status()
    assert page._ocr_warn.isHidden() is True
    assert page._winocr_label.text().startswith("Windows OCR (ru-RU): установлен")

    # remove: two clicks (the first only arms the confirmation)
    ctrl.tesseract_state = {"installed": True, "enabled": True, "size_mb": 120.0, "windows_ocr": False}
    page.refresh_system_status()
    page._btn_tess_remove.click()
    assert ("remove_tesseract",) not in ctrl.calls
    assert "Точно удалить" in page._btn_tess_remove.text()
    page._btn_tess_remove.click()
    assert ("remove_tesseract",) in ctrl.calls
    assert page._btn_tess_download.isHidden() is False  # now offered to download back

    # download: button calls the controller, tesseract_done → state refreshed
    page._btn_tess_download.click()
    assert ("download_tesseract",) in ctrl.calls
    assert page._tess_downloading is False
    assert page._btn_tess_remove.isHidden() is False

    # 0.8.0 r2 (B4): в «Системе» — статичная честная строка, без кнопки/«Проверяю…»
    assert not hasattr(page, "_btn_updates")
    text = page._updates_label.text()
    assert "Установлена версия" in text and __version__ in text
    assert "Обновления ставятся вручную" in text
    assert "Проверяю" not in text and "появится позже" not in text


# --------------------------------------------------------------------------- 0.6.0: LedgerX core
def test_settings_ledger_tab_and_switch(new_window):
    from PySide6.QtWidgets import QLabel

    w = new_window
    page = w._settings_page
    ctrl = w._controller
    assert page._tab_buttons["ledger"].text() == "Инвентарь и учёт"
    page.set_tab("ledger")
    assert page._panels["ledger"].isHidden() is False
    assert page._inv_mode_box.count() == 2
    assert page._inv_mode_box.itemData(0) == "alecaframe"
    assert page._inv_mode_box.itemData(1) == "ledgerx"
    assert page._inv_mode_box.currentData() == "alecaframe"
    # switch to LedgerX
    page._inv_mode_box.setCurrentIndex(page._inv_mode_box.findData("ledgerx"))
    assert ("set_inventory_mode", "ledgerx") in ctrl.calls
    assert ctrl.config.inventory_mode == "ledgerx"
    # switch back
    page._inv_mode_box.setCurrentIndex(page._inv_mode_box.findData("alecaframe"))
    assert ("set_inventory_mode", "alecaframe") in ctrl.calls
    # background collection toggle
    page._ledger_cb.setChecked(False)
    assert ("set_ledger_enabled", False) in ctrl.calls
    page._ledger_cb.setChecked(True)
    assert ("set_ledger_enabled", True) in ctrl.calls
    # description mentions why it exists
    texts = " ".join(lab.text() for lab in page._panels["ledger"].findChildren(QLabel))
    assert "LedgerX" in texts and "AlecaFrame" in texts
    assert "сломается" in texts or "не отвечает" in texts


def test_settings_ledger_status_labels(new_window):
    w = new_window
    page = w._settings_page
    ctrl = w._controller
    page.set_tab("ledger")
    # stale AlecaFrame + ledger with data → red status + ledger line + journal
    ctrl.inventory_health_override = {
        "alecaframe": {"state": "stale", "message": "данные AlecaFrame старше 12 дн.",
                       "age_s": 12 * 86400, "exists": True},
        "ledger": {"items": 1042, "events": 3, "last_snapshot_ts": 1_700_000_000,
                   "last_event_ts": 1_700_000_100, "has_state": True},
        "fallback": True,
    }
    ctrl.ledger_state = {
        "items": 1042, "events": 3,
        "recent": [{"ts": 1_700_000_100, "delta": 1, "ref": "/Lotus/Types/Recipe/Foo",
                    "reason": "reward"}],
    }
    page._refresh_ledger_status()
    assert "не отвечает" in page._aleca_status_label.text()
    assert "1042" in page._ledger_status_label.text()
    journal = page._ledger_events_label.text()
    assert "награда релика" in journal
    # B1: сырой id не печатается в таблице — вместо него «Неизвестный предмет»,
    # а внутренний код остаётся в tooltip строки журнала.
    assert "Неизвестный предмет" in journal and "Recipe/Foo" not in journal
    assert "/Lotus/Types/Recipe/Foo" in page._ledger_events_label.toolTip()
    # missing AlecaFrame
    ctrl.inventory_health_override = {
        "alecaframe": {"state": "missing", "message": "файл AlecaFrame не найден",
                       "age_s": None, "exists": False},
        "fallback": False,
    }
    page._refresh_ledger_status()
    assert "не найдена" in page._aleca_status_label.text()
    # ok state
    ctrl.inventory_health_override = None
    page._refresh_ledger_status()
    assert page._aleca_status_label.text().startswith("AlecaFrame: свежая")


def test_ledger_journal_resolves_item_names(new_window):
    """0.8.0 r2 (B1): журнал показывает русские имена, сырой game ref — только в tooltip."""
    w = new_window
    page = w._settings_page
    ctrl = w._controller
    page.set_tab("ledger")
    raw_known = "/Lotus/Types/Items/MiscItems/Kuva"
    raw_unknown = "/Lotus/Types/Items/MiscItems/T1VoidProjectionSomething"
    ctrl.ledger_state = {
        "items": 2,
        "events": 2,
        "recent": [
            {"ts": 1_700_000_100, "delta": 1, "ref": raw_known, "reason": "reward"},
            {"ts": 1_700_000_000, "delta": -2, "ref": raw_unknown, "reason": "craft"},
        ],
    }

    class _Catalog:
        def find_item_by_game_ref(self, ref):
            return {"ru_name": "Кува"} if ref == raw_known else None

        def relic_by_uid(self, ref):
            return None

        def item_for_product(self, ref):
            return None

    ctrl.catalog = _Catalog()
    page._refresh_ledger_status()
    journal = page._ledger_events_label.text()
    assert "Кува" in journal  # каталог резолвит ref в русское имя
    assert "Неизвестный предмет" in journal  # неизвестный ref — без сырого id
    assert "T1VoidProjection" not in journal
    assert "/Lotus/" not in journal
    assert "награда релика" in journal and "крафт" in journal
    tip = page._ledger_events_label.toolTip()
    assert raw_known in tip and raw_unknown in tip  # коды доступны для сверки в tooltip


def test_ledger_journal_fallback_names_for_resources_and_refs(new_window):
    """0.8.2 r4 (B1): вне каталога — словарь ресурсов/humanize basename; нечитаемые коды → «Неизвестный предмет»."""
    from havvframe.ui.pages_misc import _humanize_game_ref

    w = new_window
    page = w._settings_page
    ctrl = w._controller
    page.set_tab("ledger")
    ctrl.catalog = None  # всё разрешается только fallback'ом

    fallback = {
        "/Lotus/Types/Items/MiscItems/OrokinCatalyst": "Катализатор Орокин",
        "/Lotus/Types/Items/MiscItems/WeaponPrimaryArcaneUnlocker": (
            "Разблокировщик арканов (основное оружие)"
        ),
        "/Lotus/Types/Items/MiscItems/CodaWeaponBucks": "Жетоны Coda",
        "/Lotus/Weapons/Tenno/Melee/CodaPathocyst/CodaPathocyst": "Coda Pathocyst",
        "/Lotus/Weapons/Tenno/Shotgun/1999InfShotgun/1999InfShotgunWeapon": "1999 Inf Shotgun",
        "/Lotus/Types/StoreItems/AvatarImages/AvatarImageConqueraGlyphVI": "Аватар: Conquera VI",
        "/Lotus/Interface/Graphics/CustomUI/Backgrounds/ConqueraBackground": "Фон: Conquera",
        "/Lotus/Types/StoreItems/Titles/TitleVorunaPrime": "Титул: Voruna Prime",
    }
    for ref, expected in fallback.items():
        assert _humanize_game_ref(ref) == expected, ref
        assert page._resolve_item_name(ref) == (expected, False), ref

    unreadable = [
        "/Lotus/Types/Items/MiscItems/T1VoidProjectionSomething",
        "/Lotus/Types/Recipe/Foo",
        "/Lotus/Types/Items/MiscItems/ZXQ_000",
    ]
    for ref in unreadable:
        assert _humanize_game_ref(ref) == "", ref
        assert page._resolve_item_name(ref) == ("Неизвестный предмет", False), ref

    # Журнал: fallback-имена печатаются, сырые id — только в tooltip.
    ctrl.ledger_state = {
        "items": 4,
        "events": 4,
        "recent": [
            {"ts": 1_700_000_300, "delta": 1,
             "ref": "/Lotus/Types/Items/MiscItems/OrokinCatalyst", "reason": "reward"},
            {"ts": 1_700_000_200, "delta": -1,
             "ref": "/Lotus/Weapons/Tenno/Melee/CodaPathocyst/CodaPathocyst", "reason": "craft"},
            {"ts": 1_700_000_100, "delta": 1,
             "ref": "/Lotus/Types/StoreItems/AvatarImages/AvatarImageConqueraGlyphVI",
             "reason": "reward"},
            {"ts": 1_700_000_000, "delta": -1,
             "ref": "/Lotus/Types/Items/MiscItems/ZXQ_000", "reason": "craft"},
        ],
    }
    page._refresh_ledger_status()
    journal = page._ledger_events_label.text()
    assert "Катализатор Орокин" in journal
    assert "Coda Pathocyst" in journal
    assert "Аватар: Conquera VI" in journal
    assert "Неизвестный предмет" in journal
    assert "ZXQ_000" not in journal and "OrokinCatalyst" not in journal
    tip = page._ledger_events_label.toolTip()
    assert "/Lotus/Types/Items/MiscItems/OrokinCatalyst" in tip
    assert "/Lotus/Types/Items/MiscItems/ZXQ_000" in tip


def test_settings_reconcile_fallback_names(new_window):
    """0.8.2 r4: «РАСХОЖДЕНИЯ» используют тот же fallback-резолвер (словарь/humanize), raw — в tooltip."""
    from PySide6.QtWidgets import QLabel

    w = new_window
    page = w._settings_page
    ctrl = w._controller
    page.set_tab("ledger")
    ctrl.catalog = None
    refs = [
        (1, "/Lotus/Types/Items/MiscItems/ArgonCrystal"),
        (2, "/Lotus/Types/Items/MiscItems/Forma"),
        (3, "/Lotus/Types/Items/MiscItems/CoHResourceCommonItem"),
        (4, "/Lotus/Types/Items/MiscItems/ZXQ_000"),
    ]
    ctrl.reconcile_items = [
        {"id": i, "ts": 1_700_000_000 + i, "delta": -1,
         "name": ref.rsplit("/", 1)[-1], "ref": ref, "reason": "snapshot"}
        for i, ref in refs
    ]
    page._reconcile_sig = None
    page._refresh_reconcile()

    rows = [page._reconcile_box.itemAt(i).widget() for i in range(page._reconcile_box.count())]
    labels = [" ".join(lab.text() for lab in row.findChildren(QLabel)) for row in rows]
    assert any("Аргон" in s for s in labels)
    assert any("Форма" in s for s in labels)
    assert any("CoH Resource Common Item" in s for s in labels)
    assert any("Неизвестный предмет" in s for s in labels)
    assert all("ArgonCrystal" not in s and "ZXQ_000" not in s for s in labels)
    tips = [row.toolTip() for row in rows]
    assert any("ArgonCrystal" in t for t in tips)
    assert any("ZXQ_000" in t for t in tips)


def test_aleca_dead_banner_offers_ledgerx(new_window):
    w = new_window
    ctrl = w._controller
    ctrl.inventory_health_override = {
        "alecaframe": {"state": "stale", "message": "данные AlecaFrame старше 12 дн.",
                       "age_s": 12 * 86400, "exists": True},
        "ledger": {"items": 42, "events": 2, "last_snapshot_ts": 1, "last_event_ts": 2,
                   "has_state": True},
        "fallback": True,
    }
    w._refresh_status()
    assert w._aleca_banner.isHidden() is False
    txt = w._aleca_banner_label.text()
    # 0.8.0 r2: человеческая формулировка, «1 913» с разрядной группировкой и падежом.
    assert txt == (
        "AlecaFrame не отвечает (данные AlecaFrame старше 12 дн.). "
        "Встроенный учёт (LedgerX) знает 42 предмета — перейти на него?"
    )
    ctrl.inventory_health_override["ledger"]["items"] = 1913
    w._refresh_status()
    assert w._aleca_banner_label.text() == (
        "AlecaFrame не отвечает (данные AlecaFrame старше 12 дн.). "
        "Встроенный учёт (LedgerX) знает 1 913 предметов — перейти на него?"
    )
    # «Позже» hides it for this session
    w._btn_aleca_banner_later.click()
    assert w._aleca_banner.isHidden() is True
    # a fresh window: «Перейти на LedgerX» switches the source
    w._aleca_banner_dismissed = False
    w._refresh_status()
    assert w._aleca_banner.isHidden() is False
    w._btn_aleca_banner_switch.click()
    assert ("set_inventory_mode", "ledgerx") in ctrl.calls
    assert ctrl.config.inventory_mode == "ledgerx"
    assert w._aleca_banner.isHidden() is True
    # no banner when everything is fine
    ctrl.inventory_health_override = None
    w._aleca_banner_dismissed = False
    w._refresh_status()
    assert w._aleca_banner.isHidden() is True


def test_settings_reconcile_and_manual_edit(new_window):
    """0.7.0: «Сверка» — список расхождений с кнопкой «Применить»; ручная правка количества."""
    from PySide6.QtWidgets import QLabel, QPushButton

    w = new_window
    page = w._settings_page
    ctrl = w._controller
    page.set_tab("ledger")
    ctrl.reconcile_items = [
        {"id": 7, "ts": 1_700_000_000, "delta": -3, "name": "Meso Y2", "ref": "/x", "reason": "snapshot"},
        {"id": 8, "ts": 1_700_000_100, "delta": 2, "name": "Gyre Prime Система", "ref": "/y", "reason": "snapshot"},
    ]
    page._reconcile_sig = None
    page._refresh_reconcile()
    assert page._reconcile_title.text() == "РАСХОЖДЕНИЯ (2)"
    row = page._reconcile_box.itemAt(0).widget()
    assert "−3" in [lab.text() for lab in row.findChildren(QLabel)][0]
    btn = [b for b in row.findChildren(QPushButton) if b.text() == "Применить"][0]
    btn.click()
    assert ("resolve_reconcile", 7, "craft") in ctrl.calls
    assert page._reconcile_title.text() == "РАСХОЖДЕНИЯ (1)"
    # empty state
    ctrl.reconcile_items = []
    page._reconcile_sig = None
    page._refresh_reconcile()
    assert page._reconcile_title.text() == "РАСХОЖДЕНИЯ"
    assert "расхождений нет" in page._reconcile_box.itemAt(0).widget().text()

    # manual edit: search -> pick -> set qty
    ctrl.ledger_search_results = [{"ref": "/Lotus/Types/Items/MiscItems/Kuva", "name": "Кува", "qty": 66}]
    page._manual_search.setText("кува")
    assert page._manual_results.count() == 1
    assert page._manual_qty.value() == 66
    page._manual_qty.setValue(10)
    page._btn_manual_apply.click()
    assert ("manual_set_qty", "/Lotus/Types/Items/MiscItems/Kuva", 10) in ctrl.calls
    assert page._manual_search.text() == ""


# --------------------------------------------------------------------------- 0.6.6: «Отчётность»
def test_report_page_platinum_metrics(new_window):
    w = new_window
    ctrl = w._controller
    ctrl.platinum_report_data = {
        "ts": 1_700_000_000,
        "today": {"earned": 14, "spent": 0, "net": 14, "count": 1,
                  "categories": {"prime_junk": 14}, "top": []},
        "week": {"earned": 84, "spent": 0, "net": 84, "count": 3,
                 "categories": {"prime_junk": 14, "trade": 70}, "top": [], "elapsed_days": 1},
        "month": {"earned": 120, "spent": 20, "net": 100, "count": 5,
                  "categories": {"prime_junk": 40, "trade": 80}, "elapsed_days": 21,
                  "top": [{"name": "Джайра Прайм: Система (Чертеж)", "total": 60, "qty": 4, "count": 3}]},
        "all_time": {"earned": 200, "spent": 20, "net": 180, "count": 8, "categories": {}, "top": []},
        "series": [{"day": "20.12", "ts": 0, "earned": 0, "spent": 0},
                   {"day": "21.12", "ts": 0, "earned": 14, "spent": 0}],
        "recent": [{"ts": 1_700_000_000, "delta": 14, "category": "prime_junk",
                    "item": "Джайра Прайм: Система (Чертеж)", "qty": 2, "unit_price": 7, "note": ""}],
        "has_data": True,
    }
    w.show_page("report")
    page = w._report_page
    assert w._current == "report"
    assert w._nav_buttons["report"].text() == "Платина"
    assert w._stack.currentWidget() is page
    assert page._period_cards["today"][0].text().startswith("+14 ")
    assert page._period_cards["week"][0].text().startswith("+84 ")
    assert page._period_cards["month"][0].text().startswith("+120 ")
    assert "<img" in page._period_cards["today"][0].text()  # 0.6.9: значок платины, не «пл.»
    assert "Потрачено: 20" in page._period_cards["month"][1].text()
    assert "прайм-хлам 40" in page._period_cards["month"][2].text()
    # 0.6.10: среднее — за прошедшие дни (week elapsed 1 → 84,0; month 21 → 5,7), не за 7/30
    # 0.8.0 r2: десятичные через запятую (русская локаль).
    assert "в среднем 84,0" in page._period_cards["week"][2].text()
    assert "в среднем 5,7" in page._period_cards["month"][2].text()
    assert len(page._chart._series) == 2  # 0.7.0: график вместо строк-полосок
    # 0.8.0 r2: 14-дневный график из тонких рисок — данные дня и заработок доходят до виджета.
    assert [s["day"] for s in page._chart._series] == ["20.12", "21.12"]
    assert page._chart._series[-1]["earned"] == 14
    assert "Джайра" in page._top_label.text() and "60" in page._top_label.text()
    assert "×2" in page._recent_label.text() and "+14" in page._recent_label.text()

    # пустое состояние
    ctrl.platinum_report_data = None
    page.refresh()
    assert page._period_cards["today"][0].text().startswith("0 ")
    assert "<img" in page._period_cards["today"][0].text()
    assert "пока" in page._top_label.text() and "пока" in page._recent_label.text()
    assert page._chart._series == []  # пустой график → «пока нет продаж»
    # кнопка «Обновить» не падает
    page._btn_refresh.click()


def test_report_goals_and_manual_ops(new_window):
    """0.6.7: цели с прогрессом + ручная операция «− Расход» на странице «Отчётность»."""
    from PySide6.QtWidgets import QProgressBar

    w = new_window
    ctrl = w._controller
    ctrl.platinum_report_data = {
        "ts": 1_700_000_000,
        "today": {"earned": 14, "spent": 0, "net": 14, "count": 1, "income_count": 1,
                  "categories": {"prime_junk": 14}, "top": [],
                  "balance_start": 400, "balance_end": 486, "balance_delta": 86, "unexplained": 62},
        "week": {"earned": 84, "spent": 0, "net": 84, "count": 3, "income_count": 3,
                 "categories": {"prime_junk": 14, "trade": 70}, "top": [],
                 "balance_start": 400, "balance_end": 486, "balance_delta": 86, "unexplained": 2},
        "month": {"earned": 120, "spent": 20, "net": 100, "count": 5, "income_count": 4,
                  "categories": {"prime_junk": 40, "trade": 80}, "top": [],
                  "balance_start": 400, "balance_end": 486, "balance_delta": 86, "unexplained": -14},
        "all_time": {"earned": 200, "spent": 20, "net": 180, "count": 8, "categories": {}, "top": [],
                     "balance_start": 400, "balance_end": 486, "balance_delta": 86,
                     "unexplained": 62, "balance_partial": False, "balance_from_ts": 1_700_000_000,
                     "balance_earned": 65, "balance_spent": 0},
        "series": [{"day": "21.12", "ts": 0, "earned": 14, "spent": 0}],
        "recent": [{"ts": 1_700_000_000, "delta": 14, "category": "prime_junk",
                    "item": "X", "qty": 2, "unit_price": 7, "note": ""}],
        "has_data": True, "balance_now": 486,
        "stats": {"avg_check_month": 30.0,
                  "best_sale": {"delta": 80, "item": "Джайра Прайм: Система", "ts": 1},
                  "best_day": {"day": "21.12", "earned": 65},
                  "streak": 3, "best_streak": 5},
    }
    ctrl.config.platinum_goal_day = 10
    ctrl.config.platinum_goal_week = 100
    ctrl.config.platinum_goal_month = 0
    w.show_page("report")
    page = w._report_page
    assert "486" in page._balance_now_label.text()
    # 0.8.0 r2: «не учтено» пишется раздельно.
    assert "400" in page._balance_label.text() and "не учтено" in page._balance_label.text()
    assert page._goal_spins["day"].value() == 10
    assert page._goal_progs["day"].value() == 10  # earned 14 ≥ goal 10 → прогресс полон
    assert "выполнено" in page._goal_txts["day"].text()
    assert page._goal_spins["month"].value() == 0 and "не задана" in page._goal_txts["month"].text()
    assert isinstance(page._goal_progs["week"], QProgressBar)
    assert "Средний чек" in page._records_label.text() and "Серия: 3" in page._records_label.text()
    assert "Лучший день: 21.12" in page._records_label.text()
    # меняем цель → controller.set_platinum_goals
    ctrl.calls.clear()
    page._goal_spins["week"].setValue(150)
    assert ("set_platinum_goals", None, 150, None) in ctrl.calls
    # ручная операция: 0.7.0 — в диалоге «＋ Добавить операцию» (− Расход 25 пл. «Слоты»)
    manual: list[tuple] = []
    ctrl.add_manual_plat = lambda *a, **kw: manual.append(a) or True
    page._btn_add_op.click()
    dlg = page._manual_dialog
    assert dlg is not None
    dlg._kind.setCurrentIndex(0)
    dlg._amount.setValue(25)
    dlg._cat.setCurrentIndex(0)
    dlg._item.setText("Слоты")
    assert dlg._amount.suffix() == ""  # без «пл.» — значок рядом
    dlg._btn_ok.click()
    assert manual and manual[0] == (-25, "purchase", "Слоты", "")


def test_report_shows_inventory_reconcile_card(new_window):
    """0.8.0 r2: «Не сходится с инвентарём» — карточка по unresolved из ledger_status."""
    w = new_window
    ctrl = w._controller
    ctrl.ledger_state = {"unresolved": 2}
    w.show_page("report")
    page = w._report_page
    assert page._reconcile_card.isHidden() is False
    assert page._reconcile_card.property("tone") == "warning"
    txt = page._reconcile_text.text()
    assert "Не сходится с инвентарём: 2 позиции." in txt
    assert "крафт, продажа или трейд" in txt

    # одно расхождение → единственное число; ноль → карточка скрыта
    ctrl.ledger_state = {"unresolved": 1}
    page.refresh()
    assert page._reconcile_card.isHidden() is False
    assert "Не сходится с инвентарём: 1 позиция." in page._reconcile_text.text()
    ctrl.ledger_state = {"unresolved": 0}
    page.refresh()
    assert page._reconcile_card.isHidden() is True


# --------------------------------------------------------------------------- 0.6.8: без «квадратиков» у spinbox
def test_spinbox_step_buttons_hidden_in_all_stylesheets(qapp):
    """0.6.8: up/down-кнопки QSpinBox скрыты во всех стилях (тема, админка, диалоги)."""
    from havvframe.ui import admin_window, dialogs
    from havvframe.ui.theme import QSS

    for sheet in (QSS, admin_window._STYLE, dialogs._DIALOG_STYLE):
        assert "QSpinBox::up-button" in sheet and "QSpinBox::down-button" in sheet
        assert "QSpinBox::up-arrow" in sheet and "QSpinBox::down-arrow" in sheet
        assert "width: 0px" in sheet


def test_report_platinum_icon_instead_of_pl_text(new_window):
    """0.6.9: во всей «Отчётности» вместо «пл.» — значок платины (rich-text <img>)."""
    w = new_window
    ctrl = w._controller
    ctrl.platinum_report_data = {
        "ts": 1_700_000_000,
        "today": {"earned": 14, "spent": 2, "net": 12, "count": 2, "income_count": 1,
                  "expense_count": 1, "categories": {"prime_junk": 14},
                  "expense_categories": {"purchase": 2},
                  "top": [], "balance_start": 400, "balance_end": 486,
                  "balance_delta": 86, "unexplained": 72, "balance_partial": False},
        "week": {"earned": 84, "spent": 2, "net": 82, "count": 4, "income_count": 3,
                 "expense_count": 1, "categories": {"prime_junk": 14, "trade": 70},
                 "expense_categories": {"purchase": 2}, "top": [],
                 "balance_start": 400, "balance_end": 486, "balance_delta": 86,
                 "unexplained": 4, "balance_partial": False},
        "month": {"earned": 120, "spent": 20, "net": 100, "count": 5, "income_count": 4,
                  "expense_count": 1, "categories": {"prime_junk": 40, "trade": 80},
                  "expense_categories": {"purchase": 20},
                  "top": [{"name": "Джайра Прайм: Система (Чертеж)", "total": 60, "qty": 4, "count": 3}],
                  "balance_start": 400, "balance_end": 486, "balance_delta": 86,
                  "unexplained": -14, "balance_partial": False},
        "all_time": {"earned": 200, "spent": 20, "net": 180, "count": 8, "categories": {}, "top": []},
        "series": [{"day": "21.12", "ts": 0, "earned": 14, "spent": 0}],
        "recent": [{"ts": 1_700_000_000, "delta": 14, "category": "prime_junk",
                    "item": "Джайра Прайм: Система", "qty": 2, "unit_price": 7, "note": ""}],
        "has_data": True, "balance_now": 486,
        "stats": {"avg_check_month": 30.0,
                  "best_sale": {"delta": 80, "item": "Джайра Прайм: Система", "ts": 1},
                  "best_day": {"day": "21.12", "earned": 65},
                  "streak": 3, "best_streak": 5},
    }
    ctrl.config.platinum_goal_day = 10
    w.show_page("report")
    page = w._report_page
    texts = [
        page._period_cards["today"][0].text(),
        page._period_cards["today"][1].text(),
        page._period_cards["week"][2].text(),
        page._period_cards["month"][2].text(),
        page._balance_now_label.text(),
        page._records_label.text(),
        page._top_label.text(),
        page._recent_label.text(),
        page._goal_txts["day"].text(),
    ]
    for s in texts:
        assert "<img" in s, s
        assert "пл." not in s, s
    assert "пл." not in page._balance_label.text()
    assert "<img" in page._balance_now_label.text()
    assert page._chart._series  # 0.7.0: график рисует значения сам (без QLabel-«пл.»)
    # у спинбоксов суффикса «пл.» нет — значок отдельным QLabel рядом
    assert page._goal_spins["day"].suffix() == ""
    page._btn_add_op.click()
    assert page._manual_dialog is not None and page._manual_dialog._amount.suffix() == ""
    page._manual_dialog.close()
    # пустые состояния не содержат «пл.»
    ctrl.platinum_report_data = None
    page.refresh()
    assert "пл." not in page._period_cards["today"][0].text()
    assert "пл." not in page._records_label.text()


# --------------------------------------------------------------------------- 0.7.0: приветствие / быстрый старт
def test_welcome_dialog_steps(new_window, qapp):
    """0.8.1: WelcomeDialog — frameless, три шага; шаги не закрывают окно, «НАЧАТЬ»/Esc закрывают."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLabel, QPushButton

    from havvframe.ui.welcome_dialog import WelcomeDialog

    w = new_window
    ctrl = w._controller
    dlg = WelcomeDialog(ctrl, window=w)
    accepted: list[int] = []
    dlg.accepted.connect(lambda: accepted.append(1))
    try:
        # 0.8.1: frameless-окно, «Демо HUD» из приветствия убран (остался в Настройках → Система).
        assert bool(dlg.windowFlags() & Qt.WindowType.FramelessWindowHint)
        titles = [lab.text() for lab in dlg.findChildren(QLabel) if lab.objectName() == "stepTitle"]
        assert titles == [
            "Проверь, что всё работает",
            "Проверь AlecaFrame",
            "Запусти Warframe",
        ]
        roles = {b.text(): b.objectName() for b in dlg.findChildren(QPushButton)}
        assert "Демо HUD" not in roles
        assert roles["ПРОВЕРИТЬ ГОТОВНОСТЬ"] == "ghost"
        assert roles["ПРОВЕРИТЬ ALECAFRAME"] == "ghost"
        assert roles["ЗАПУСТИТЬ WARFRAME"] == "secondary"
        assert roles["НАЧАТЬ"] == "primary"
        # скрытые действия шага 02 (появляются только при неудачной проверке AlecaFrame)
        assert roles["ЗАПУСТИТЬ ALECAFRAME"] == "secondary"
        assert roles["ИСПОЛЬЗОВАТЬ LEDGERX"] == "ghost"
        assert [
            b.text() for b in dlg.findChildren(QPushButton) if b.objectName() == "primary"
        ] == ["НАЧАТЬ"]

        dlg.show()
        qapp.processEvents()
        assert dlg.isVisible() is True
        assert dlg._aleca_actions.isVisible() is False
        assert dlg._launch_extra.isVisible() is False
        assert all(not lab.isVisible() for lab in dlg._step_done.values())

        called: list[str] = []
        opened: list[str] = []
        seen_visible: list[bool] = []

        def _open_selfcheck():
            # MF1: welcome уже скрыт в момент вызова open_selfcheck_dialog (SelfCheck поверх).
            seen_visible.append(dlg.isVisible())
            opened.append("selfcheck")

        w.open_selfcheck_dialog = _open_selfcheck
        ctrl.launch_game = lambda: called.append("launch")

        # шаг 01: открывает проверку готовности; при None-моке welcome возвращается, но НЕ помечается.
        next(b for b in dlg.findChildren(QPushButton) if b.text() == "ПРОВЕРИТЬ ГОТОВНОСТЬ").click()
        assert opened == ["selfcheck"]
        assert seen_visible == [False]  # hide() до вызова SelfCheck
        assert dlg.isVisible() is True and accepted == []
        assert dlg._step_done["selfcheck"].isVisible() is False  # MF2: без результата бейджа нет

        # шаг 03 (secondary): запускает игру, окно не закрывает; «ГОТОВО» не ставится (MF2).
        next(b for b in dlg.findChildren(QPushButton) if b.text() == "ЗАПУСТИТЬ WARFRAME").click()
        assert called == ["launch"]
        assert dlg.isVisible() is True and accepted == []
        assert dlg._step_done["launch"].isVisible() is False
        assert dlg._launch_extra.isVisible() is True
        assert dlg._launch_status.text() == (
            "Команда запуска отправлена. Если игра не открылась — Настройки → Система."
        )

        # «НАЧАТЬ» — единственный путь с accepted: закрывает, result()==1.
        dlg._btn_start.click()
        assert accepted == [1]
        assert dlg.isVisible() is False
        assert dlg.result() == 1
    finally:
        dlg.close()

    # Esc закрывает БЕЗ accepted: result()==0 (приветствие покажется в следующий раз).
    dlg2 = WelcomeDialog(ctrl, window=w)
    accepted2: list[int] = []
    dlg2.accepted.connect(lambda: accepted2.append(1))
    try:
        dlg2.show()
        qapp.processEvents()
        assert dlg2.isVisible() is True
        QTest.keyClick(dlg2, Qt.Key.Key_Escape)
        qapp.processEvents()
        assert dlg2.isVisible() is False
        assert accepted2 == []
        assert dlg2.result() == 0
    finally:
        dlg2.close()


def test_welcome_selfcheck_badge_waits_for_dialog(new_window, qapp):
    """0.8.1 MF1/MF2: welcome скрыт, пока открыт SelfCheck; «ГОТОВО» — только за all-ok."""
    from PySide6.QtWidgets import QDialog, QPushButton

    from havvframe.ui.welcome_dialog import WelcomeDialog

    class _FakeSelfCheck(QDialog):
        def __init__(self, checks, parent=None):
            super().__init__(parent)
            self._checks = list(checks)

    ok = [{"id": "catalog", "title": "Каталог", "level": "ok", "ok": True, "detail": "", "hint": ""}]
    warn = ok + [{"id": "aleca", "title": "AlecaFrame", "level": "warn", "ok": False,
                  "detail": "", "hint": ""}]
    fail = ok + [{"id": "ocr", "title": "OCR", "level": "fail", "ok": False,
                  "detail": "", "hint": ""}]

    w = new_window
    ctrl = w._controller
    dlg = WelcomeDialog(ctrl, window=w)
    fake = _FakeSelfCheck(ok, w)
    try:
        w.open_selfcheck_dialog = lambda: (fake.show(), fake)[1]
        dlg.show()
        qapp.processEvents()
        btn = next(b for b in dlg.findChildren(QPushButton) if b.text() == "ПРОВЕРИТЬ ГОТОВНОСТЬ")

        btn.click()
        qapp.processEvents()
        # MF1: пока SelfCheck открыт, welcome скрыт — диалог проверки поверх и активен.
        assert dlg.isVisible() is False
        assert fake.isVisible() is True
        assert qapp.activeWindow() is fake
        assert dlg._step_done["selfcheck"].isVisible() is False  # ждём finished

        # all-ok → после закрытия SelfCheck welcome снова видим/активен, бейдж «ГОТОВО» стоит.
        fake.accept()
        qapp.processEvents()
        assert fake.isVisible() is False
        assert dlg.isVisible() is True
        assert dlg.isActiveWindow() is True
        assert dlg._step_done["selfcheck"].isVisible() is True

        # warn → бейджа нет; повторный клик по той же заглушке работает (finished не дублируется).
        fake._checks = list(warn)
        btn.click()
        qapp.processEvents()
        assert dlg.isVisible() is False and fake.isVisible() is True
        fake.reject()
        qapp.processEvents()
        assert dlg.isVisible() is True
        assert dlg._step_done["selfcheck"].isVisible() is False

        # fail → бейджа нет.
        fake._checks = list(fail)
        btn.click()
        qapp.processEvents()
        fake.accept()
        qapp.processEvents()
        assert dlg.isVisible() is True
        assert dlg._step_done["selfcheck"].isVisible() is False

        # пустой список проверок → бейджа нет.
        fake._checks = []
        btn.click()
        qapp.processEvents()
        fake.reject()
        qapp.processEvents()
        assert dlg.isVisible() is True
        assert dlg._step_done["selfcheck"].isVisible() is False

        # QDialog без _checks → результат не считается all-ok, бейджа нет.
        plain = QDialog(w)
        w.open_selfcheck_dialog = lambda: (plain.show(), plain)[1]
        btn.click()
        qapp.processEvents()
        assert dlg.isVisible() is False and plain.isVisible() is True
        plain.accept()
        qapp.processEvents()
        assert dlg.isVisible() is True
        assert dlg._step_done["selfcheck"].isVisible() is False
    finally:
        fake.close()
        dlg.close()


def test_welcome_dialog_alecaframe_step(new_window, qapp):
    """0.8.1: шаг 02 — проверка AlecaFrame, запуск и переключение на LedgerX."""
    from PySide6.QtWidgets import QPushButton

    from havvframe.ui.welcome_dialog import WelcomeDialog

    w = new_window
    ctrl = w._controller
    dlg = WelcomeDialog(ctrl, window=w)
    accepted: list[int] = []
    dlg.accepted.connect(lambda: accepted.append(1))
    try:
        dlg.show()
        qapp.processEvents()
        btn = next(b for b in dlg.findChildren(QPushButton) if b.text() == "ПРОВЕРИТЬ ALECAFRAME")

        # ok (FakeController по умолчанию: state ok, mode alecaframe).
        btn.click()
        assert dlg._aleca_status.text() == "AlecaFrame на связи — данные свежие."
        assert dlg._aleca_status.isVisible() is True
        assert dlg._aleca_actions.isVisible() is False
        assert dlg._step_done["alecaframe"].isVisible() is True
        assert dlg.isVisible() is True

        # не-ok: статус с причиной, действия «запустить»/«LedgerX» показаны, бейдж скрыт.
        ctrl.inventory_health_override = {
            "alecaframe": {"state": "missing", "message": "файл AlecaFrame не найден"},
        }
        btn.click()
        assert dlg._aleca_status.text() == "AlecaFrame не отвечает (файл AlecaFrame не найден)."
        assert dlg._aleca_actions.isVisible() is True
        assert dlg._step_done["alecaframe"].isVisible() is False
        assert dlg.isVisible() is True

        # запуск AlecaFrame: успех → «Запускаю…», неудача → «Не нашёл…»; действия остаются.
        ctrl.launch_alecaframe = lambda: True
        dlg._btn_launch_aleca.click()
        assert dlg._aleca_status.text() == "Запускаю AlecaFrame… Это может занять несколько секунд."
        assert dlg._aleca_actions.isVisible() is True
        ctrl.launch_alecaframe = lambda: False
        dlg._btn_launch_aleca.click()
        assert dlg._aleca_status.text() == "Не нашёл AlecaFrame — открой её вручную через Overwolf."
        assert dlg._aleca_actions.isVisible() is True

        # «ИСПОЛЬЗОВАТЬ LEDGERX»: переключает источник, скрывает действия, ставит бейдж.
        dlg._btn_use_ledgerx.click()
        assert ("set_inventory_mode", "ledgerx") in ctrl.calls
        assert ctrl.inventory_mode() == "ledgerx"
        assert dlg._aleca_status.text() == "Включён встроенный учёт (LedgerX) — можно продолжать."
        assert dlg._aleca_actions.isVisible() is False
        assert dlg._step_done["alecaframe"].isVisible() is True
        assert dlg.isVisible() is True

        # повторная проверка в режиме LedgerX: режим важнее state.
        btn.click()
        assert dlg._aleca_status.text() == "Включён встроенный учёт (LedgerX)."
        assert dlg._aleca_actions.isVisible() is False
        assert dlg._step_done["alecaframe"].isVisible() is True
        assert dlg.isVisible() is True and accepted == []
    finally:
        dlg.close()


# --------------------------------------------------------------------------- 0.8.3: нижняя кромка неактивного #chip
def test_chip_normal_bottom_border_visible(qapp):
    """0.8.3: у невыбранного #chip нижняя кромка — видимая рамка BORDER 2 px, а не transparent.

    Раньше нижние 2 px были зарезервированы прозрачными ради золотой полосы active/checked,
    поэтому у неактивных чипов (эр, «Мои ордера», «Ориентир») отсутствовала нижняя часть рамки.
    """
    import re

    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QPushButton

    from havvframe.ui.theme import BORDER, QSS

    # 1) Собранный QSS: обычное состояние #chip (не :hover/:focus/active/checked).
    base = re.search(r"QPushButton#chip\s*\{([^}]*)\}", QSS)
    assert base is not None
    bottom = re.search(r"border-bottom\s*:\s*([^;]+);", base.group(1))
    assert bottom is not None
    assert bottom.group(1).strip() == f"2px solid {BORDER}"
    assert "transparent" not in bottom.group(1).lower()

    # 2) Offscreen-рендер: нижние 2 px неактивного чипа окрашены в цвет рамки (как верх/бока),
    #    толщина 2 px сохранена — высота чипа остаётся 30 px.
    btn = QPushButton("ВСЕ")
    btn.setObjectName("chip")
    btn.setStyleSheet(QSS)
    btn.resize(btn.sizeHint())
    assert btn.height() == 30
    img = btn.grab().toImage()
    width, height = img.width(), img.height()
    border = QColor(BORDER).rgb()
    assert width >= 8 and height == btn.height()
    for x in (width // 4, width // 2, 3 * width // 4):
        assert img.pixel(x, height - 1) == border
        assert img.pixel(x, height - 2) == border
    assert img.pixel(width // 2, 0) == border  # верхняя кромка — та же рамка


# --------------------------------------------------------------------------- M1: ссылки GitHub Releases
class _OpenUrlRecorder:
    """Подмена QDesktopServices.openUrl: копит QUrl и не трогает браузер/сеть."""

    def __init__(self) -> None:
        self.urls: list = []

    def openUrl(self, url) -> bool:  # noqa: N802 - имя API Qt
        self.urls.append(url)
        return True

    def strings(self) -> list[str]:
        return [url.toString() for url in self.urls]


def test_m1_links_constants():
    from havvframe.core.links import RELEASES_URL, REPO_URL

    assert REPO_URL == "https://github.com/FearkeCPO/HavvFrame"
    assert RELEASES_URL == REPO_URL + "/releases"
    assert RELEASES_URL == "https://github.com/FearkeCPO/HavvFrame/releases"


def test_m1_settings_system_releases_button(new_window, monkeypatch):
    from PySide6.QtCore import QUrl

    from havvframe.core.links import RELEASES_URL
    from havvframe.ui import pages_misc

    rec = _OpenUrlRecorder()
    monkeypatch.setattr(pages_misc, "QDesktopServices", rec)

    w = new_window
    w.show_page("settings")
    page = w._settings_page
    page.set_tab("system")
    page.refresh_system_status()

    btn = page._btn_releases
    assert btn is not None
    assert btn.objectName() == "linkBtn"
    assert btn.text() == "GitHub Releases"
    assert btn.toolTip() == RELEASES_URL
    assert page._panels["system"].isHidden() is False
    assert btn.isHidden() is False
    # pinned B4: фиктивной «проверки обновлений» нет, строка осталась plain-текстом
    assert not hasattr(page, "_btn_updates")
    assert "<" not in page._updates_label.text() and ">" not in page._updates_label.text()

    btn.click()
    assert rec.strings() == [QUrl(RELEASES_URL).toString()]


def test_m1_about_page_releases_button(new_window, monkeypatch):
    from PySide6.QtCore import QUrl
    from PySide6.QtWidgets import QLabel, QPushButton

    from havvframe.core.links import RELEASES_URL
    from havvframe.ui import pages_misc

    rec = _OpenUrlRecorder()
    monkeypatch.setattr(pages_misc, "QDesktopServices", rec)

    w = new_window
    w.show_page("about")
    page = w._about_page
    btn = page._about_releases_btn
    assert btn.objectName() == "linkBtn"
    assert btn.text() == "GitHub Releases"
    assert btn.toolTip() == RELEASES_URL
    assert btn.isHidden() is False
    # кнопка — в карточке «ОБНОВЛЕНИЯ»
    upd = next(lab for lab in page.findChildren(QLabel) if lab.text() == "ОБНОВЛЕНИЯ")
    assert btn in upd.parentWidget().findChildren(QPushButton)

    btn.click()
    assert rec.strings() == [QUrl(RELEASES_URL).toString()]
    # pinned B4: статичная строка обновлений и отсутствие «проверки» не тронуты
    assert not hasattr(page, "_btn_updates")


def test_m1_about_links_block_buttons(new_window, monkeypatch):
    from PySide6.QtCore import QUrl
    from PySide6.QtWidgets import QLabel, QPushButton

    from havvframe.core.links import RELEASES_URL
    from havvframe.ui import pages_misc
    from havvframe.ui.pages_misc import _ABOUT_LINKS

    rec = _OpenUrlRecorder()
    monkeypatch.setattr(pages_misc, "QDesktopServices", rec)

    # M1: первой в блоке идёт ссылка на релизы, старые три — на месте.
    assert _ABOUT_LINKS[0] == ("GITHUB RELEASES", RELEASES_URL)
    for pair in (
        ("WARFRAME.MARKET", "https://warframe.market"),
        ("EULA WARFRAME", "https://www.warframe.com/en/eula"),
        ("ALECAFRAME FAQ", "https://docs.alecaframe.com/faq"),
    ):
        assert pair in _ABOUT_LINKS

    w = new_window
    w.show_page("about")
    page = w._about_page
    section = next(
        lab for lab in page.findChildren(QLabel) if lab.text() == "БЕЗОПАСНОСТЬ И ССЫЛКИ"
    )
    card = section.parentWidget()
    link_btns = [b for b in card.findChildren(QPushButton) if b.objectName() == "linkBtn"]
    by_text: dict[str, list[QPushButton]] = {}
    for b in link_btns:
        by_text.setdefault(b.text(), []).append(b)
    assert set(by_text) == {title for title, _ in _ABOUT_LINKS}

    for title, url in _ABOUT_LINKS:
        matches = by_text[title]
        assert len(matches) == 1, title
        assert matches[0].toolTip() == url
        rec.urls.clear()
        matches[0].click()
        assert rec.strings() == [QUrl(url).toString()], title


def test_money_views_refresh_on_status_change_not_on_status_tick(new_window, qapp, monkeypatch):
    """0.9.x: the 1 Hz status timer must not rescan the platinum report; status_changed does."""
    w = new_window
    ctrl = w._controller
    zero = {"from": 0, "to": 0, "earned": 0, "spent": 0, "net": 0, "count": 0,
            "categories": {}, "top": []}
    report = {
        "ts": 0, "today": dict(zero), "week": dict(zero), "month": dict(zero),
        "all_time": dict(zero), "series": [], "recent": [], "has_data": False,
        "balance_now": 125,
    }
    ctrl.platinum_report_data = report
    w.show_page("report")
    page = w._report_page
    assert "125" in page._balance_now_label.text()
    calls: list[int] = []
    real = ctrl.platinum_report
    monkeypatch.setattr(ctrl, "platinum_report", lambda: calls.append(1) or real())
    # a 1 Hz status tick must not trigger the expensive platinum report refresh
    w._refresh_status()
    assert calls == []
    # an actual controller status change still refreshes the open report
    report["balance_now"] = 130
    ctrl.status_changed.emit()
    qapp.processEvents()
    assert calls and "130" in page._balance_now_label.text()
    # live unknown (wallet present) must not show the old snapshot end as «сейчас»
    report["wallet"] = {"amount": None, "source": "", "confidence": "unknown"}
    report["balance_now"] = None
    report["all_time"] = dict(zero, balance_end=486, balance_start=400, balance_delta=86)
    ctrl.status_changed.emit()
    qapp.processEvents()
    assert page._balance_now_label.text() == "—"
