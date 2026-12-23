"""Tests for havvframe.inventory.service.InventoryService (persist, reload, marks, summary)."""
from __future__ import annotations

import dataclasses
import json
import threading
import time
from pathlib import Path

import pytest

from havvframe.core.catalog import Catalog
from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot, ItemMarks
from havvframe.inventory.normalizer import (
    FULL_INVENTORY_SECTIONS,
    InventoryFormatError,
    normalize_payload,
)
from havvframe.inventory.service import META_KEYS, InventoryService

from .conftest import CATALOG_PATH, FIXED_NOW, snapshot_fingerprint

KUVA_REF = "/Lotus/Types/Items/MiscItems/Kuva"
PRIME_BUCKS_REF = "/Lotus/Types/Items/MiscItems/PrimeBucks"
FORMA_BP_REF = "/Lotus/Types/Recipes/Components/FormaBlueprint"
GYRE_ROOT = "/Lotus/Powersuits/Gyre/GyrePrime"
IMMORTAL_ONE = "/Lotus/Upgrades/Mods/Immortal/ImmortalOneMod"


def _full(raw: dict) -> dict:
    """Mark a synthetic payload as a complete snapshot (all canonical sections present)."""
    for section in FULL_INVENTORY_SECTIONS:
        raw.setdefault(section, [])
    return raw


def make_small(kuva: int = 5) -> dict:
    """Small synthetic inventory: Kuva, Forma BP (recipe + pending), built+mastered Gyre, a mod."""
    return _full({
        "LastInventorySync": {"$oid": "sync-small"},
        "RegularCredits": 1000,
        "PremiumCredits": 20,
        "MiscItems": [
            {"ItemType": KUVA_REF, "ItemCount": kuva},
            {"ItemType": PRIME_BUCKS_REF, "ItemCount": 12},
            {"ItemType": "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze", "ItemCount": 2},
        ],
        "Recipes": [{"ItemType": FORMA_BP_REF, "ItemCount": 1}],
        "Suits": [{"ItemType": GYRE_ROOT, "ItemId": {"$oid": "x1"}, "XP": 900000}],
        "XPInfo": [{"ItemType": GYRE_ROOT, "XP": 900000}],
        "PendingRecipes": [
            {
                "ItemType": FORMA_BP_REF,
                "CompletionDate": {"$date": {"$numberLong": "1700000000000"}},
                "ItemId": {"$oid": "p1"},
            }
        ],
        "Upgrades": [{"ItemType": IMMORTAL_ONE}],
        "RawUpgrades": [{"ItemType": IMMORTAL_ONE, "ItemCount": 2}],
    })


@pytest.fixture()
def svc(tmp_path: Path):
    db = Database(tmp_path / "havvframe.sqlite", catalog_path=CATALOG_PATH)
    catalog = Catalog(db)
    service = InventoryService(db, catalog)
    yield db, catalog, service
    db.close()


# --------------------------------------------------------------------------- initial state
def test_initial_state_is_empty(svc):
    db, catalog, service = svc
    snap = service.load_snapshot()
    assert isinstance(snap, InventorySnapshot)
    assert snap.is_empty() is True
    assert snap.source == "db" and snap.fetched_at is None and snap.last_sync is None
    assert snap.unmapped == 0
    assert service.marks_for_item("gyre_prime_systems_blueprint") == ItemMarks()
    assert service.marks_for_item("no-such-item") == ItemMarks()
    summary = service.summary()
    assert summary["loaded"] is False
    assert summary["stacks"] == 0 and summary["equipment"] == 0 and summary["relic_count"] == 0
    assert summary["rewards"] == {
        "owned": 0,
        "in_foundry": 0,
        "set_complete": 0,
        "set_incomplete": 0,
        "set_almost": 0,
        "no_set": 0,
        "mastered": 0,
    }
    json.dumps(summary)  # JSON-serializable for logs/UI


