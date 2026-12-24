"""0.8.3: UI мистификаторов — ячейки (item, rank), цены по рангу, сортировки, выбор и продажа."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from havvframe.core.models import PriceQuote
from havvframe.ui.data import arcane_cell_key, arcane_cells
from havvframe.ui.pages_inventory import InventoryPage


@pytest.fixture
def new_window(qapp, fake_controller):
    """MainWindow с FakeController (тот же паттерн, что в test_ui_new.py)."""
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


_SLUGS = {"a1": "arcane_strike", "a2": "arcane_precision",
          "a3": "exodia_hunt", "a4": "arcane_omen"}


def _quotes():
    return {
        "a1": PriceQuote(item_id="a1", available=True, arcane=True, max_rank=5,
                         rank0_unit=7.5, max_unit=90.0, unit_price=7.5,
                         platinum=8, per_trade=1),
        "a2": PriceQuote(item_id="a2", available=True, arcane=True, max_rank=5,
                         rank0_unit=5.0, max_unit=50.0, unit_price=5.0,
                         platinum=5, per_trade=1),
        "a3": PriceQuote(item_id="a3", available=True, arcane=True, max_rank=5,
                         rank0_unit=5.0, max_unit=50.0, unit_price=5.0,
                         platinum=5, per_trade=1),
        "a4": PriceQuote(item_id="a4", available=True, arcane=True, max_rank=5,
                         rank0_unit=4.0, max_unit=40.0, unit_price=4.0,
                         platinum=4, per_trade=1),
    }


class _ArcMarket:
    """Fake MarketClient: cached/peek quotes + recording prefetch."""

    def __init__(self, quotes=None):
        self.quotes = dict(quotes or {})
        self.prefetched: list[list[dict]] = []

    def cached_quote(self, item_id):
        return self.quotes.get(item_id)

    def peek_quote(self, item_id):
        return self.quotes.get(item_id)

    def prefetch(self, items, force=False):
        self.prefetched.append([dict(it) for it in items])


def _rows_with_slugs():
    return [dict(r, slug=_SLUGS[r["id"]]) for r in _arcane_rows()]


def test_arcane_cells_split_and_helpers():
    """0.8.3: arcane_cells → ячейки id:rank; count/total/is_maxed/all_ranks; max_rank None→5; ranks={}."""
    cells = arcane_cells(_arcane_rows())
    assert [c["key"] for c in cells] == ["a1:5", "a1:0", "a2:0", "a3:4", "a3:0", "a4:3"]
    assert [c["count"] for c in cells] == [1, 4, 11, 1, 3, 2]
    assert [c["total_count"] for c in cells] == [5, 5, 11, 4, 4, 2]
    assert [c["rank"] for c in cells] == [5, 0, 0, 4, 0, 3]
    assert [c["is_maxed"] for c in cells] == [True, False, False, False, False, False]
    assert cells[0]["ranks"] == {5: 1} and cells[0]["all_ranks"] == {5: 1, 0: 4}
    assert cells[1]["ranks"] == {0: 4} and cells[1]["all_ranks"] == {5: 1, 0: 4}
    assert arcane_cell_key("a1", 5) == "a1:5"
    assert arcane_cells(cells) == cells  # idempotent

    rows = [
        {"id": "b1", "ru_name": "B1", "count": 2, "ranks": {5: 2}, "max_rank": None},
        {"id": "b2", "ru_name": "B2", "count": 1, "ranks": {6: 1}, "max_rank": 5},
        {"id": "b3", "ru_name": "B3", "count": 7, "ranks": {}},
    ]
    by_key = {c["key"]: c for c in arcane_cells(rows)}
    assert by_key["b1:5"]["is_maxed"] is True and by_key["b1:5"]["max_rank"] == 5
    assert by_key["b2:6"]["is_maxed"] is True  # rank > max_rank → maxed
    assert by_key["b3"]["rank"] == 0 and by_key["b3"]["is_maxed"] is False
    assert by_key["b3"]["key"] == "b3" and by_key["b3"]["count"] == 7

    assert InventoryPage._fmt_platinum(None) == "—"
    assert InventoryPage._fmt_platinum(90.0) == "90"
    assert InventoryPage._fmt_platinum(7.5) == "7,5"
    assert InventoryPage._fmt_platinum(112.5) == "112,5"
    assert InventoryPage._fmt_platinum(22.5) == "22,5"
    assert InventoryPage._cell_short(cells[0]) == "макс. · 5 ур."
    assert InventoryPage._cell_short(cells[1]) == "0 ур."
    assert InventoryPage._cell_short(cells[3]) == "4 ур."
    assert InventoryPage._cell_short({"ranks": {5: 1}}) == ""
    # MF1: badge cells use the short form in _rank_text too; legacy aggregates keep old wording.
    assert InventoryPage._rank_text(cells[0]) == InventoryPage._cell_short(cells[0])
    assert InventoryPage._rank_text(cells[0]) == "макс. · 5 ур."
    assert InventoryPage._rank_text(cells[1]) == "0 ур."
    # legacy aggregates keep their old badge wording
    assert InventoryPage._rank_text({"ranks": {5: 1, 0: 4}}) == "ур. 5 (+4)"
    assert InventoryPage._rank_text({"ranks": {3: 2}}) == "ур. 3"
    # MF2: «≈ » only for estimates; market/int/no-price unchanged.
    assert InventoryPage._price_text(75.0, True) == "≈ 75"
    assert InventoryPage._price_text(90.0, False) == "90"
    assert InventoryPage._price_text(7.5, False) == "7,5"
    assert InventoryPage._price_text(None, True) == "—"


def test_arcane_cell_prices_by_rank_and_sorting(new_window):
    """0.8.3: _cell_price/_cell_unit по рангу, тултипы, _prefetch ranks, сортировки count/rank/name/price."""
    w = new_window
    page = w._inventory_page
    ctrl = w._controller
    market = _ArcMarket(_quotes())
    ctrl.market = market
    page.set_tab("arcanes")
    page._all_rows = _rows_with_slugs()
    page._rebuild()

    # _prefetch_prices: одна запись на item, ranks = объединение рангов его ячеек.
    pref = {it["id"]: it for it in market.prefetched[-1]}
    assert len(market.prefetched[-1]) == 4
    assert pref == {
        "a1": {"id": "a1", "slug": "arcane_strike", "ranks": [0, 5]},
        "a2": {"id": "a2", "slug": "arcane_precision", "ranks": [0]},
        "a3": {"id": "a3", "slug": "exodia_hunt", "ranks": [0, 4]},
        "a4": {"id": "a4", "slug": "arcane_omen", "ranks": [3]},
    }
    assert page._sub_label.text() == "4 предмета · 6 позиций · Мистификаторы"

    cells = {r["key"]: r for r in page._all_rows}
    # maxed = max_unit; r0 = rank0_unit; промежуточные = rank0 × need (need 4 = 15, 3 = 10).
    assert page._cell_price(cells["a1:5"]) == 90.0
    assert page._cell_price(cells["a1:0"]) == 7.5
    assert page._cell_price(cells["a3:4"]) == 75.0
    assert page._cell_price(cells["a4:3"]) == 40.0
    assert page._cell_unit(cells["a1:0"]) == 7.5
    # MF3: _sell_unit/_selection_unit — half-up цена продажи; список/плитка — точный unit.
    assert page._sell_unit(cells["a1:5"]) == 90.0
    assert page._sell_unit(cells["a1:0"]) == 8.0
    assert page._selection_unit(cells["a1:0"]) == 8.0
    assert page._sell_unit(cells["a3:4"]) == 75.0
    assert page._sell_unit(cells["a4:3"]) == 40.0

    # _price_labels = 4-tuple (key, item_id, rank|None, label); цена — за штуку, с запятой.
    assert all(len(t) == 4 for t in page._price_labels)
    price = {key: (iid, rank, lab.text()) for key, iid, rank, lab in page._price_labels}
    assert price["a1:5"] == ("a1", 5, "90")
    assert price["a1:0"] == ("a1", 0, "7,5")
    assert price["a2:0"][2] == "5"
    # r1..max−1 — формула-оценка → префикс «≈ » (рыночные r0/maxed — без него).
    assert price["a3:4"][2] == "≈ 75"
    assert price["a4:3"][2] == "≈ 40"

    assert page._price_tooltip(cells["a1:5"]) == (
        "Максимальный ранг (5 ур.): типичная онлайн-цена Warframe.Market — 90 пл. за шт."
    )
    assert page._price_tooltip(cells["a1:0"]) == (
        "Нулевой ранг: типичная онлайн-цена Warframe.Market — 7,5 пл. за шт."
    )
    assert "Оценка для 4 ур." in page._price_tooltip(cells["a3:4"])
    # F2: r0 без rank-0 среза — оценка от максимума, НЕ «типичная онлайн-цена».
    f2_quote = PriceQuote(
        item_id="f2", available=True, arcane=True, max_rank=5,
        rank0_unit=None, max_unit=80.0, unit_price=None, platinum=None, per_trade=1,
    )
    assert page._price_tooltip_for("f2", 0, f2_quote) == (
        "Нулевой ранг: ордеров 0 ур. в онлайне нет — оценка от максимума: "
        "80 / 21 = 3,8 пл. за шт."
    )

    def keys():
        return [r["key"] for r in page._rows]

    # count: ячейки предмета рядом (по сумме копий), maxed-ячейка первой внутри предмета.
    assert keys() == ["a2:0", "a1:5", "a1:0", "a3:4", "a3:0", "a4:3"]
    page._sort_box.setCurrentIndex(page._sort_box.findData("rank"))
    assert keys() == ["a1:5", "a3:4", "a4:3", "a2:0", "a1:0", "a3:0"]
    page._sort_box.setCurrentIndex(page._sort_box.findData("name"))
    assert keys() == ["a3:4", "a3:0", "a2:0", "a1:5", "a1:0", "a4:3"]
    page._sort_box.setCurrentIndex(page._sort_box.findData("price"))
    # вся maxed-группа первее; затем немаксed по цене ↓; tie → total copies/name.
    assert keys() == ["a1:5", "a3:4", "a4:3", "a1:0", "a2:0", "a3:0"]

    # unknown-цена уходит в конец price-сортировки; старый quote без arcane → «—» + «не загружена».
    market.quotes.pop("a4")
    page._rebuild()
    assert keys() == ["a1:5", "a3:4", "a1:0", "a2:0", "a3:0", "a4:3"]
    labels = {key: lab.text() for key, _iid, _rank, lab in page._price_labels}
    assert labels["a4:3"] == "—"
    cells = {r["key"]: r for r in page._all_rows}
    assert page._price_tooltip(cells["a4:3"]) == "Цена ещё не загружена"

    market.quotes["a1"] = SimpleNamespace(
        platinum=8, per_trade=1, unit_price=8.0, arcane=False, stale=False
    )
    page._rebuild()
    labels = {key: lab.text() for key, _iid, _rank, lab in page._price_labels}
    assert labels["a1:5"] == "—" and labels["a1:0"] == "—"
    cells = {r["key"]: r for r in page._all_rows}
    assert page._cell_price(cells["a1:5"]) is None
    assert page._price_tooltip(cells["a1:5"]) == "Цена ещё не загружена"


def test_arcane_cells_selection_rail_and_sell_payload(new_window):
    """0.8.3: выбор ячеек a1:5+a1:0 — ключи/рейл/≈ всего; BatchSell payload с key/rank/per_trade."""
    from PySide6.QtWidgets import QLabel

    w = new_window
    page = w._inventory_page
    ctrl = w._controller
    calls = []
    ctrl.market_batch_sell = lambda items: calls.append(items)
    ctrl.market_account_status = lambda: {
        "available": True, "logged_in": True, "name": "Tenno", "verified": True, "orders": 0,
    }
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.my_sell_orders = lambda: []
    ctrl.market = _ArcMarket(_quotes())
    page.set_tab("arcanes")
    page._all_rows = _arcane_rows()
    page._rebuild()

    page._item_widgets["a1:5"][0].clicked.emit()
    assert page._selected == {"a1:5"}
    assert page._sel_label.text() == "1 позиция · 1 шт."
    assert page._sel_total.text() == "≈ 90"

    page._item_widgets["a1:0"][0].clicked.emit()
    assert page._selected == {"a1:5", "a1:0"}
    assert page._sel_label.text() == "2 позиции · 5 шт."
    # «≈ ВСЕГО» = сумма half-up цен продажи: 90×1 + 8×4 (7,5→8) = 122.
    assert page._sel_total.text() == "≈ 122"
    rail_texts = [lab.text() for lab in page._sel_bar.findChildren(QLabel)]
    assert "×1 · макс. · 5 ур." in rail_texts
    assert "×4 · 0 ур." in rail_texts
    # MF3: рейл/итог считают по half-up цене продажи; точная цена — в подсказке округления.
    assert "90 пл." in rail_texts and "32 пл." in rail_texts
    rail_tips = [
        page._sel_items_layout.itemAt(i).widget().toolTip()
        for i in range(page._sel_items_layout.count())
    ]
    assert any("7,5 → 8 при продаже (округление)" in t for t in rail_tips)
    assert "7,5 → 8 при продаже (округление)" in page._sel_total.toolTip()

    page._btn_sell_selected.click()
    dlg = page._batch_dialog
    assert dlg is not None
    try:
        assert dlg._kicker == "Мистификаторы"
        assert [it["key"] for it in dlg._items] == ["a1:5", "a1:0"]
        assert [
            (it["rank"], it["per_trade"], it["is_maxed"], it["rank_label"])
            for it in dlg._items
        ] == [
            (5, 1, True, "макс. · 5 ур."),
            (0, 1, False, "0 ур."),
        ]
        assert [(it["unit"], it["is_estimated"]) for it in dlg._items] == [
            (90.0, False), (7.5, False),
        ]
        # 90 для r5; 7,5 → 8 (half-up) для r0.
        assert [it["price"] for it in dlg._items] == [90, 8]
        dlg._btn_sell.click()
        assert calls == [[
            {"item_id": "a1", "name": "Мистический Удар", "platinum": 90, "quantity": 1,
             "visible": True, "key": "a1:5", "rank": 5, "per_trade": 1},
            {"item_id": "a1", "name": "Мистический Удар", "platinum": 8, "quantity": 4,
             "visible": True, "key": "a1:0", "rank": 0, "per_trade": 1},
        ]]
    finally:
        dlg.close()
        page._batch_dialog = None


def test_arcane_cells_search_filter_and_max_rank_edges(new_window):
    """0.8.3: поиск/фильтр по ячейкам; max_rank=3 и rank>max → maxed-ячейки с подписями."""
    from PySide6.QtWidgets import QLabel

    w = new_window
    page = w._inventory_page
    page.set_tab("arcanes")
    page._all_rows = [
        {"id": "h1", "ru_name": "Охота Эксодии", "count": 2, "ducats": None,
         "ranks": {4: 1, 3: 1}, "rank": 4, "max_rank": 3},
        {"id": "h2", "ru_name": "Мистик без max_rank", "count": 1, "ducats": None,
         "ranks": {5: 1}, "rank": 5, "max_rank": None},
    ]
    page._rebuild()
    cells = {r["key"]: r for r in page._all_rows}
    assert set(cells) == {"h1:4", "h1:3", "h2:5"}
    assert cells["h1:4"]["is_maxed"] is True  # rank > max_rank
    assert cells["h1:3"]["is_maxed"] is True and cells["h1:3"]["max_rank"] == 3
    assert cells["h2:5"]["is_maxed"] is True and cells["h2:5"]["max_rank"] == 5
    texts = [lab.text() for lab in page._scroll.widget().findChildren(QLabel)]
    assert "макс. · 4 ур." in texts and "макс. · 3 ур." in texts
    assert "макс. · 5 ур." in texts

    # Поиск по названию оставляет обе ячейки предмета, а не только maxed.
    page._search.setText("эксодии")
    assert [r["key"] for r in page._rows] == ["h1:4", "h1:3"]
    page._search.setText("max_rank")
    assert [r["key"] for r in page._rows] == ["h2:5"]
    page._search.setText("нетакого")
    assert page._rows == []
    page._search.setText("")
    assert len(page._rows) == 3

    # Фильтр «Только продаваемое» не ломает ячейки (арканы не listed в «Прайм хламе»).
    page._chk_sellable.setChecked(True)
    assert {r["key"] for r in page._rows} == {"h1:4", "h1:3", "h2:5"}
    page._chk_sellable.setChecked(False)


def test_batch_sell_dialog_estimates_and_rounding(new_window):
    """0.8.3 r5: «≈ … (оценка)» / «7,5 → 8 при продаже» в подписях; целые unit — без пояснений."""
    from havvframe.ui.batch_sell_dialog import BatchSellDialog

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.my_sell_orders = lambda: []
    items = [
        {"item_id": "i1", "key": "i1:5", "rank": 5, "per_trade": 1,
         "name": "Мистический Удар", "count": 1, "price": 90,
         "unit": 90.0, "is_estimated": False, "is_maxed": True,
         "rank_label": "макс. · 5 ур."},
        {"item_id": "i1", "key": "i1:0", "rank": 0, "per_trade": 1,
         "name": "Мистический Удар", "count": 4, "price": 8,
         "unit": 7.5, "is_estimated": False, "is_maxed": False,
         "rank_label": "0 ур."},
        {"item_id": "i2", "key": "i2:4", "rank": 4, "per_trade": 1,
         "name": "Мистическая Точность", "count": 2, "price": 113,
         "unit": 112.5, "is_estimated": True, "is_maxed": False,
         "rank_label": "4 ур."},
        {"item_id": "i3", "key": "i3:2", "rank": 2, "per_trade": 1,
         "name": "Охота Эксодии", "count": 2, "price": 30,
         "unit": 30.0, "is_estimated": True, "is_maxed": False,
         "rank_label": "2 ур."},
    ]
    dlg = BatchSellDialog(ctrl, items, parent=w)
    try:
        assert [sub.text() for _it, _spin, sub in dlg._qty_spins] == [
            "×1 шт. · макс. · 5 ур.",
            "×4 шт. · 0 ур.\n7,5 → 8 при продаже",
            "×2 шт. · 4 ур. · ≈ 112,5 (оценка)\n112,5 → 113 при продаже",
            "×2 шт. · 2 ур. · ≈ 30 (оценка)",
        ]
        assert [s.value() for _it, s, _l in dlg._spins] == [90, 8, 113, 30]
        # half-up суммы: 90×1 + 8×4 + 113×2 + 30×2 = 408.
        assert "408" in dlg._total.text()

        # qty < count: хвост «останется K шт.» идёт после rounding-строки.
        dlg._qty_spins[1][1].setValue(2)
        assert dlg._qty_spins[1][2].text() == (
            "×4 шт. · 0 ур.\n7,5 → 8 при продаже · останется 2 шт."
        )
        assert "392" in dlg._total.text()  # 90 + 8×2 + 226 + 60
    finally:
        dlg.close()


def test_batch_sell_dialog_unknown_price_f1(new_window):
    """0.8.3 r5 F1: price=None → «—»/disabled, не считается и не уходит в payload; refresh открывает строку."""
    from types import SimpleNamespace

    from havvframe.ui.batch_sell_dialog import BatchSellDialog

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.my_sell_orders = lambda: []
    refreshes: list[list[str]] = []
    ctrl.market_refresh_prices = lambda ids: refreshes.append(list(ids))
    calls = []
    ctrl.market_batch_sell = lambda items: calls.append(items)
    unknown_items = [
        {"item_id": "i1", "key": "i1:5", "rank": 5, "per_trade": 1,
         "name": "Мистический Удар", "count": 1, "price": None,
         "is_maxed": True, "rank_label": "макс. · 5 ур."},
        {"item_id": "i1", "key": "i1:0", "rank": 0, "per_trade": 1,
         "name": "Мистический Удар", "count": 4, "price": None,
         "is_maxed": False, "rank_label": "0 ур."},
        {"item_id": "p1", "name": "Бёрстон Прайм: Приёмник", "count": 1, "price": None},
    ]
    quote = PriceQuote(
        item_id="i1", available=True, arcane=True, max_rank=5,
        rank0_unit=7.5, max_unit=90.0, unit_price=7.5, platinum=8, per_trade=1,
    )
    dlg = BatchSellDialog(ctrl, unknown_items, parent=w)
    try:
        assert dlg._price_known == set()
        assert [s.value() for _it, s, _l in dlg._spins] == [0, 0, 0]
        assert all(not s.isEnabled() and s.text() == "—" for _it, s, _l in dlg._spins)
        assert all(not qs.isEnabled() for _it, qs, _sub in dlg._qty_spins)
        assert [lab.text() for _it, _s, lab in dlg._spins] == ["—", "—", "—"]
        assert [sub.text() for _it, _qs, sub in dlg._qty_spins] == [
            "×1 шт. · макс. · 5 ур. · цена не загружена",
            "×4 шт. · 0 ур. · цена не загружена",
            "×1 шт. · цена не загружена",
        ]
        assert dlg._stat_copies.text() == "0" and dlg._stat_new.text() == "0"
        assert dlg._stat_total.text() == "0"
        assert dlg._total.text() == "Итого ≈ 0"
        assert dlg._btn_sell.isEnabled() is False
        assert dlg._btn_refresh.isEnabled() is True
        assert dlg._btn_sell.text() == "Продать"
        assert dlg._sub.isHidden() is False
        assert dlg._sub.text() == "Цены ещё не загружены — нажми «Проверить цены»."
        dlg._btn_sell.click()  # disabled → ничего не уходит
        assert calls == []

        # Refresh: i1 приходит (r5=90, r0=7,5→8), p1 — без unit → остаётся unknown.
        dlg._btn_refresh.click()
        assert refreshes == [["i1", "p1"]]
        dlg._on_price_updated("i1", quote)
        assert dlg._price_known == {"i1:5", "i1:0"}
        assert [s.value() for _it, s, _l in dlg._spins] == [90, 8, 0]
        assert dlg._spins[0][1].isEnabled() and dlg._spins[1][1].isEnabled()
        assert dlg._spins[2][1].isEnabled() is False
        assert dlg._qty_spins[0][1].isEnabled() and dlg._qty_spins[1][1].isEnabled()
        assert dlg._qty_spins[2][1].isEnabled() is False
        assert [sub.text() for _it, _qs, sub in dlg._qty_spins][:2] == [
            "×1 шт. · макс. · 5 ур.",
            "×4 шт. · 0 ур.\n7,5 → 8 при продаже",
        ]
        assert "цена не загружена" in dlg._qty_spins[2][2].text()
        assert dlg._stat_copies.text() == "5" and dlg._stat_new.text() == "2"
        assert "122" in dlg._total.text()  # 90 + 8×4; p1 unknown не считается
        assert dlg._sub.text() == (
            "Без цены: 1 шт. — не войдут в ордера. Нажми «Проверить цены»."
        )
        assert dlg._price_ok == 1 and dlg._price_busy is True
        assert dlg._btn_sell.isEnabled() is False  # пока идёт refresh — busy

        # p1: quote без unit → остаётся unknown, _price_fail; в payload только известные.
        dlg._on_price_updated("p1", SimpleNamespace(unit_price=None, platinum=None, per_trade=1))
        assert dlg._price_fail == 1 and dlg._price_busy is False
        assert dlg._btn_sell.isEnabled() is True  # есть известные строки → можно продавать
        assert "p1" not in dlg._price_known and dlg._spins[2][1].isEnabled() is False
        dlg._btn_sell.click()
        assert calls == [[
            {"item_id": "i1", "name": "Мистический Удар", "platinum": 90, "quantity": 1,
             "visible": True, "key": "i1:5", "rank": 5, "per_trade": 1},
            {"item_id": "i1", "name": "Мистический Удар", "platinum": 8, "quantity": 4,
             "visible": True, "key": "i1:0", "rank": 0, "per_trade": 1},
        ]]
    finally:
        dlg.close()

    # Все цены пришли после refresh → _sub скрыт, primary enabled.
    dlg2 = BatchSellDialog(ctrl, unknown_items, parent=w)
    try:
        dlg2._btn_refresh.click()
        dlg2._on_price_updated("i1", quote)
        dlg2._on_price_updated("p1", SimpleNamespace(unit_price=6.0, platinum=6, per_trade=1))
        assert dlg2._price_known == {"i1:5", "i1:0", "p1"}
        assert dlg2._sub.isHidden() is True
        assert dlg2._btn_sell.isEnabled() is True
        assert dlg2._spins[2][1].isEnabled() is True and dlg2._spins[2][1].value() == 6
        assert dlg2._qty_spins[2][1].isEnabled() is True
    finally:
        dlg2.close()

    # Все pending listed → прежнее «Уже на продаже — пропуск» и «Выставлять нечего».
    existing = [{"id": "o5", "itemId": "i1", "type": "sell", "platinum": 90,
                 "quantity": 1, "visible": True, "rank": 5}]
    ctrl.my_sell_orders_for = lambda item_id: list(existing)
    ctrl.my_sell_orders = lambda: list(existing)
    dlg3 = BatchSellDialog(ctrl, [unknown_items[0] | {"price": 90, "unit": 90.0}], parent=w)
    try:
        assert dlg3._sub.text() == "Уже на продаже — пропуск: 1 шт."
        assert dlg3._btn_sell.text() == "Выставлять нечего"
        assert dlg3._btn_sell.isEnabled() is False
    finally:
        dlg3.close()


def test_sell_dialog_unknown_price_f1_and_rounding_notes(new_window):
    """0.8.3 r5 F1: price=None → «—»/disabled; ручной ввод/refresh; дробный unit в note."""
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
    row5 = {"id": "i1", "ru_name": "Мистический Удар", "count": 1, "rank": 5}
    quote = PriceQuote(
        item_id="i1", available=True, arcane=True, max_rank=5,
        rank0_unit=7.5, max_unit=112.5, unit_price=7.5, platinum=8, per_trade=1,
    )

    # 1) неизвестная цена: спин «—»/0, primary disabled, note/summary; disabled click не шлёт create.
    dlg = SellDialog(ctrl, row5, price=None, parent=w)
    try:
        assert dlg._price_known is False
        assert dlg._price_spin.value() == 0 and dlg._price_spin.text() == "—"
        assert dlg._btn_primary.isEnabled() is False
        assert dlg._price_note.isHidden() is False
        assert dlg._price_note.text() == (
            "Цена не загружена — нажми «Обновить цену» или введи цену вручную."
        )
        assert dlg._summary.text() == "Укажи цену — без неё ордер не выставить."
        dlg._btn_primary.click()
        assert creates == []

        # Ручной ввод снимает блокировку.
        dlg._price_spin.setValue(50)
        assert dlg._price_known is True and dlg._btn_primary.isEnabled() is True
        assert dlg._price_note.isHidden() is True
        assert dlg._summary.text() == (
            "Будет выставлен ордер: продажа 50 пл. ×1 шт. · всего 50 пл. · ранг 5 · видимый"
        )
        dlg._btn_primary.click()
        assert creates == [(("i1", 50, 1), {"visible": True, "rank": 5, "per_trade": 1})]
        dlg._on_action("create", True, "")
    finally:
        dlg.close()

    # 2) refresh неизвестной цены: 112,5 → 113, primary enabled, note «Цена загружена…».
    dlg2 = SellDialog(ctrl, row5, price=None, parent=w)
    try:
        dlg2._btn_refresh_price.click()
        assert refreshes == ["i1"]
        dlg2._on_price_updated("i1", quote)
        assert dlg2._price_known is True and dlg2._btn_primary.isEnabled() is True
        assert dlg2._price_spin.value() == 113
        assert dlg2._price_note.text() == "Цена загружена: 113 пл. (112,5 → 113 при продаже)"
        assert "всего 113 пл." in dlg2._summary.text()
    finally:
        dlg2.close()

    # 3) известная цена 90 → 113: note с округлением; повторно — «актуальна … без изменений».
    dlg3 = SellDialog(ctrl, row5, price=90, parent=w)
    try:
        dlg3._btn_refresh_price.click()
        dlg3._on_price_updated("i1", quote)
        assert dlg3._price_spin.value() == 113
        assert dlg3._price_note.text() == (
            "Цена обновлена: 90 → 113 пл. (112,5 → 113 при продаже)"
        )
        dlg3._btn_refresh_price.click()
        dlg3._on_price_updated("i1", quote)
        assert dlg3._price_note.text() == (
            "Цена актуальна: 113 пл. (без изменений; 112,5 → 113 при продаже)"
        )
    finally:
        dlg3.close()

    # 4) r0: 7,5 → 8; note «5 → 8 пл. (7,5 → 8 при продаже)».
    row0 = {"id": "i1", "ru_name": "Мистический Удар", "count": 5, "rank": 0}
    dlg4 = SellDialog(ctrl, row0, price=5, parent=w)
    try:
        dlg4._btn_refresh_price.click()
        dlg4._on_price_updated("i1", quote)
        assert dlg4._price_spin.value() == 8
        assert dlg4._price_note.text() == "Цена обновлена: 5 → 8 пл. (7,5 → 8 при продаже)"
    finally:
        dlg4.close()


def test_sell_dialog_estimated_rank_marks_estimate(new_window):
    """0.8.3 r5b: r1..max−1 — «оценка» в note/subtitle/summary/подписи поля; maxed/r0 — без."""
    from havvframe.ui.sell_dialog import SellDialog

    w = new_window
    ctrl = w._controller
    ctrl.market_refresh_item_price = lambda item_id: None
    quote = PriceQuote(
        item_id="i1", available=True, arcane=True, max_rank=5,
        rank0_unit=7.5, max_unit=90.0, unit_price=7.5, platinum=8, per_trade=1,
    )

    def refreshed(order, row, q=quote):
        ctrl.my_sell_orders_for = lambda item_id: [dict(order)]
        dlg = SellDialog(ctrl, row, parent=w)
        try:
            dlg._btn_refresh_price.click()
            dlg._on_price_updated("i1", q)
            return {
                "price": dlg._price_spin.value(),
                "estimated": dlg._price_estimated,
                "note": dlg._price_note.text(),
                "subtitle": dlg._sub_label.text(),
                "summary": dlg._summary.text(),
                "label": dlg._price_label.text(),
                "tooltip": dlg._price_spin.toolTip(),
            }
        finally:
            dlg.close()

    # r1: 7,5 × 3 = 22,5 → 23, оценка; старая цена 50 → 23.
    r1 = refreshed(
        {"id": "o1", "itemId": "i1", "type": "sell", "platinum": 50,
         "quantity": 1, "visible": True, "rank": 1},
        {"id": "i1", "ru_name": "Мистический Удар", "count": 2, "rank": 1},
    )
    assert r1 == {
        "price": 23,
        "estimated": True,
        "note": "Цена обновлена: 50 → 23 пл. (оценка; 22,5 → 23 при продаже)",
        "subtitle": (
            "Мистификаторы · ранг 1 · в наличии ×2 · наша цена: 23 пл. · оценка"
        ),
        "summary": (
            "Ордер: продажа 23 пл. ×1 шт. · всего 23 пл. · ранг 1 · оценка · видимый"
        ),
        "label": "Цена за штуку (оценка), пл.:",
        "tooltip": "Цена за одну штуку — оценка по рангу; можно поправить",
    }

    # r4: 7,5 × 15 = 112,5 → 113, оценка; старая цена 50 → 113.
    r4 = refreshed(
        {"id": "o4", "itemId": "i1", "type": "sell", "platinum": 50,
         "quantity": 2, "visible": True, "rank": 4},
        {"id": "i1", "ru_name": "Мистический Удар", "count": 3, "rank": 4},
    )
    assert r4 == {
        "price": 113,
        "estimated": True,
        "note": "Цена обновлена: 50 → 113 пл. (оценка; 112,5 → 113 при продаже)",
        "subtitle": (
            "Мистификаторы · ранг 4 · в наличии ×3 · наша цена: 113 пл. · оценка"
        ),
        "summary": (
            "Ордер: продажа 113 пл. ×2 шт. · всего 226 пл. · ранг 4 · оценка · видимый"
        ),
        "label": "Цена за штуку (оценка), пл.:",
        "tooltip": "Цена за одну штуку — оценка по рангу; можно поправить",
    }

    # r5 maxed: рыночная цена 80 → 90; без «оценка» в note/subtitle/summary/подписи.
    r5 = refreshed(
        {"id": "o5", "itemId": "i1", "type": "sell", "platinum": 80,
         "quantity": 2, "visible": True, "rank": 5},
        {"id": "i1", "ru_name": "Мистический Удар", "count": 3, "rank": 5},
    )
    assert r5 == {
        "price": 90,
        "estimated": False,
        "note": "Цена обновлена: 80 → 90 пл.",
        "subtitle": "Мистификаторы · ранг 5 · в наличии ×3 · наша цена: 90 пл.",
        "summary": "Ордер: продажа 90 пл. ×2 шт. · всего 180 пл. · ранг 5 · видимый",
        "label": "Цена за штуку, пл.:",
        "tooltip": "Цена за одну штуку (цена ранга); можно поправить",
    }

    # r0: рыночная цена 5 → 8 (7,5 → 8); без «оценка».
    r0 = refreshed(
        {"id": "o0", "itemId": "i1", "type": "sell", "platinum": 5,
         "quantity": 4, "visible": True, "rank": 0},
        {"id": "i1", "ru_name": "Мистический Удар", "count": 5, "rank": 0},
    )
    assert r0 == {
        "price": 8,
        "estimated": False,
        "note": "Цена обновлена: 5 → 8 пл. (7,5 → 8 при продаже)",
        "subtitle": "Мистификаторы · ранг 0 · в наличии ×5 · наша цена: 8 пл.",
        "summary": "Ордер: продажа 8 пл. ×4 шт. · всего 32 пл. · ранг 0 · видимый",
        "label": "Цена за штуку, пл.:",
        "tooltip": "Цена за одну штуку (цена ранга); можно поправить",
    }

    # r1 повторно тот же refresh → «Цена актуальна … (без изменений; оценка; …)».
    ctrl.my_sell_orders_for = lambda item_id: [{
        "id": "o1", "itemId": "i1", "type": "sell", "platinum": 50,
        "quantity": 1, "visible": True, "rank": 1,
    }]
    dlg_rep = SellDialog(
        ctrl, {"id": "i1", "ru_name": "Мистический Удар", "count": 2, "rank": 1},
        parent=w,
    )
    try:
        dlg_rep._btn_refresh_price.click()
        dlg_rep._on_price_updated("i1", quote)
        dlg_rep._btn_refresh_price.click()
        dlg_rep._on_price_updated("i1", quote)
        assert dlg_rep._price_note.text() == (
            "Цена актуальна: 23 пл. (без изменений; оценка; 22,5 → 23 при продаже)"
        )
        assert "оценка" in dlg_rep._sub_label.text()
        assert "оценка" in dlg_rep._summary.text()
    finally:
        dlg_rep.close()

    # r4 с ЦЕЛЫМ unit: rank0 2,0 × 15 = 30 → оценка без rounding-строки.
    quote_int = PriceQuote(
        item_id="i1", available=True, arcane=True, max_rank=5,
        rank0_unit=2.0, max_unit=42.0, unit_price=2.0, platinum=2, per_trade=1,
    )
    r4_int = refreshed(
        {"id": "o4", "itemId": "i1", "type": "sell", "platinum": 40,
         "quantity": 1, "visible": True, "rank": 4},
        {"id": "i1", "ru_name": "Мистический Удар", "count": 1, "rank": 4},
        quote_int,
    )
    assert r4_int == {
        "price": 30,
        "estimated": True,
        "note": "Цена обновлена: 40 → 30 пл. (оценка)",
        "subtitle": "Мистификаторы · ранг 4 · в наличии ×1 · наша цена: 30 пл. · оценка",
        "summary": "Ордер: продажа 30 пл. ×1 шт. · всего 30 пл. · ранг 4 · оценка · видимый",
        "label": "Цена за штуку (оценка), пл.:",
        "tooltip": "Цена за одну штуку — оценка по рангу; можно поправить",
    }

    # Новая оценённая строка: is_estimated=True + price=None → label/subtitle сразу с «оценка»,
    # после refresh — note «Цена загружена … (оценка; …)» и summary «Будет выставлен …».
    ctrl.my_sell_orders_for = lambda item_id: []
    row1 = {"id": "i1", "ru_name": "Мистический Удар", "count": 1, "rank": 1}
    dlg_u = SellDialog(ctrl, row1, price=None, is_estimated=True, parent=w)
    try:
        assert dlg_u._price_estimated is True
        assert dlg_u._price_known is False
        assert dlg_u._price_label.text() == "Цена за штуку (оценка), пл.:"
        assert dlg_u._subtitle_text() == "Мистификаторы · ранг 1 · в наличии ×1 · оценка"
        assert dlg_u._summary.text() == "Укажи цену — без неё ордер не выставить."
        dlg_u._btn_refresh_price.click()
        dlg_u._on_price_updated("i1", quote)
        assert dlg_u._price_spin.value() == 23
        assert dlg_u._price_note.text() == (
            "Цена загружена: 23 пл. (оценка; 22,5 → 23 при продаже)"
        )
        assert dlg_u._summary.text() == (
            "Будет выставлен ордер: продажа 23 пл. ×1 шт. · всего 23 пл. · ранг 1 · оценка · видимый"
        )
        assert dlg_u._subtitle_text() == (
            "Мистификаторы · ранг 1 · в наличии ×1 · наша цена: 23 пл. · оценка"
        )
        assert dlg_u._price_spin.toolTip() == "Цена за одну штуку — оценка по рангу; можно поправить"
    finally:
        dlg_u.close()

    # Новая оценённая строка с известной ценой: без refresh уже «оценка» в label/subtitle/summary.
    dlg_p = SellDialog(ctrl, row1, price=23, is_estimated=True, parent=w)
    try:
        assert dlg_p._price_estimated is True and dlg_p._price_spin.value() == 23
        assert dlg_p._price_label.text() == "Цена за штуку (оценка), пл.:"
        assert dlg_p._price_spin.toolTip() == "Цена за одну штуку — оценка по рангу; можно поправить"
        assert dlg_p._subtitle_text() == (
            "Мистификаторы · ранг 1 · в наличии ×1 · наша цена: 23 пл. · оценка"
        )
        assert dlg_p._summary.text() == (
            "Будет выставлен ордер: продажа 23 пл. ×1 шт. · всего 23 пл. · ранг 1 · оценка · видимый"
        )
    finally:
        dlg_p.close()


def test_quote_unit_for_rejects_non_arcane_quote_for_rank(new_window):
    """0.8.3 r6 edge: старый не-арканный кэш (arcane=False, unit_price=7) не подставляется в rank-строку."""
    from havvframe.ui.batch_sell_dialog import BatchSellDialog
    from havvframe.ui.batch_sell_dialog import _quote_unit_for as batch_unit_for
    from havvframe.ui.sell_dialog import SellDialog
    from havvframe.ui.sell_dialog import _quote_unit_for as sell_unit_for

    bad = PriceQuote(
        item_id="i1", available=True, arcane=False, stale=True,
        unit_price=7.0, platinum=7, per_trade=1, error="HTTP 500",
    )
    assert batch_unit_for(bad, 5) is None
    assert sell_unit_for(bad, 5) is None
    assert sell_unit_for(bad, 0) is None
    # arcane=True, но без arcane_unit (старый объект) — тоже не цена ранга
    assert batch_unit_for(SimpleNamespace(arcane=True, unit_price=7.0), 5) is None
    assert sell_unit_for(SimpleNamespace(arcane=True, unit_price=7.0), 5) is None
    # не-арканный путь (rank=None) не затронут
    assert batch_unit_for(bad, None) == 7.0
    assert sell_unit_for(bad, None) == 7.0

    w = new_window
    ctrl = w._controller
    ctrl.my_sell_orders_for = lambda item_id: []
    ctrl.my_sell_orders = lambda: []
    refreshes: list[list[str]] = []
    ctrl.market_refresh_prices = lambda ids: refreshes.append(list(ids))
    items = [
        {"item_id": "i1", "key": "i1:5", "rank": 5, "per_trade": 1,
         "name": "Мистический Удар", "count": 1, "price": None,
         "is_maxed": True, "rank_label": "макс. · 5 ур."},
        {"item_id": "i1", "key": "i1:0", "rank": 0, "per_trade": 1,
         "name": "Мистический Удар", "count": 4, "price": None,
         "is_maxed": False, "rank_label": "0 ур."},
    ]
    good = PriceQuote(
        item_id="i1", available=True, arcane=True, max_rank=5,
        rank0_unit=7.5, max_unit=90.0, unit_price=7.5, platinum=8, per_trade=1,
    )
    bdlg = BatchSellDialog(ctrl, items, parent=w)
    try:
        bdlg._btn_refresh.click()
        assert refreshes == [["i1"]]
        bdlg._on_price_updated("i1", bad)
        # не 7: строка остаётся unknown/disabled; ошибка цены учтена.
        assert bdlg._price_known == set()
        assert [s.value() for _it, s, _l in bdlg._spins] == [0, 0]
        assert all(
            not s.isEnabled() and s.text() == "—" for _it, s, _l in bdlg._spins
        )
        assert all(
            "цена не загружена" in sub.text() for _it, _qs, sub in bdlg._qty_spins
        )
        assert bdlg._price_ok == 0 and bdlg._price_fail == 1
        assert bdlg._price_busy is False
        assert bdlg._status.text() == "Проверка цен — не удалось получить цену: 1."
        assert bdlg._btn_sell.isEnabled() is False
        assert bdlg._sub.text() == "Цены ещё не загружены — нажми «Проверить цены»."
        assert all("7" not in sub.text() for _it, _qs, sub in bdlg._qty_spins)

        # Настоящий arcane-quote после этого → 90/8, ошибка сбрасывается, primary enabled.
        bdlg._btn_refresh.click()
        bdlg._on_price_updated("i1", good)
        assert bdlg._price_known == {"i1:5", "i1:0"}
        assert [s.value() for _it, s, _l in bdlg._spins] == [90, 8]
        assert all(s.isEnabled() for _it, s, _l in bdlg._spins)
        assert bdlg._price_ok == 1 and bdlg._price_fail == 0
        assert bdlg._btn_sell.isEnabled() is True
        assert bdlg._sub.isHidden() is True
    finally:
        bdlg.close()

    # Sell: refresh по r5 с таким quote не меняет спин 90 → 7, показывает ошибку.
    ctrl.market_refresh_item_price = lambda item_id: None
    sdlg = SellDialog(
        ctrl, {"id": "i1", "ru_name": "Мистический Удар", "count": 3, "rank": 5},
        price=90, parent=w,
    )
    try:
        sdlg._btn_refresh_price.click()
        sdlg._on_price_updated("i1", bad)
        assert sdlg._price_spin.value() == 90  # не 7
        assert sdlg._price_known is True
        assert sdlg._btn_primary.isEnabled() is True
        assert sdlg._price_note.isHidden() is False
        assert sdlg._price_note.text() == "Не удалось получить актуальную цену: HTTP 500"
    finally:
        sdlg.close()

    # Sell с НЕИЗВЕСТНОЙ ценой + bad: остаётся 0/«—», primary disabled, note — ошибка.
    sdlg_u = SellDialog(
        ctrl, {"id": "i1", "ru_name": "Мистический Удар", "count": 3, "rank": 5},
        price=None, parent=w,
    )
    try:
        sdlg_u._btn_refresh_price.click()
        sdlg_u._on_price_updated("i1", bad)
        assert sdlg_u._price_known is False
        assert sdlg_u._price_spin.value() == 0 and sdlg_u._price_spin.text() == "—"
        assert sdlg_u._btn_primary.isEnabled() is False
        assert sdlg_u._price_note.text() == "Не удалось получить актуальную цену: HTTP 500"
    finally:
        sdlg_u.close()

    # Не-аркан (rank=None) не затронут: 8 → 7 по старой котировке.
    sdlg_p = SellDialog(
        ctrl, {"id": "p1", "ru_name": "Бёрстон Прайм: Приёмник", "count": 3},
        price=8, parent=w,
    )
    try:
        sdlg_p._btn_refresh_price.click()
        sdlg_p._on_price_updated("p1", bad)
        assert sdlg_p._price_spin.value() == 7
        assert sdlg_p._price_note.text() == "Цена обновлена: 8 → 7 пл."
    finally:
        sdlg_p.close()
