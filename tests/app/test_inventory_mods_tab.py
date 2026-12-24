"""«Моды» tab: no ducat columns, paged list, rank/rarity sorts, rank-aware sale gating."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from havvframe.ui.pages_inventory import InventoryPage


class _Market:
    """Minimal MarketClient fake: quotes + recording prefetch."""

    def __init__(self, quotes=None):
        self.quotes = dict(quotes or {})
        self.prefetched: list[list[dict]] = []

    def cached_quote(self, item_id):
        return self.quotes.get(item_id)

    def peek_quote(self, item_id):
        return self.quotes.get(item_id)

    def prefetch(self, items, force=False):
        self.prefetched.append([dict(it) for it in items])

    def warm_cache_from_store(self):
        pass


def _quote(item_id: str, price: float = 42.0):
    return SimpleNamespace(
        item_id=item_id,
        available=True,
        platinum=price,
        per_trade=1,
        unit_price=price,
        arcane=False,
    )


@pytest.fixture
def page(qapp, fake_controller):
    page = InventoryPage(fake_controller)
    yield page
    try:
        page._timer.stop()
        page._resize_timer.stop()
        page._ratio_timer.stop()
        page.hide()
        page.deleteLater()
        qapp.processEvents()
    except Exception:  # noqa: BLE001
        pass


def _mod_cells(count: int = 692):
    rows = []
    for i in range(count):
        rank = 5 if i == count - 1 else 0
        rows.append(
            {
                "id": f"m{i}",
                "key": f"m{i}:{rank}",
                "ru_name": f"Мод {i:03d}",
                "slug": f"mod_{i}",
                "count": 1,
                "rank": rank,
                "ranks": {rank: 1},
                "ranks_known": True,
                "is_maxed": rank == 5,
                "max_rank": 5,
                "total_count": 1,
                "all_ranks": {rank: 1},
                "tags": ["rare"],
                "rarity": "rare",
            }
        )
    return rows


def test_mods_hide_ducat_columns_for_rows_and_cards(page):
    from PySide6.QtWidgets import QLabel, QWidget

    page.set_tab("mods")
    page._controller.market = _Market({"m1": _quote("m1", 12.0)})
    page._all_rows = [
        {
            "id": "m1",
            "ru_name": "Мод с лишними колонками",
            "slug": "m1",
            "count": 2,
            "ducats": 15,
            "rank": 0,
            "ranks": {0: 2},
            "ranks_known": True,
            "max_rank": 5,
            "tags": ["rare"],
            "rarity": "rare",
        }
    ]
    page._rebuild()

    head = page._make_table_head()
    head_texts = [lab.text().lower() for lab in head.findChildren(QLabel)]
    assert not any("дукат" in text for text in head_texts)
    assert any("предмет" in text for text in head_texts)
    # the row conditional must not add ducat/ratio cells just because `ducats` is set
    assert page._ratio_labels == []
    labels = [lab.text().lower() for lab in page._scroll.widget().findChildren(QLabel)]
    assert not any("дукат" in text for text in labels)
    assert all(
        "дукаты за продажу" not in w.toolTip().lower()
        for w in page._scroll.widget().findChildren(QWidget)
    )

    page._size_sel.set_value("medium", emit=True)
    assert page._ratio_labels == []
    assert all(
        "дукаты за продажу" not in w.toolTip().lower()
        for w in page._scroll.widget().findChildren(QWidget)
    )

    # prime keeps its ducat header (the gate is tab-specific, not a global removal)
    page.set_tab("prime")
    page._all_rows = [{"id": "p1", "ru_name": "Прайм", "slug": "p1", "count": 1, "ducats": 15}]
    page._rebuild()
    head = page._make_table_head()
    head_texts = [lab.text().lower() for lab in head.findChildren(QLabel)]
    assert any("дукат" in text for text in head_texts)


def test_mods_paging_loads_all_692_via_scroll_and_button_preserving_view(page):
    page.set_tab("mods")
    market = _Market()
    page._controller.market = market
    rows = _mod_cells()
    page._all_rows = rows
    page._rebuild()

    assert len(page._rows) == 692
    assert page._shown_count == 250
    assert len(page._item_widgets) == 250
    assert "показано 250 из 692" in page._count_label.text().lower()
    assert not page._more_box.isHidden()
    assert page._load_more_btn.text() == "Показать ещё"
    # prefetch is only for the rendered rows
    loaded = {str(it["id"]) for batch in market.prefetched for it in batch}
    assert loaded == {f"m{i}" for i in range(250)}

    # auto-load near the scroll bottom (the handler is also driven by valueChanged)
    page._on_list_scrolled(page._scroll.verticalScrollBar().maximum())
    assert page._shown_count == 500
    assert len(page._item_widgets) == 500
    assert "показано 500 из 692" in page._count_label.text().lower()
    newly = {str(it["id"]) for it in market.prefetched[-1]}
    assert newly == {f"m{i}" for i in range(250, 500)}

    # explicit fallback button reaches the end
    page._load_more_btn.click()
    assert page._shown_count == 692
    assert len(page._item_widgets) == 692
    assert page._more_box.isHidden()
    assert "показано 692 из 692" in page._count_label.text().lower()
    assert "692 предмета · Моды" in page._sub_label.text()

    # search sees all rows, not only the first page
    page._search.setText("мод 691")
    assert [r["key"] for r in page._rows] == ["m691:5"]
    page._search.setText("")

    # sort by rank sees the high-rank row that was on the last page
    page._sort_box.setCurrentIndex(page._sort_box.findData("rank"))
    assert page._rows[0]["key"] == "m691:5"
    assert page._shown_count == 250

    # default order again, load past the first page, select the last page's row
    page._sort_box.setCurrentIndex(page._sort_box.findData("count"))
    assert "m691:5" not in page._item_widgets
    page._load_more()
    page._load_more()
    assert "m691:5" in page._item_widgets
    page._item_widgets["m691:5"][0].clicked.emit()
    assert page._selected == {"m691:5"}
    assert [r["key"] for r in page._selected_rows()] == ["m691:5"]
    assert page._item_widgets["m691:5"][0].property("selected") is True

    # card modes page too (160 medium, 96 large) and append the next page
    page._size_sel.set_value("medium", emit=True)
    assert page._shown_count == 160 and page._grid is not None
    assert len(page._item_widgets) == 160
    page._load_more()
    assert page._shown_count == 320 and len(page._item_widgets) == 320
    page._size_sel.set_value("large", emit=True)
    assert page._shown_count == 96 and len(page._item_widgets) == 96
    page._load_more()
    assert page._shown_count == 192 and len(page._item_widgets) == 192


def test_mods_sort_by_rank_and_rarity_unknown_last(page):
    page.set_tab("mods")
    page._controller.market = _Market()
    page._all_rows = [
        {"id": "a", "ru_name": "Альфа", "slug": "a", "count": 1, "tags": ["uncommon"]},
        {
            "id": "b",
            "ru_name": "Бета",
            "slug": "b",
            "count": 1,
            "tags_json": '["legendary", "mod"]',
        },
        {
            "id": "c",
            "ru_name": "Гамма",
            "slug": "c",
            "count": 1,
            "ranks": {5: 1},
            "rank": 5,
            "max_rank": 5,
            "ranks_known": True,
            "tags": ["rare"],
        },
        {
            "id": "d",
            "ru_name": "Дельта",
            "slug": "d",
            "count": 1,
            "ranks": {2: 1},
            "rank": 2,
            "max_rank": 5,
            "ranks_known": True,
            "tags": ["common"],
        },
        {"id": "e", "ru_name": "Япсилон", "slug": "e", "count": 1},
    ]
    page._rebuild()

    # LedgerX rank rows became cells; archive rows without ranks stayed aggregate
    by_id = {}
    for row in page._all_rows:
        by_id.setdefault(row["id"], []).append(row)
    assert {r["key"] for r in by_id["c"]} == {"c:5"}
    assert {r["key"] for r in by_id["d"]} == {"d:2"}
    assert all("rank" not in r for r in by_id["b"] if r["id"] == "b")
    assert all("rank" not in r for r in by_id["e"] if r["id"] == "e")

    keys = [page._sort_box.itemData(i) for i in range(page._sort_box.count())]
    assert keys == ["count", "price", "rank", "rarity", "name"]
    assert "ratio" not in keys

    page._sort_box.setCurrentIndex(page._sort_box.findData("rarity"))
    assert [r["ru_name"] for r in page._rows] == [
        "Бета",
        "Гамма",
        "Альфа",
        "Дельта",
        "Япсилон",
    ]

    page._sort_box.setCurrentIndex(page._sort_box.findData("rank"))
    # real ranks first (5, 2); archive and unknown-rank rows go last deterministically
    assert [r["id"] for r in page._rows[:2]] == ["c", "d"]
    assert [r["id"] for r in page._rows[2:]] == ["a", "b", "e"]
    assert all(r.get("rank") is None for r in page._rows[2:])


def test_alecaframe_archive_mod_sale_has_no_fake_rank(page):
    page.set_tab("mods")
    page._controller.market = _Market({"arc1": _quote("arc1", 11.0)})
    page._controller.market_account_status = lambda: {
        "available": True,
        "logged_in": True,
        "name": "Tenno",
        "verified": True,
        "orders": 0,
    }
    calls: list = []
    page._controller.market_batch_sell = lambda items: calls.append(items)
    page._controller.my_sell_orders_for = lambda item_id: []
    page._controller.my_sell_orders = lambda: []
    page._all_rows = [
        {"id": "arc1", "ru_name": "Архивный мод", "slug": "arc1", "count": 3, "tags": ["rare"]}
    ]
    page._rebuild()
    assert "rank" not in page._all_rows[0] and "is_maxed" not in page._all_rows[0]

    page._on_item_clicked(page._all_rows[0])
    assert page._selected == {"arc1"}
    page._on_sell_selected()
    dlg = page._batch_dialog
    assert dlg is not None
    try:
        assert dlg._kicker == "Моды"
        assert dlg._items[0]["rank"] is None
        dlg._btn_sell.click()
        assert calls and len(calls[0]) == 1
        entry = calls[0][0]
        assert entry == {
            "item_id": "arc1",
            "name": "Архивный мод",
            "platinum": 11,
            "quantity": 3,
            "visible": True,
        }
    finally:
        dlg.close()
        page._batch_dialog = None


def test_mods_price_sort_is_plain_price_without_arcane_maxed_priority(page):
    """«По цене» puts the pricier non-maxed mod first; arcane maxed-group stays as before."""
    from havvframe.core.models import PriceQuote

    page.set_tab("mods")
    page._controller.market = _Market(
        {"maxed": _quote("maxed", 10.0), "plain": _quote("plain", 100.0)}
    )
    page._all_rows = [
        {
            "id": "maxed",
            "key": "maxed:5",
            "ru_name": "Дешёвый максимальный",
            "slug": "maxed",
            "count": 1,
            "rank": 5,
            "ranks": {5: 1},
            "ranks_known": True,
            "is_maxed": True,
            "max_rank": 5,
            "total_count": 1,
            "all_ranks": {5: 1},
            "tags": ["rare"],
        },
        {
            "id": "plain",
            "key": "plain:0",
            "ru_name": "Дорогой нулевой",
            "slug": "plain",
            "count": 1,
            "rank": 0,
            "ranks": {0: 1},
            "ranks_known": True,
            "is_maxed": False,
            "max_rank": 5,
            "total_count": 1,
            "all_ranks": {0: 1},
            "tags": ["rare"],
        },
    ]
    page._sort_box.setCurrentIndex(page._sort_box.findData("price"))
    assert [r["key"] for r in page._rows] == ["plain:0", "maxed:5"]

    # Arcanes keep the whole maxed group first even when its price is lower.
    page.set_tab("arcanes")
    page._controller.market = _Market(
        {
            "arc": PriceQuote(
                item_id="arc",
                available=True,
                arcane=True,
                max_rank=5,
                rank0_unit=100.0,
                max_unit=10.0,
                unit_price=100.0,
                platinum=100,
                per_trade=1,
            )
        }
    )
    page._all_rows = [
        {
            "id": "arc",
            "ru_name": "Аркан",
            "slug": "arc",
            "count": 2,
            "ranks": {5: 1, 0: 1},
            "rank": 5,
            "max_rank": 5,
        }
    ]
    page._rebuild()
    assert page._sort == "price"
    assert [r["key"] for r in page._rows] == ["arc:5", "arc:0"]
    assert [page._cell_price(r) for r in page._rows] == [10.0, 100.0]


def test_mod_price_refresh_single_rank_bucket_enables_sale(page):
    page.set_tab("mods")
    page._controller.market = _Market()  # no quote yet: the row starts unsellable
    page._controller.market_account_status = lambda: {
        "available": True,
        "logged_in": True,
        "name": "Tenno",
        "verified": True,
        "orders": 0,
    }
    page._controller.my_sell_orders_for = lambda item_id: []
    page._controller.my_sell_orders = lambda: []
    refreshes: list[list[str]] = []
    calls: list[list[dict]] = []
    page._controller.market_refresh_prices = lambda ids: refreshes.append(list(ids))
    page._controller.market_batch_sell = lambda items: calls.append(items)
    page._all_rows = [
        {
            "id": "mod1",
            "key": "mod1:3",
            "ru_name": "Мод",
            "slug": "mod1",
            "count": 1,
            "rank": 3,
            "ranks": {3: 1},
            "ranks_known": True,
            "is_maxed": False,
            "max_rank": 5,
            "total_count": 1,
            "all_ranks": {3: 1},
            "tags": ["rare"],
        }
    ]
    page._rebuild()
    page._on_item_clicked(page._all_rows[0])
    page._on_sell_selected()
    dlg = page._batch_dialog
    assert dlg is not None
    try:
        assert dlg._price_known == set()
        assert dlg._btn_sell.isEnabled() is False
        dlg._btn_refresh.click()
        assert refreshes == [["mod1"]]
        # Mod quote is item-level (arcane=False); refresh must still use its plain unit.
        dlg._on_price_updated("mod1", _quote("mod1", 55.0))
        assert dlg._price_known == {"mod1:3"}
        assert [s.value() for _it, s, _l in dlg._spins] == [55]
        assert all(s.isEnabled() for _it, s, _l in dlg._spins)
        assert dlg._price_ok == 1 and dlg._price_fail == 0
        assert dlg._btn_sell.isEnabled() is True
        dlg._btn_sell.click()
        assert len(calls) == 1
        assert calls[0] == [
            {
                "item_id": "mod1",
                "name": "Мод",
                "platinum": 55,
                "quantity": 1,
                "visible": True,
                "key": "mod1:3",
                "rank": 3,
                "per_trade": 1,
            }
        ]
    finally:
        dlg.close()
        page._batch_dialog = None


def test_mod_price_refresh_batch_rank_buckets_enables_sale(page):
    page.set_tab("mods")
    page._controller.market = _Market()
    page._controller.market_account_status = lambda: {
        "available": True,
        "logged_in": True,
        "name": "Tenno",
        "verified": True,
        "orders": 0,
    }
    page._controller.my_sell_orders_for = lambda item_id: []
    page._controller.my_sell_orders = lambda: []
    refreshes: list[list[str]] = []
    calls: list[list[dict]] = []
    page._controller.market_refresh_prices = lambda ids: refreshes.append(list(ids))
    page._controller.market_batch_sell = lambda items: calls.append(items)
    page._all_rows = [
        {
            "id": "mod1",
            "key": "mod1:5",
            "ru_name": "Мод",
            "slug": "mod1",
            "count": 1,
            "rank": 5,
            "ranks": {5: 1},
            "ranks_known": True,
            "is_maxed": True,
            "max_rank": 5,
            "total_count": 3,
            "all_ranks": {5: 1, 0: 2},
            "tags": ["rare"],
        },
        {
            "id": "mod1",
            "key": "mod1:0",
            "ru_name": "Мод",
            "slug": "mod1",
            "count": 2,
            "rank": 0,
            "ranks": {0: 2},
            "ranks_known": True,
            "is_maxed": False,
            "max_rank": 5,
            "total_count": 3,
            "all_ranks": {5: 1, 0: 2},
            "tags": ["rare"],
        },
    ]
    page._rebuild()
    for row in page._all_rows:
        page._on_item_clicked(row)
    page._on_sell_selected()
    dlg = page._batch_dialog
    assert dlg is not None
    try:
        assert dlg._price_known == set()
        dlg._btn_refresh.click()
        assert refreshes == [["mod1"]]
        dlg._on_price_updated("mod1", _quote("mod1", 80.0))
        assert dlg._price_known == {"mod1:5", "mod1:0"}
        assert [s.value() for _it, s, _l in dlg._spins] == [80, 80]
        assert all(s.isEnabled() for _it, s, _l in dlg._spins)
        assert dlg._price_ok == 1 and dlg._price_fail == 0
        assert dlg._btn_sell.isEnabled() is True
        dlg._btn_sell.click()
        assert len(calls) == 1
        assert calls[0] == [
            {
                "item_id": "mod1",
                "name": "Мод",
                "platinum": 80,
                "quantity": 1,
                "visible": True,
                "key": "mod1:5",
                "rank": 5,
                "per_trade": 1,
            },
            {
                "item_id": "mod1",
                "name": "Мод",
                "platinum": 80,
                "quantity": 2,
                "visible": True,
                "key": "mod1:0",
                "rank": 0,
                "per_trade": 1,
            },
        ]
    finally:
        dlg.close()
        page._batch_dialog = None
