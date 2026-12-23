"""InventoryService archive roundtrip for per-order foundry and per-instance equipment detail."""
from __future__ import annotations

from havvframe.core.catalog import Catalog
from havvframe.core.db import Database
from havvframe.core.models import EquipmentInstance, PendingOrder
from havvframe.inventory.normalizer import FULL_INVENTORY_SECTIONS
from havvframe.inventory.service import InventoryService

from .conftest import CATALOG_PATH

BP_A = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeBlueprint"
SUIT = "/Lotus/Powersuits/Volt/VoltPrime"
GUN = "/Lotus/Weapons/Tenno/Rifle/TestRifle"
ING = "/Lotus/Types/Items/MiscItems/TestIngredient"


def _full(sections):
    raw = {section: [] for section in FULL_INVENTORY_SECTIONS}
    raw.update(sections)
    return raw


def test_archive_roundtrip_preserves_duplicate_and_missing_item_ids(tmp_path):
    db = Database(tmp_path / "inventory-detail.sqlite", catalog_path=CATALOG_PATH)
    try:
        raw = _full(
            {
                "MiscItems": [{"ItemType": ING, "ItemCount": 3}],
                "Suits": [
                    {"ItemType": SUIT, "ItemId": {"$oid": "frame-a"}, "XP": 900},
                    {"ItemType": SUIT},  # missing ItemId -> "__row"
                ],
                "LongGuns": [
                    {"ItemType": GUN, "ItemId": {"$oid": "same"}, "XP": 10},
                    {"ItemType": GUN, "ItemId": {"$oid": "same"}, "XP": 20},
                ],
                "PendingRecipes": [
                    {"ItemType": BP_A, "CompletionDate": 100},
                    {"ItemType": BP_A, "CompletionDate": 200},
                    {"ItemType": BP_A, "ItemId": {"$oid": "job-real"}, "CompletionDate": 300},
                    {"ItemType": BP_A, "ItemId": {"$oid": "job-real"}, "CompletionDate": 400},
                ],
            }
        )
        service = InventoryService(db, Catalog(db))
        applied = service.apply_raw_payload(raw, "test")
        assert len(applied.pending_orders) == 4
        assert len({order.job_id for order in applied.pending_orders}) == 4
        assert applied.pending_counts == {BP_A: 4}
        assert set(applied.equipment_instances) == {
            EquipmentInstance(SUIT, "frame-a", "Suits", 900),
            EquipmentInstance(SUIT, "__row", "Suits", 0),
            EquipmentInstance(GUN, "same", "LongGuns", 10),
            EquipmentInstance(GUN, "same#1", "LongGuns", 20),
        }
        # A fresh service (app restart) reads the same per-order/per-instance detail
        # back from the archive.
        loaded = InventoryService(db, Catalog(db)).load_snapshot()
        assert loaded.pending_orders == applied.pending_orders
        assert loaded.equipment_instances == applied.equipment_instances
        assert loaded.pending == applied.pending
        assert loaded.pending_counts == applied.pending_counts
        assert loaded.equipment == applied.equipment
        assert loaded.stacks == applied.stacks
        # The legacy pending table still loses multiplicity (PK per blueprint), while
        # the new detail table keeps every row.
        assert db.query_one("SELECT COUNT(*) AS n FROM inventory_pending")["n"] == 1
        assert db.query_one("SELECT COUNT(*) AS n FROM inventory_pending_orders")["n"] == 4
    finally:
        db.close()


def test_reapply_replaces_detail_rows_and_legacy_archive_keeps_aggregates(tmp_path):
    db = Database(tmp_path / "inventory-detail-reapply.sqlite", catalog_path=CATALOG_PATH)
    try:
        service = InventoryService(db, Catalog(db))
        raw = _full(
            {
                "Suits": [{"ItemType": SUIT, "ItemId": "old", "XP": 1}],
                "PendingRecipes": [
                    {"ItemType": BP_A, "ItemId": "old-job", "CompletionDate": 100}
                ],
            }
        )
        service.apply_raw_payload(raw, "test")
        raw2 = _full(
            {
                "Suits": [{"ItemType": SUIT, "ItemId": "new", "XP": 2}],
                "PendingRecipes": [
                    {"ItemType": BP_A, "ItemId": "new-job", "CompletionDate": 500}
                ],
            }
        )
        applied2 = service.apply_raw_payload(raw2, "test")
        loaded = InventoryService(db, Catalog(db)).load_snapshot()
        assert loaded.equipment_instances == applied2.equipment_instances == (
            EquipmentInstance(SUIT, "new", "Suits", 2),
        )
        assert loaded.pending_orders == applied2.pending_orders == (
            PendingOrder(BP_A, "new-job", 500, "new-job", True),
        )
        assert db.query_one("SELECT COUNT(*) AS n FROM inventory_pending_orders")["n"] == 1

        # Simulate an archive written before the detail table had rows: aggregates
        # still load, per-order detail is simply empty.
        db.execute("DELETE FROM inventory_pending_orders")
        legacy = InventoryService(db, Catalog(db)).load_snapshot()
        assert legacy.pending == {BP_A: 500}
        assert legacy.pending_counts == {BP_A: 1}
        assert legacy.pending_orders == ()
        assert legacy.equipment == {SUIT: 1}
        assert legacy.equipment_instances == (EquipmentInstance(SUIT, "new", "Suits", 2),)
    finally:
        db.close()
