"""Completeness guard: a partial inventory payload never replaces stored sections.

The real failure path was a JSON import with only ``MiscItems``: normalization produced
an empty equipment/mastery/pending section set, the service replaced every table with it
and LedgerX logged false minus-events.  A payload missing any canonical section is now
marked ``complete=False`` and rejected; a payload with all canonical keys (even when
empty) or an explicit ``complete=True``/``allow_empty=True`` remains legitimate.
"""
from __future__ import annotations

import pytest

from havvframe.core.catalog import Catalog
from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.normalizer import (
    FULL_INVENTORY_SECTIONS,
    InventoryFormatError,
    normalize_payload,
)
from havvframe.inventory.service import InventoryService

from .conftest import CATALOG_PATH

KUVA = "/Lotus/Types/Items/MiscItems/Kuva"
GYRE_ROOTS = (
    "/Lotus/Powersuits/Gyre/GyrePrime",
)

_STORED_TABLES = (
    "inventory_stacks",
    "inventory_equipment",
    "inventory_mastery",
    "inventory_pending",
    "inventory_pending_counts",
    "inventory_upgrades",
    "inventory_upgrade_levels",
)


def _full(**sections):
    raw = {section: [] for section in FULL_INVENTORY_SECTIONS}
    raw.update(sections)
    return raw


def _counts(db):
    return {
        table: db.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]
        for table in _STORED_TABLES
    }


@pytest.fixture()
def svc(tmp_path):
    db = Database(tmp_path / "inventory-completeness.sqlite", catalog_path=CATALOG_PATH)
    try:
        yield db, InventoryService(db, Catalog(db))
    finally:
        db.close()


def test_partial_payload_cannot_replace_an_inventory_with_data(svc, real_payload):
    db, service = svc
    service.apply_raw_payload(real_payload, "alecaframe")
    before = service.summary()
    counts = _counts(db)
    partial = {"MiscItems": [{"ItemType": KUVA, "ItemCount": 1}]}
    with pytest.raises(InventoryFormatError) as excinfo:
        service.apply_raw_payload(partial, "import")
    assert "incomplete" in str(excinfo.value)
    assert service.summary() == before
    assert _counts(db) == counts
    # the normal failure path: the cached snapshot and LedgerX-visible data stay intact
    assert service.load_snapshot().stacks[KUVA] == 1250
    assert "/Lotus/" not in str(excinfo.value)  # schema names only, no payload contents


def test_payload_missing_one_canonical_section_is_partial(svc, real_payload):
    db, service = svc
    service.apply_raw_payload(real_payload, "alecaframe")
    before = service.summary()
    counts = _counts(db)
    broken = dict(real_payload)
    broken.pop("Suits")
    assert normalize_payload(broken, "import")[0].complete is False
    with pytest.raises(InventoryFormatError):
        service.apply_raw_payload(broken, "import")
    assert service.summary() == before
    assert _counts(db) == counts


def test_partial_payload_is_rejected_even_on_an_empty_inventory(svc):
    db, service = svc
    with pytest.raises(InventoryFormatError):
        service.apply_raw_payload({"MiscItems": [{"ItemType": KUVA, "ItemCount": 5}]}, "import")
    assert _counts(db) == {table: 0 for table in _STORED_TABLES}
    assert service.load_snapshot(refresh=True).is_empty() is True


def test_complete_payload_replaces_every_section(svc):
    db, service = svc
    service.apply_raw_payload(
        _full(MiscItems=[{"ItemType": KUVA, "ItemCount": 5}], Suits=[{"ItemType": GYRE_ROOTS[0]}]),
        "test",
    )
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_equipment")["n"] == 1
    # a small payload that still carries every canonical key is a legitimate full snapshot:
    # the sections it leaves empty are truly empty, not missing.
    snap = service.apply_raw_payload(
        _full(MiscItems=[{"ItemType": KUVA, "ItemCount": 9}]), "test"
    )
    assert snap.complete is True
    assert snap.stacks == {KUVA: 9}
    assert db.query_one("SELECT COUNT(*) AS n FROM inventory_equipment")["n"] == 0
    assert db.query_one("SELECT item_count FROM inventory_stacks WHERE game_ref = ?", (KUVA,))[
        "item_count"
    ] == 9


def test_explicit_complete_flag_allows_a_legacy_small_payload(svc):
    db, service = svc
    service.apply_raw_payload(
        _full(MiscItems=[{"ItemType": KUVA, "ItemCount": 5}]), "test"
    )
    snap = service.apply_raw_payload(
        {"MiscItems": [{"ItemType": KUVA, "ItemCount": 7}]}, "test", complete=True
    )
    assert snap.complete is True
    assert snap.stacks == {KUVA: 7}
    assert db.query_one("SELECT item_count FROM inventory_stacks WHERE game_ref = ?", (KUVA,))[
        "item_count"
    ] == 7


def test_full_empty_snapshots_of_a_legitimate_source_still_work(svc, real_payload):
    db, service = svc
    service.apply_raw_payload(real_payload, "alecaframe")
    # All canonical keys present, every list empty → a legitimate full empty snapshot;
    # it must be accepted WITHOUT allow_empty (the gate passes complete snapshots).
    empty = service.apply_raw_payload(_full(), "import")
    assert empty.complete is True and empty.is_empty()
    assert _counts(db) == {table: 0 for table in _STORED_TABLES}
    assert service.summary()["loaded"] is False
    # legacy explicit empty payload (no canonical keys at all) keeps working with the flag
    service.apply_raw_payload(real_payload, "alecaframe")
    assert _counts(db)["inventory_stacks"] > 0
    empty2 = service.apply_raw_payload({}, "import", allow_empty=True)
    assert empty2.complete is True and empty2.is_empty()
    assert service.summary()["loaded"] is False
    # empty-but-incomplete shapes are still rejected without the flag and change nothing
    service.apply_raw_payload(real_payload, "alecaframe")
    before = service.summary()
    for bad in ({}, {"Suits": []}, {"MiscItems": []}):
        with pytest.raises(InventoryFormatError):
            service.apply_raw_payload(bad, "import")
        assert service.summary() == before
    # and a complete payload after the empty snapshot is accepted again
    again = service.apply_raw_payload(
        _full(MiscItems=[{"ItemType": KUVA, "ItemCount": 3}]), "test"
    )
    assert again.stacks == {KUVA: 3}


def test_full_empty_payload_is_accepted_on_a_fresh_service_without_flags(svc):
    db, service = svc
    snap = service.apply_raw_payload(_full(), "import")
    assert snap.complete is True and snap.is_empty()
    assert _counts(db) == {table: 0 for table in _STORED_TABLES}
    assert service.summary()["loaded"] is False


def test_normalizer_defaults_and_overrides_for_completeness(real_payload):
    complete, _raw = normalize_payload(
        _full(MiscItems=[{"ItemType": KUVA, "ItemCount": 1}]), "test", now=100
    )
    assert complete.complete is True
    partial, _raw = normalize_payload(
        {"MiscItems": [{"ItemType": KUVA, "ItemCount": 1}]}, "test", now=100
    )
    assert partial.complete is False
    real, _raw = normalize_payload(real_payload, "alecaframe", now=100)
    assert real.complete is True
    forced, _raw = normalize_payload(
        {"MiscItems": [{"ItemType": KUVA, "ItemCount": 1}]}, "test", now=100, complete=True
    )
    assert forced.complete is True
    forced_partial, _raw = normalize_payload(real_payload, "test", now=100, complete=False)
    assert forced_partial.complete is False
    # direct construction keeps the historical full-replace default
    assert InventorySnapshot().complete is True