# --------------------------------------------------------------------------- real payload
def test_apply_real_payload_persists_all_tables(svc, real_payload):
    db, catalog, service = svc
    # 0.3.5: the public fixture predates Endo parsing — inject FusionPoints (= Endo).
    real_payload = {**real_payload, "FusionPoints": 24444, "ActiveAvatarImageType": "/Lotus/Types/StoreItems/AvatarImages/Warframes/NokkoBabySecretGlyph"}
    applied = service.apply_raw_payload(real_payload, "alecaframe")
    assert applied.endo == 24444
    assert applied.avatar_id == "/Lotus/Types/StoreItems/AvatarImages/Warframes/NokkoBabySecretGlyph"
    assert applied.source == "alecaframe"
    assert isinstance(applied.fetched_at, int) and applied.fetched_at > 0
    assert len(applied.stacks) == 1026
    assert sum(applied.equipment.values()) == 111
    assert len(applied.mastery) == 168
    assert len(applied.pending) == 15
    assert len(applied.upgrades) == 761 and sum(applied.upgrades.values()) == 2948
    assert len(applied.relic_counts) == 149 and sum(applied.relic_counts.values()) == 914
    assert applied.unmapped > 0

    counts = {
        table: db.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]
        for table in ("inventory_stacks", "inventory_equipment", "inventory_mastery",
                      "inventory_pending", "inventory_upgrades", "inventory_meta")
    }
    assert counts["inventory_stacks"] == 1026
    assert counts["inventory_equipment"] == 111
    assert counts["inventory_mastery"] == 168
    assert counts["inventory_pending"] == 15
    assert counts["inventory_upgrades"] == 956  # 363 Upgrades + 593 RawUpgrades ref rows
    levels = {
        r["source"]: (int(r["n"]), int(r["s"]))
        for r in db.query(
            "SELECT source, COUNT(*) AS n, SUM(item_count) AS s FROM inventory_upgrade_levels GROUP BY source"
        )
    }
    assert sum(n for n, _s in levels.values()) > 900  # 0.3.14: per-level rows
    assert sum(s for _n, s in levels.values()) == sum(applied.upgrades.values())
    assert levels["Upgrades"][1] == 373  # every Upgrades instance counted once (fixture)
    assert counts["inventory_meta"] == 11  # ... + endo, mastery_xp, avatar_id, player_level

    meta = {r["key"]: r["value"] for r in db.query("SELECT key, value FROM inventory_meta")}
    assert set(meta) == set(META_KEYS)
    assert meta["source"] == "alecaframe"
    assert meta["last_sync"] == applied.last_sync
    assert meta["fetched_at"] == str(applied.fetched_at)
    assert int(meta["unmapped"]) == applied.unmapped
    if applied.credits is not None:
        assert int(meta["credits"]) == applied.credits
    if applied.platinum is not None:
        assert int(meta["platinum"]) == applied.platinum
    if applied.ducats is not None:
        assert int(meta["ducats"]) == applied.ducats
    if applied.player_level is not None:
        assert int(meta["player_level"]) == applied.player_level
    assert int(meta["endo"]) == 24444
    assert applied.mastery_xp == 622500  # fixture XPInfo only (no PlayerSkills)
    assert int(meta["mastery_xp"]) == applied.mastery_xp
    assert meta["avatar_id"] == applied.avatar_id

    # sections column and pending timestamps round-trip through the DB
    bronze = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"
    row = db.query_one("SELECT item_count, sections FROM inventory_stacks WHERE game_ref = ?", (bronze,))
    assert row == {"item_count": 21, "sections": "MiscItems"}
    forma_row = db.query_one("SELECT item_count, sections FROM inventory_stacks WHERE game_ref = ?", (FORMA_BP_REF,))
    assert forma_row == {"item_count": 9, "sections": "Recipes"}
    db_pending = {
        r["recipe_game_ref"]: int(r["completion_ms"] or 0)
        for r in db.query("SELECT recipe_game_ref, completion_ms FROM inventory_pending")
    }
    assert db_pending == applied.pending
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_pending WHERE completion_ms IS NULL")["n"] == 0
    db_upgrades = {
        r["game_ref"]: int(r["n"])
        for r in db.query("SELECT game_ref, SUM(item_count) AS n FROM inventory_upgrades GROUP BY game_ref")
    }
    assert db_upgrades == applied.upgrades
    db_equipment = {
        r["game_ref"]: int(r["n"])
        for r in db.query("SELECT game_ref, COUNT(*) AS n FROM inventory_equipment GROUP BY game_ref")
    }
    assert db_equipment == applied.equipment


