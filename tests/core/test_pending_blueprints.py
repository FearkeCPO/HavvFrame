"""Regression: foundry-reserved blueprints are not available inventory.

``Recipes[].ItemCount`` stays the raw stack count (LedgerX relies on it), while
owned/available copies are ``max(raw stack - PendingRecipes rows, 0)``.  Every
foundry row reserves one copy regardless of its CompletionDate (a past date means
ready-to-claim, not claimed).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from havvframe.core.catalog import Catalog
from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import InventoryLedger
from havvframe.inventory.marks import compute_marks
from havvframe.inventory.normalizer import FULL_INVENTORY_SECTIONS, normalize_payload
from havvframe.inventory.service import InventoryService
from havvframe.ui.data import inventory_rows

from .conftest import CATALOG_PATH

EMBER_BP = "/Lotus/Types/Recipes/WarframeRecipes/EmberPrimeBlueprint"
MIRAGE_BP = "/Lotus/Types/Recipes/WarframeRecipes/MiragePrimeBlueprint"
CHROMA_BP = "/Lotus/Types/Recipes/WarframeRecipes/ChromaPrimeBlueprint"
CHROMA_SYSTEMS_BP = "/Lotus/Types/Recipes/WarframeRecipes/ChromaPrimeSystemsBlueprint"
KUVA_REF = "/Lotus/Types/Items/MiscItems/Kuva"
PAST_MS = 1_000_000_000_000  # 2001: CompletionDate long in the past = ready to claim
FUTURE_MS = 4_000_000_000_000  # far future


def _full(raw: dict) -> dict:
    """Complete a synthetic payload with the canonical sections it does not mention."""
    for section in FULL_INVENTORY_SECTIONS:
        raw.setdefault(section, [])
    return raw


def _payload(recipes=None, pending=(), *, misc=None):
    raw = {
        "Recipes": [
            {"ItemType": ref, "ItemCount": int(count)}
            for ref, count in (recipes or {}).items()
        ],
        "PendingRecipes": [
            {
                "ItemType": ref,
                "CompletionDate": {"$date": {"$numberLong": str(int(ms))}},
                "ItemId": {"$oid": f"pending-{i}"},
            }
            for i, (ref, ms) in enumerate(pending)
        ],
    }
    if misc:
        raw["MiscItems"] = [
            {"ItemType": ref, "ItemCount": int(count)} for ref, count in misc.items()
        ]
    return _full(raw)


@pytest.fixture
def inv(tmp_path: Path):
    db = Database(tmp_path / "pending.sqlite", catalog_path=CATALOG_PATH)
    catalog = Catalog(db)
    service = InventoryService(db, catalog)
    yield db, catalog, service
    db.close()


@pytest.mark.parametrize(
    "slug,ref", [
        ("ember_prime_blueprint", EMBER_BP),
        ("mirage_prime_blueprint", MIRAGE_BP),
        ("chroma_prime_blueprint", CHROMA_BP),
    ]
)
def test_pending_main_blueprints_are_in_foundry_not_owned(catalog: Catalog, slug, ref):
    # All three are pending, Ember with a long-past CompletionDate (ready to claim).
    raw = _payload(
        {EMBER_BP: 1, MIRAGE_BP: 1, CHROMA_BP: 1},
        [(EMBER_BP, PAST_MS), (MIRAGE_BP, FUTURE_MS), (CHROMA_BP, FUTURE_MS)],
    )
    snap, _raw = normalize_payload(raw, "test", catalog=catalog)
    assert snap.stacks[ref] == 1  # raw contract is preserved
    assert snap.pending_counts[ref] == 1
    assert snap.available_count(ref) == 0

    m = compute_marks(catalog.get_item_by_slug(slug), snap, catalog)
    assert m.owned is False and m.owned_count == 0
    assert m.owned_label == ""
    assert m.in_foundry is True and m.foundry_label == "В кузнице"
    assert "В кузнице" in m.summary_lines


def test_component_blueprint_pending_is_not_owned(catalog: Catalog):
    snap, _raw = normalize_payload(
        _payload({CHROMA_SYSTEMS_BP: 1}, [(CHROMA_SYSTEMS_BP, PAST_MS)]), "test"
    )
    assert snap.available_count(CHROMA_SYSTEMS_BP) == 0
    m = compute_marks(catalog.get_item_by_slug("chroma_prime_systems_blueprint"), snap, catalog)
    assert m.owned is False and m.owned_count == 0
    assert m.in_foundry is True and m.foundry_label == "В кузнице"


def test_spare_copy_stays_owned_and_in_foundry(catalog: Catalog):
    snap, _raw = normalize_payload(
        _payload({MIRAGE_BP: 2}, [(MIRAGE_BP, FUTURE_MS)]), "test"
    )
    assert snap.stacks[MIRAGE_BP] == 2
    assert snap.available_count(MIRAGE_BP) == 1
    m = compute_marks(catalog.get_item_by_slug("mirage_prime_blueprint"), snap, catalog)
    assert m.owned is True and m.owned_count == 1
    assert m.owned_label == "Уже есть: 1 шт. (чертёж)"
    assert m.in_foundry is True
    assert m.summary_lines[:2] == ["Уже есть: 1 шт. (чертёж)", "В кузнице"]

    # An old serialized snapshot (no pending_counts) still reserves one per pending key.
    legacy = InventorySnapshot(stacks={MIRAGE_BP: 2}, pending={MIRAGE_BP: FUTURE_MS})
    assert legacy.available_count(MIRAGE_BP) == 1
    m2 = compute_marks(catalog.get_item_by_slug("mirage_prime_blueprint"), legacy, catalog)
    assert m2.owned is True and m2.owned_count == 1 and m2.in_foundry is True

def test_two_pending_rows_of_one_ref_reserve_two_copies(catalog: Catalog):
    snap, _raw = normalize_payload(
        _payload(
            {MIRAGE_BP: 2},
            [(MIRAGE_BP, PAST_MS), (MIRAGE_BP, FUTURE_MS)],
        ),
        "test",
    )
    assert snap.pending == {MIRAGE_BP: FUTURE_MS}  # LedgerX map keeps one key/completion
    assert snap.pending_counts == {MIRAGE_BP: 2}
    assert snap.stacks[MIRAGE_BP] == 2
    assert snap.available_count(MIRAGE_BP) == 0
    m = compute_marks(catalog.get_item_by_slug("mirage_prime_blueprint"), snap, catalog)
    assert m.owned is False and m.owned_count == 0 and m.in_foundry is True

    spare, _raw = normalize_payload(
        _payload(
            {MIRAGE_BP: 3},
            [(MIRAGE_BP, PAST_MS), (MIRAGE_BP, PAST_MS)],
        ),
        "test",
    )
    assert spare.pending_counts == {MIRAGE_BP: 2}
    assert spare.available_count(MIRAGE_BP) == 1
    m2 = compute_marks(catalog.get_item_by_slug("mirage_prime_blueprint"), spare, catalog)
    assert m2.owned is True and m2.owned_count == 1 and m2.in_foundry is True


def test_pending_without_stack_is_zero_and_unrelated_stack_is_untouched(catalog: Catalog):
    # Mirage BP is pending but has no stack row at all; Kuva is an unrelated stack.
    raw = _payload(
        {CHROMA_BP: 1},
        [(MIRAGE_BP, PAST_MS)],
        misc={KUVA_REF: 5},
    )
    snap, _raw = normalize_payload(raw, "test", catalog=catalog)
    assert MIRAGE_BP not in snap.stacks
    assert snap.available_count(MIRAGE_BP) == 0  # never negative, no invented stack
    assert snap.available_count(KUVA_REF) == 5
    assert snap.available_count(CHROMA_BP) == 1  # stack without pending stays owned

    mirage = compute_marks(catalog.get_item_by_slug("mirage_prime_blueprint"), snap, catalog)
    assert mirage.owned is False and mirage.owned_count == 0 and mirage.in_foundry is True
    chroma = compute_marks(catalog.get_item_by_slug("chroma_prime_blueprint"), snap, catalog)
    assert chroma.owned is True and chroma.owned_count == 1 and chroma.in_foundry is False
    kuva = compute_marks("__special_kuva", snap, catalog)
    assert kuva.owned is True and kuva.owned_count == 5


def test_service_persists_pending_counts_and_roundtrips_availability(inv):
    db, catalog, service = inv
    snap = service.apply_raw_payload(
        _payload(
            {EMBER_BP: 1, MIRAGE_BP: 3, CHROMA_BP: 1},
            [(EMBER_BP, PAST_MS), (MIRAGE_BP, PAST_MS), (MIRAGE_BP, FUTURE_MS)],
        ),
        "test",
    )
    assert snap.stacks == {EMBER_BP: 1, MIRAGE_BP: 3, CHROMA_BP: 1}
    assert snap.pending_counts == {EMBER_BP: 1, MIRAGE_BP: 2}
    assert snap.available_count(EMBER_BP) == 0
    assert snap.available_count(MIRAGE_BP) == 1
    assert snap.available_count(CHROMA_BP) == 1

    stored = {
        r["recipe_game_ref"]: int(r["item_count"])
        for r in db.query("SELECT recipe_game_ref, item_count FROM inventory_pending_counts")
    }
    assert stored == {EMBER_BP: 1, MIRAGE_BP: 2}
    # Raw stacks were not rewritten to the available quantities.
    assert db.query_one(
        "SELECT item_count FROM inventory_stacks WHERE game_ref = ?", (MIRAGE_BP,)
    )["item_count"] == 3

    fresh = InventoryService(db, catalog)
    loaded = fresh.load_snapshot()
    assert loaded.stacks == snap.stacks
    assert loaded.pending_counts == snap.pending_counts
    assert loaded.available_count(MIRAGE_BP) == 1
    assert loaded.available_count(EMBER_BP) == 0
    mirage = fresh.marks_for_item("mirage_prime_blueprint")
    ember = fresh.marks_for_item("ember_prime_blueprint")
    assert mirage.owned is True and mirage.owned_count == 1 and mirage.in_foundry is True
    assert ember.owned is False and ember.owned_count == 0 and ember.in_foundry is True

    # inventory_rows shows available copies, hides pending-only, keeps spare rows.
    rows = {r["slug"]: r["count"] for r in inventory_rows(db, "prime")}
    assert rows.get("mirage_prime_blueprint") == 1
    assert "ember_prime_blueprint" not in rows
    assert rows.get("chroma_prime_blueprint") == 1

    # A new payload replaces the counts: claiming/removing pending makes copies available.
    updated = service.apply_raw_payload(
        _payload({EMBER_BP: 1, MIRAGE_BP: 3, CHROMA_BP: 1}, [(MIRAGE_BP, FUTURE_MS)]),
        "test",
    )
    assert updated.available_count(EMBER_BP) == 1
    assert updated.available_count(MIRAGE_BP) == 2
    assert InventoryService(db, catalog).load_snapshot().pending_counts == {MIRAGE_BP: 1}


def test_legacy_db_without_counts_is_recalculated_and_backfilled(tmp_path: Path):
    path = tmp_path / "legacy.sqlite"
    db = Database(path, catalog_path=CATALOG_PATH)
    catalog = Catalog(db)
    try:
        # Simulate a DB written before inventory_pending_counts existed.
        db.execute("DROP TABLE inventory_pending_counts")
        db.executemany(
            "INSERT INTO inventory_stacks (game_ref, item_count, sections, updated_at) "
            "VALUES (?, ?, 'Recipes', 1)",
            [(EMBER_BP, 1), (MIRAGE_BP, 2)],
        )
        db.executemany(
            "INSERT INTO inventory_pending "
            "(recipe_game_ref, instance_id, completion_ms, updated_at) VALUES (?, ?, ?, 1)",
            [(EMBER_BP, "e1", PAST_MS), (MIRAGE_BP, "m1", PAST_MS)],
        )
        snap = InventoryService(db, catalog).load_snapshot()
        assert snap.stacks == {EMBER_BP: 1, MIRAGE_BP: 2}
        assert snap.pending_counts == {EMBER_BP: 1, MIRAGE_BP: 1}
        assert snap.available_count(EMBER_BP) == 0
        assert snap.available_count(MIRAGE_BP) == 1
        rows = {r["slug"]: r["count"] for r in inventory_rows(db, "prime")}
        assert rows.get("mirage_prime_blueprint") == 1
        assert "ember_prime_blueprint" not in rows
    finally:
        db.close()

    # Next start creates the table and backfills one reserved copy per old pending ref.
    db2 = Database(path, catalog_path=CATALOG_PATH)
    try:
        counts = {
            r["recipe_game_ref"]: int(r["item_count"])
            for r in db2.query("SELECT recipe_game_ref, item_count FROM inventory_pending_counts")
        }
        assert counts == {EMBER_BP: 1, MIRAGE_BP: 1}
        assert db2.ensure_catalog() is True  # idempotent
        assert {
            r["recipe_game_ref"]: int(r["item_count"])
            for r in db2.query("SELECT recipe_game_ref, item_count FROM inventory_pending_counts")
        } == counts
        loaded = InventoryService(db2, Catalog(db2)).load_snapshot()
        assert loaded.available_count(EMBER_BP) == 0
        assert loaded.available_count(MIRAGE_BP) == 1
    finally:
        db2.close()


def test_ledger_keeps_raw_stacks_while_marks_use_available(inv):
    db, catalog, service = inv
    snap = service.apply_raw_payload(
        _payload(
            {EMBER_BP: 1, MIRAGE_BP: 2},
            [(EMBER_BP, PAST_MS), (MIRAGE_BP, FUTURE_MS)],
        ),
        "test",
    )
    ledger = InventoryLedger(db)
    ledger.apply_snapshot(snap)
    state = ledger.state()
    assert state["stack"][EMBER_BP] == 1  # LedgerX diffs raw counts
    assert state["stack"][MIRAGE_BP] == 2
    assert set(state["pending"]) == {EMBER_BP, MIRAGE_BP}

    view = ledger.to_snapshot()
    assert view.stacks[EMBER_BP] == 1 and view.stacks[MIRAGE_BP] == 2
    assert view.available_count(EMBER_BP) == 0
    assert view.available_count(MIRAGE_BP) == 1
    mirage = compute_marks(catalog.get_item_by_slug("mirage_prime_blueprint"), view, catalog)
    ember = compute_marks(catalog.get_item_by_slug("ember_prime_blueprint"), view, catalog)
    assert mirage.owned is True and mirage.owned_count == 1 and mirage.in_foundry is True
    assert ember.owned is False and ember.owned_count == 0 and ember.in_foundry is True


def test_ledger_roundtrips_pending_multiplicity(inv):
    db, catalog, _service = inv
    ledger = InventoryLedger(db)
    snap = InventorySnapshot(
        stacks={MIRAGE_BP: 3},
        pending={MIRAGE_BP: FUTURE_MS},
        pending_counts={MIRAGE_BP: 2},
    )
    ledger.apply_snapshot(snap)
    assert ledger.state()["pending_count"] == {MIRAGE_BP: 2}
    view = ledger.to_snapshot()
    # Both the raw LedgerX stack contract and the multiplicity survive the roundtrip.
    assert view.stacks[MIRAGE_BP] == 3
    assert view.pending == {MIRAGE_BP: FUTURE_MS}
    assert view.pending_counts == {MIRAGE_BP: 2}
    assert view.available_count(MIRAGE_BP) == 1
    m = compute_marks(catalog.get_item_by_slug("mirage_prime_blueprint"), view, catalog)
    assert m.owned is True and m.owned_count == 1 and m.in_foundry is True

    # Two foundry rows over one raw copy: nothing is available, never negative.
    snap2 = InventorySnapshot(
        stacks={EMBER_BP: 1},
        pending={EMBER_BP: PAST_MS},
        pending_counts={EMBER_BP: 2},
    )
    ledger.apply_snapshot(snap2)
    view2 = ledger.to_snapshot()
    assert view2.stacks[EMBER_BP] == 1
    assert view2.pending_counts == {EMBER_BP: 2}
    assert view2.available_count(EMBER_BP) == 0
    m2 = compute_marks(catalog.get_item_by_slug("ember_prime_blueprint"), view2, catalog)
    assert m2.owned is False and m2.owned_count == 0 and m2.in_foundry is True


def test_ledger_roundtrips_pending_with_unknown_completion(inv):
    db, catalog, _service = inv
    # No CompletionDate -> normalizer stores completion_ms 0, but the row is pending.
    raw = _full({
        "Recipes": [{"ItemType": EMBER_BP, "ItemCount": 1}],
        "PendingRecipes": [{"ItemType": EMBER_BP}],
    })
    snap, _raw = normalize_payload(raw, "test", catalog=catalog)
    assert snap.pending == {EMBER_BP: 0} and snap.pending_counts == {EMBER_BP: 1}
    snap.stacks[KUVA_REF] = 0  # zero stacks are still not stored in the ledger

    ledger = InventoryLedger(db)
    ledger.apply_snapshot(snap)
    state = ledger.state()
    assert state["pending"] == {EMBER_BP: 0}
    assert state["pending_count"] == {EMBER_BP: 1}
    assert state["stack"] == {EMBER_BP: 1}
    view = ledger.to_snapshot()
    assert view.stacks[EMBER_BP] == 1
    assert view.pending == {EMBER_BP: 0}
    assert view.pending_counts == {EMBER_BP: 1}
    assert view.available_count(EMBER_BP) == 0
    m = compute_marks(catalog.get_item_by_slug("ember_prime_blueprint"), view, catalog)
    assert m.owned is False and m.owned_count == 0
    assert m.in_foundry is True and m.foundry_label == "В кузнице"
