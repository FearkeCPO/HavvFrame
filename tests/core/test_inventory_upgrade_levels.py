"""Upgrade rank distribution: snapshot model, normalizer and archive roundtrip."""
from __future__ import annotations

import pytest

from havvframe.core.catalog import Catalog
from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.normalizer import FULL_INVENTORY_SECTIONS, normalize_payload
from havvframe.inventory.service import InventoryService

ARC = "/Lotus/Upgrades/CosmeticEnhancers/Offensive/MeleeDamageOnCrit"
MOD = "/Lotus/Upgrades/Mods/Immortal/ImmortalOneMod"


def _full(raw: dict) -> dict:
    for section in FULL_INVENTORY_SECTIONS:
        raw.setdefault(section, [])
    return raw


@pytest.fixture()
def svc(tmp_path, catalog_path):
    db = Database(tmp_path / "upgrade_ranks.sqlite", catalog_path=catalog_path)
    catalog = Catalog(db)
    service = InventoryService(db, catalog)
    yield db, catalog, service
    db.close()


def test_normalizer_fills_exact_upgrade_levels_and_old_snapshot_is_unknown():
    assert InventorySnapshot().upgrade_levels is None
    raw = _full(
        {
            "Upgrades": [
                {"ItemType": ARC, "UpgradeFingerprint": '{"lvl":5}'},
                {"ItemType": ARC, "UpgradeFingerprint": '{"lvl":2}'},
                {"ItemType": ARC},
                {"ItemType": ARC, "UpgradeFingerprint": "broken"},
                {"ItemType": MOD, "UpgradeFingerprint": {"lvl": 10}},
            ],
            "RawUpgrades": [{"ItemType": ARC, "ItemCount": 3}],
        }
    )
    snapshot, _raw = normalize_payload(raw, "test")
    assert snapshot.upgrades == {ARC: 7, MOD: 1}
    # RawUpgrades are rank 0; missing/broken fingerprint is treated as 0 (as before).
    assert snapshot.upgrade_levels == {ARC: {5: 1, 2: 1, 0: 5}, MOD: {10: 1}}


def test_normalizer_without_upgrades_has_empty_known_distribution():
    snapshot, _raw = normalize_payload(_full({"Suits": []}), "test")
    assert snapshot.upgrades == {}
    assert snapshot.upgrade_levels == {}


def test_archive_roundtrip_restores_upgrade_levels(svc):
    db, catalog, service = svc
    payload = _full(
        {
            "Suits": [],
            "Upgrades": [
                {"ItemType": ARC, "UpgradeFingerprint": '{"lvl":5}'},
                {"ItemType": ARC, "UpgradeFingerprint": '{"lvl":2}'},
                {"ItemType": ARC},
            ],
            "RawUpgrades": [{"ItemType": ARC, "ItemCount": 3}],
        }
    )
    applied = service.apply_raw_payload(payload, "test")
    assert applied.upgrade_levels == {ARC: {5: 1, 2: 1, 0: 4}}
    assert applied.upgrades == {ARC: 6}
    # The archive table keeps the old per-source rows unchanged.
    by_source = {
        r["source"]: int(r["n"])
        for r in db.query(
            "SELECT source, SUM(item_count) AS n FROM inventory_upgrade_levels "
            "WHERE game_ref = ? GROUP BY source",
            (ARC,),
        )
    }
    assert by_source == {"Upgrades": 3, "RawUpgrades": 3}

    loaded = service.load_snapshot(refresh=True)
    assert loaded.source == "db"
    assert loaded.upgrades == applied.upgrades
    assert loaded.upgrade_levels == applied.upgrade_levels
    fresh = InventoryService(db, catalog)
    assert fresh.load_snapshot(refresh=True).upgrade_levels == applied.upgrade_levels


def test_legacy_archive_without_level_rows_is_unknown_not_rank0(svc):
    """An aggregate-only archive (old DB / missing level table) must stay unknown."""
    db, catalog, service = svc
    payload = _full(
        {
            "Suits": [],
            "Upgrades": [
                {"ItemType": ARC, "UpgradeFingerprint": '{"lvl":5}'},
                {"ItemType": ARC, "UpgradeFingerprint": '{"lvl":2}'},
            ],
            "RawUpgrades": [{"ItemType": ARC, "ItemCount": 1}],
        }
    )
    service.apply_raw_payload(payload, "test")
    db.execute("DELETE FROM inventory_upgrade_levels")
    loaded = InventoryService(db, catalog).load_snapshot(refresh=True)
    assert loaded.upgrades == {ARC: 3}
    assert loaded.upgrade_levels == {}
    assert ARC not in (loaded.upgrade_levels or {})
    # A DB predating the table itself must also load (no crash, still unknown).
    db.execute("DROP TABLE inventory_upgrade_levels")
    loaded = InventoryService(db, catalog).load_snapshot(refresh=True)
    assert loaded.upgrades == {ARC: 3}
    assert loaded.upgrade_levels == {}


def test_marks_use_total_upgrade_count_not_rank_rows(svc):
    db, catalog, service = svc
    item = catalog.get_item_by_slug("creeping_bullseye")
    assert isinstance(item, dict) and item.get("game_ref")
    ref = str(item["game_ref"])
    payload = _full(
        {
            "Suits": [],
            "Upgrades": [
                {"ItemType": ref, "UpgradeFingerprint": '{"lvl":5}'},
                {"ItemType": ref, "UpgradeFingerprint": '{"lvl":0}'},
                {"ItemType": ref, "UpgradeFingerprint": '{"lvl":0}'},
            ],
        }
    )
    applied = service.apply_raw_payload(payload, "test")
    assert applied.upgrade_levels == {ref: {5: 1, 0: 2}}
    marks = service.marks_for_item(item["id"])
    assert marks.owned is True and marks.owned_count == 3