def test_load_snapshot_roundtrips_from_database_in_fresh_service(svc, real_payload):
    db, catalog, service = svc
    applied = service.apply_raw_payload(real_payload, "alecaframe")
    assert snapshot_fingerprint(service.load_snapshot()) == snapshot_fingerprint(applied)

    fresh = InventoryService(db, catalog)
    loaded = fresh.load_snapshot()
    assert loaded.source == "db"
    assert snapshot_fingerprint(loaded) == snapshot_fingerprint(applied)
    assert loaded.unmapped == applied.unmapped
    assert loaded.last_sync == applied.last_sync
    assert loaded.fetched_at == applied.fetched_at
    assert loaded.credits == applied.credits
    assert loaded.platinum == applied.platinum
    assert loaded.ducats == applied.ducats

    # marks are identical whether they came from the just-applied or the reloaded snapshot
    for key in (
        "gyre_prime_systems_blueprint",
        "bronco_prime_receiver",
        "__special_forma_blueprint",
        "meso_y2_relic",
        "lohk",
        "orthos_prime_blade",
        "trinity_prime_neuroptics_blueprint",
    ):
        assert fresh.marks_for_item(key) == service.marks_for_item(key), key
    assert fresh.marks_for_item("gyre_prime_systems_blueprint").owned_count == 2
    assert fresh.marks_for_item("meso_y2_relic").owned_count == 22
    assert fresh.marks_for_item("__special_forma_blueprint").in_foundry is True

    # refresh=True re-reads the DB and yields the same content
    again = fresh.load_snapshot(refresh=True)
    assert snapshot_fingerprint(again) == snapshot_fingerprint(applied)


def test_marks_for_item_accepts_dict_id_slug_ref_and_unknown(svc, real_payload):
    db, catalog, service = svc
    service.apply_raw_payload(real_payload, "alecaframe")
    gyre = catalog.get_item_by_slug("gyre_prime_systems_blueprint")
    expected = service.marks_for_item(gyre)
    assert expected.owned_count == 2
    for key in (gyre["id"], gyre["slug"], gyre["game_ref"]):
        assert service.marks_for_item(key) == expected, key
    assert service.marks_for_item(gyre) == expected
    assert service.marks_for_item({"id": gyre["id"]}) == expected
    assert service.marks_for_item("__special_kuva").owned_count == 1250
    assert service.marks_for_item("meso_y2_relic").owned_count == 22
    for unknown in ("no-such-item", "", None, 42, {}):
        assert service.marks_for_item(unknown) == ItemMarks()


def test_summary_over_real_inventory(svc, real_payload, real_snapshot):
    db, catalog, service = svc
    service.apply_raw_payload(real_payload, "alecaframe")
    summary = service.summary()
    assert summary["loaded"] is True
    assert summary["source"] == "alecaframe"
    assert summary["last_sync"] == real_snapshot.last_sync
    assert summary["fetched_at"] is not None
    assert summary["stacks"] == 1026
    assert summary["equipment"] == 111
    assert summary["mastery"] == 168
    assert summary["pending"] == 15
    assert summary["upgrades"] == 2948
    assert summary["relic_kinds"] == 149 and summary["relic_count"] == 914
    assert summary["unmapped"] == real_snapshot.unmapped
    assert summary["credits"] == real_snapshot.credits
    assert summary["platinum"] == real_snapshot.platinum
    assert summary["ducats"] == real_snapshot.ducats
    assert summary["rewards"] == {
        "owned": 66,
        "in_foundry": 7,
        "set_complete": 65,
        "set_incomplete": 532,
        "set_almost": 8,
        "no_set": 13,
        "mastered": 68,
    }
    assert json.loads(json.dumps(summary)) == summary
    # no payload content leaks into the status dict
    blob = json.dumps(summary, ensure_ascii=False)
    assert "/Lotus/" not in blob and "LastInventorySync" not in blob


