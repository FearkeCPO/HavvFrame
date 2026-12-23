"""Regression: pending blueprints are hidden from Inventory and cannot be sold."""
from __future__ import annotations

import pytest

from havvframe.core.catalog import Catalog
from havvframe.core.db import Database
from havvframe.inventory.normalizer import FULL_INVENTORY_SECTIONS
from havvframe.inventory.service import InventoryService
from havvframe.ui.data import inventory_rows

EMBER_BP = "/Lotus/Types/Recipes/WarframeRecipes/EmberPrimeBlueprint"
MIRAGE_BP = "/Lotus/Types/Recipes/WarframeRecipes/MiragePrimeBlueprint"
CHROMA_BP = "/Lotus/Types/Recipes/WarframeRecipes/ChromaPrimeBlueprint"


def _payload(recipes, pending):
    raw = {
        "Recipes": [
            {"ItemType": ref, "ItemCount": int(count)} for ref, count in recipes.items()
        ],
        "PendingRecipes": [
            {
                "ItemType": ref,
                "CompletionDate": {"$date": {"$numberLong": "1000000000000"}},
                "ItemId": {"$oid": f"pending-{i}"},
            }
            for i, ref in enumerate(pending)
        ],
    }
    for section in FULL_INVENTORY_SECTIONS:
        raw.setdefault(section, [])
    return raw


@pytest.fixture
def populated_db(temp_data_dir):
    db = Database()
    catalog = Catalog(db)
    service = InventoryService(db, catalog)
    service.apply_raw_payload(
        _payload(
            {EMBER_BP: 1, MIRAGE_BP: 2, CHROMA_BP: 1},
            [EMBER_BP, MIRAGE_BP],
        ),
        "test",
    )
    yield db, catalog
    db.close()


def test_inventory_rows_hide_pending_only_and_show_available_spare(populated_db):
    db, _catalog = populated_db
    rows = {r["slug"]: r["count"] for r in inventory_rows(db, "prime")}
    assert "ember_prime_blueprint" not in rows  # raw 1 minus pending 1 == 0
    assert rows["mirage_prime_blueprint"] == 1  # raw 2 minus pending 1
    assert rows["chroma_prime_blueprint"] == 1  # stack without pending stays visible


def test_inventory_page_does_not_select_pending_only_and_sells_only_available(
    qapp, fake_controller, populated_db, monkeypatch
):
    from havvframe.ui import batch_sell_dialog as bsd
    from havvframe.ui.pages_inventory import InventoryPage

    db, catalog = populated_db
    ember = catalog.get_item_by_slug("ember_prime_blueprint")
    mirage = catalog.get_item_by_slug("mirage_prime_blueprint")
    ctrl = fake_controller
    ctrl.db = db
    ctrl.market = None
    ctrl.market_account_status = lambda: {"logged_in": True}
    page = InventoryPage(ctrl)
    try:
        rows = {r["slug"]: r for r in page._all_rows}
        assert ember["slug"] not in rows
        assert rows[mirage["slug"]]["count"] == 1

        # A stale zero-count row (pending-only / expired availability) cannot be selected.
        ember_row = {"id": ember["id"], "slug": ember["slug"], "ru_name": ember["ru_name"],
                     "game_ref": ember["game_ref"], "category": ember["category"],
                     "count": 0}
        page._on_item_clicked(ember_row)
        assert ember["id"] not in page._selected
        # Even if the selection set was pre-filled, a zero-count row is not sellable.
        page._all_rows.append(ember_row)
        page._selected.add(ember["id"])
        assert page._selected_rows() == []

        page._selected.clear()
        page._on_item_clicked(rows[mirage["slug"]])
        assert mirage["id"] in page._selected

        captured: dict = {}

        class _FakeBatchDialog:
            def __init__(self, controller, items, **kwargs):
                captured["items"] = items
                captured["kwargs"] = kwargs

            def show(self):
                pass

            def raise_(self):
                pass

            def activateWindow(self):
                pass

        monkeypatch.setattr(bsd, "BatchSellDialog", _FakeBatchDialog)
        page._on_sell_selected()
        assert [(it["item_id"], it["count"]) for it in captured["items"]] == [
            (mirage["id"], 1)
        ]
    finally:
        page._timer.stop()
        page._resize_timer.stop()
        page._ratio_timer.stop()
        page.hide()
        page.deleteLater()
        qapp.processEvents()