# --------------------------------------------------------------------------- replace / errors
def test_small_payload_marks_and_summary(svc):
    db, catalog, service = svc
    snap = service.apply_raw_payload(make_small(kuva=5), "import")
    assert snap.source == "import"
    assert len(snap.stacks) == 4 and sum(snap.equipment.values()) == 1
    assert snap.relic_counts == {"/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze": 2}
    assert snap.credits == 1000 and snap.platinum == 20 and snap.ducats == 12
    assert snap.unmapped == 1  # only PrimeBucks is unknown to the catalog; everything else is known

    assert service.marks_for_item("__special_kuva").owned_count == 5
    forma = service.marks_for_item("__special_forma_blueprint")
    # The only blueprint copy is crafting -> not owned, still «В кузнице».
    assert forma.owned is False and forma.owned_count == 0
    assert forma.owned_label == ""
    assert forma.in_foundry is True
    gyre = service.marks_for_item("gyre_prime_systems_blueprint")
    assert gyre.mastered is True and gyre.set_complete is True
    assert gyre.set_label == "Сет собран (предмет в инвентаре)"
    assert service.marks_for_item("meso_y2_relic").owned_count == 2
    assert service.marks_for_item("lohk").owned_count == 3

    summary = service.summary()
    assert summary["loaded"] is True and summary["stacks"] == 4
    assert summary["pending"] == 1 and summary["relic_count"] == 2 and summary["upgrades"] == 3
    assert summary["rewards"] == {
        "owned": 2,            # Kuva, Lohk (the only Forma BP is in the foundry)
        "in_foundry": 1,       # Forma BP
        "set_complete": 4,     # all four Gyre Prime parts (set root is built)
        "set_incomplete": 601,
        "set_almost": 0,
        "no_set": 13,
        "mastered": 4,         # the four Gyre Prime reward parts share the mastered root
    }
    assert json.loads(json.dumps(summary)) == summary


def test_reapply_replaces_previous_state_and_keeps_price_cache(svc, real_payload):
    db, catalog, service = svc
    gyre = catalog.get_item_by_slug("gyre_prime_systems_blueprint")
    db.execute(
        "INSERT OR REPLACE INTO price_cache (item_id, platform, crossplay, min_price, per_trade, min_price_unit, fetched_at, source) "
        "VALUES (?, '', 0, ?, 1, ?, ?, 'top')",
        (gyre["id"], 2, 2.0, 1_700_000_000),
    )
    db.execute(
        "INSERT INTO price_history (item_id, fetched_at, min_price, per_trade, min_price_unit, source) VALUES (?, ?, ?, ?, ?, ?)",
        (gyre["id"], 1_700_000_000, 2, 1, 2.0, "top"),
    )
    service.apply_raw_payload(real_payload, "alecaframe")
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_stacks")["n"] == 1026

    small = service.apply_raw_payload(make_small(kuva=7), "test")
    assert snapshot_fingerprint(service.load_snapshot()) == snapshot_fingerprint(small)
    # old inventory rows are gone (full replace, no accumulation)
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_stacks")["n"] == 4
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_equipment")["n"] == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_pending")["n"] == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_upgrades")["n"] == 2
    assert db.query_one("SELECT item_count FROM inventory_stacks WHERE game_ref = ?", (FORMA_BP_REF,))["item_count"] == 1
    assert service.marks_for_item("gyre_prime_systems_blueprint").owned_count == 0  # was 2 in the real snapshot
    assert service.marks_for_item("__special_kuva").owned_count == 7
    assert service.summary()["stacks"] == 4

    # runtime price tables are untouched by inventory writes
    assert db.query_one("SELECT COUNT(*) AS n FROM price_cache")["n"] == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM price_history")["n"] == 1
    assert db.query_one("SELECT min_price FROM price_cache WHERE item_id = ?", (gyre["id"],))["min_price"] == 2


@pytest.mark.parametrize("bad", [{}, [], None, 42, "", "garbage", {"InventoryJson": "{bad"}, {"Suits": []}])
def test_invalid_or_empty_payload_does_not_wipe_existing_state(svc, real_payload, bad):
    db, catalog, service = svc
    service.apply_raw_payload(real_payload, "alecaframe")
    before = service.summary()
    with pytest.raises(InventoryFormatError):
        service.apply_raw_payload(bad, "test")
    assert service.summary() == before
    assert service.marks_for_item("__special_kuva").owned_count == 1250
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_stacks")["n"] == 1026
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_meta")["n"] == 9  # + mastery_xp


def test_allow_empty_deliberately_stores_empty_snapshot(svc, real_payload):
    db, catalog, service = svc
    service.apply_raw_payload(real_payload, "alecaframe")
    empty = service.apply_raw_payload({}, "test", allow_empty=True)
    assert empty.is_empty() is True and empty.source == "test"
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_stacks")["n"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_equipment")["n"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_upgrades")["n"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_meta")["n"] == 3  # fetched_at, source, unmapped
    assert service.summary()["loaded"] is False
    assert service.marks_for_item("__special_kuva") == ItemMarks()
    # and a valid payload can be applied again afterwards
    snap = service.apply_raw_payload(make_small(), "test")
    assert snap.stacks and service.marks_for_item("__special_kuva").owned_count == 5


def test_apply_accepts_json_text_and_inventoryjson_envelope(svc, real_payload):
    db, catalog, service = svc
    a = service.apply_raw_payload(json.dumps(real_payload), "import")
    b = service.apply_raw_payload({"InventoryJson": json.dumps(real_payload, ensure_ascii=False), "MissionRewards": []}, "import")
    c = service.apply_raw_payload({"InventoryJson": real_payload}, "json-file")
    # fetched_at is stamped from the wall clock (may differ across a second boundary)
    fp = lambda s: snapshot_fingerprint(dataclasses.replace(s, fetched_at=FIXED_NOW))  # noqa: E731
    assert fp(a) == fp(b) == fp(c)
    assert c.source == "json-file"
    assert service.marks_for_item("gyre_prime_systems_blueprint").owned_count == 2
    assert service.marks_for_item("meso_y2_relic").owned_count == 22


def test_in_memory_snapshot_cache_refreshes_after_apply(svc):
    db, catalog, service = svc
    service.apply_raw_payload(make_small(kuva=5), "test")
    assert service.marks_for_item("__special_kuva").owned_count == 5
    service.apply_raw_payload(make_small(kuva=9), "test")
    assert service.marks_for_item("__special_kuva").owned_count == 9
    assert service.summary()["rewards"]["owned"] == 2
    # direct DB edits are picked up by an explicit refresh
    db.execute("UPDATE inventory_stacks SET item_count = 11 WHERE game_ref = ?", (KUVA_REF,))
    assert service.marks_for_item("__special_kuva").owned_count == 9  # cached snapshot
    refreshed = service.load_snapshot(refresh=True)
    assert refreshed.stacks[KUVA_REF] == 11
    assert service.marks_for_item("__special_kuva").owned_count == 11


def test_service_without_explicit_catalog_creates_its_own(tmp_path: Path):
    db = Database(tmp_path / "svc.sqlite", catalog_path=CATALOG_PATH)
    try:
        service = InventoryService(db)
        service.apply_raw_payload(make_small(), "test")
        assert service.marks_for_item("__special_kuva").owned_count == 5
        assert service.summary()["rewards"]["set_complete"] == 4
    finally:
        db.close()


def test_concurrent_readers_never_see_partial_state(svc):
    db, catalog, service = svc
    errors: list[BaseException] = []
    seen_counts: set[int] = set()
    started = threading.Event()

    def writer() -> None:
        try:
            for i in range(16):
                service.apply_raw_payload(make_small(kuva=5 if i % 2 == 0 else 7), "test")
                started.set()
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    thread = threading.Thread(target=writer, name="inventory-writer", daemon=True)
    thread.start()
    deadline = time.time() + 10
    while thread.is_alive() and time.time() < deadline:
        try:
            count = service.marks_for_item("__special_kuva").owned_count
            seen_counts.add(count)
            summary = service.summary()
            assert summary["loaded"] is True
            assert summary["stacks"] == 4
            assert summary["pending"] == 1
            assert summary["relic_count"] == 2
            assert summary["rewards"]["owned"] == 2
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)
            break
    thread.join(10)
    assert not thread.is_alive()
    assert errors == []
    assert seen_counts <= {5, 7}
    assert service.marks_for_item("__special_kuva").owned_count in (5, 7)

    # state is consistent after the dust settles: DB == cached snapshot
    fresh = InventoryService(db, catalog)
    assert snapshot_fingerprint(fresh.load_snapshot()) == snapshot_fingerprint(service.load_snapshot())
    assert fresh.summary()["rewards"] == service.summary()["rewards"]


def test_snapshot_fixture_and_db_agree_on_counts(svc, real_payload, real_snapshot):
    db, catalog, service = svc
    applied = service.apply_raw_payload(real_payload, "alecaframe")
    # the fixture-based snapshot pins fetched_at=FIXED_NOW; the service stamps "now"
    assert snapshot_fingerprint(dataclasses.replace(applied, fetched_at=FIXED_NOW)) == snapshot_fingerprint(real_snapshot)
    loaded = service.load_snapshot(refresh=True)
    assert snapshot_fingerprint(loaded) == snapshot_fingerprint(applied)
    assert loaded.fetched_at == applied.fetched_at
    assert len(loaded.pending) == 15


def test_fusion_points_become_endo_and_roundtrip(svc):
    """0.3.5: AlecaFrame's FusionPoints is Endo (the profile popover shows it)."""
    db, catalog, service = svc
    payload = make_small()
    payload["FusionPoints"] = 24444
    payload["ActiveAvatarImageType"] = "/Lotus/Types/StoreItems/AvatarImages/Warframes/NokkoBabySecretGlyph"
    snap = service.apply_raw_payload(payload, "test")
    assert snap.endo == 24444
    assert snap.avatar_id and snap.avatar_id.endswith("NokkoBabySecretGlyph")
    assert service.summary()["endo"] == 24444
    meta = {r["key"]: r["value"] for r in db.query("SELECT key, value FROM inventory_meta")}
    assert meta["endo"] == "24444"
    # a fresh service (app restart) loads endo from inventory_meta
    fresh = InventoryService(db, catalog)
    assert fresh.load_snapshot().endo == 24444
    assert fresh.summary()["endo"] == 24444
    assert fresh.summary()["avatar_id"] == snap.avatar_id


def test_upgrade_levels_store_fingerprint_ranks(svc):
    """0.3.14: UpgradeFingerprint lvl -> inventory_upgrade_levels (arcane rank)."""
    db, _catalog, service = svc
    arc = "/Lotus/Upgrades/CosmeticEnhancers/Offensive/MeleeDamageOnCrit"
    payload = _full({
        "Suits": [],
        "Upgrades": [
            {"ItemType": arc, "UpgradeFingerprint": '{"lvl":5}'},
            {"ItemType": arc, "UpgradeFingerprint": '{"lvl":2}'},
            {"ItemType": arc},
        ],
        "RawUpgrades": [{"ItemType": arc, "ItemCount": 3}],
    })
    service.apply_raw_payload(payload, "test")
    ranked = {
        int(r["level"]): int(r["item_count"])
        for r in db.query(
            "SELECT level, item_count FROM inventory_upgrade_levels WHERE source = 'Upgrades'"
        )
    }
    assert ranked == {5: 1, 2: 1, 0: 1}
    raw = db.query(
        "SELECT level, item_count FROM inventory_upgrade_levels WHERE source = 'RawUpgrades'"
    )
    assert [(int(r["level"]), int(r["item_count"])) for r in raw] == [(0, 3)]


def test_full_raw_snapshot_clears_stale_upgrade_levels(svc):
    """A new (or empty) AlecaFrame snapshot must not leave old per-rank rows behind."""
    from havvframe.core.db import INVENTORY_TABLES

    assert "inventory_upgrade_levels" in INVENTORY_TABLES
    db, _catalog, service = svc
    arc = "/Lotus/Upgrades/CosmeticEnhancers/Offensive/MeleeDamageOnCrit"
    service.apply_raw_payload(
        _full({
            "Suits": [],
            "Upgrades": [
                {"ItemType": arc, "UpgradeFingerprint": '{"lvl":5}'},
                {"ItemType": arc, "UpgradeFingerprint": '{"lvl":2}'},
            ],
            "RawUpgrades": [{"ItemType": arc, "ItemCount": 3}],
        }),
        "test",
    )
    assert {
        int(r["level"]): int(r["item_count"])
        for r in db.query(
            "SELECT level, item_count FROM inventory_upgrade_levels WHERE game_ref = ?",
            (arc,),
        )
    } == {5: 1, 2: 1, 0: 3}

    # A new full snapshot with no upgraded copies: old ranks are gone, not blended.
    service.apply_raw_payload(_full({"Suits": []}), "test")
    assert db.query("SELECT * FROM inventory_upgrade_levels") == []
    assert service.load_snapshot().upgrades == {}

    # ... and a subsequent snapshot can bring fresh ranks back normally.
    service.apply_raw_payload(
        _full({
            "Suits": [],
            "Upgrades": [{"ItemType": arc, "UpgradeFingerprint": '{"lvl":1}'}],
        }),
        "test",
    )
    assert {
        int(r["level"]): int(r["item_count"])
        for r in db.query(
            "SELECT level, item_count FROM inventory_upgrade_levels WHERE game_ref = ?",
            (arc,),
        )
    } == {1: 1}


def test_live_view_read_through_and_archive_restore(svc):
    """LedgerX view feeds snapshot/summary/marks without rewriting the archive."""
    _db, _catalog, service = svc
    service.apply_raw_payload(make_small(kuva=5), "alecaframe")
    archive = service.load_snapshot(refresh=True)
    assert archive.source == "db" and archive.stacks[KUVA_REF] == 5

    view = InventorySnapshot(source="ledgerx", stacks={KUVA_REF: 2})

    def provider():
        return view

    service.set_live_view(provider)
    assert service.load_snapshot().source == "ledgerx"
    assert service.load_snapshot().stacks[KUVA_REF] == 2
    assert service.summary()["source"] == "ledgerx"
    assert service.summary()["stacks"] == 1
    # Archive tables were not touched by installing / reading the live view.
    assert db_stacks(service, KUVA_REF) == 5

    # Switching back restores the AlecaFrame archive with refresh=True.
    service.set_live_view(None)
    restored = service.load_snapshot(refresh=True)
    assert restored.source == "db" and restored.stacks[KUVA_REF] == 5
    assert restored.upgrades.get(IMMORTAL_ONE) == 3


def db_stacks(service: InventoryService, ref: str) -> int:
    row = service.db.query_one(
        "SELECT item_count FROM inventory_stacks WHERE game_ref = ?", (ref,)
    )
    return int(row["item_count"]) if row else 0
