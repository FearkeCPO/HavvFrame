"""LedgerX per-order foundry jobs: snapshot sync, reads, completion edit, atomic claims."""
from __future__ import annotations

import sqlite3

import pytest

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot, PendingOrder
from havvframe.core.recipes import load_recipes
from havvframe.inventory.ledger import (
    FOUNDRY_JOB_SOURCE,
    FoundryJobError,
    FoundryJobValidationError,
    InventoryLedger,
)

BP_A = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeBlueprint"
BP_B = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeChassisBlueprint"
BP_MOD = "/Lotus/Types/Recipes/Mods/TestCraftedModBlueprint"
PRODUCT_A = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeComponent"
PRODUCT_MOD = "/Lotus/Upgrades/Mods/Test/CraftedMod"
ING = "/Lotus/Types/Items/MiscItems/TestIngredient"

# Real shipped recipes: built warframe / built weapon (equip), modular amp part and
# chassis component (stack).
BP_VOLT = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeBlueprint"
PRODUCT_VOLT = "/Lotus/Powersuits/Volt/VoltPrime"
BP_VOLT_CHASSIS = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeChassisBlueprint"
PRODUCT_VOLT_CHASSIS = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeChassisComponent"
BP_ACCELTRA = "/Lotus/Types/Recipes/Weapons/AcceltraPrimeBlueprint"
PRODUCT_ACCELTRA = "/Lotus/Weapons/Tenno/LongGuns/PrimeAcceltra/PrimeAcceltraWeapon"
BP_AMP_PART = (
    "/Lotus/Weapons/Corpus/OperatorAmplifiers/Set1/Barrel/CorpAmpSet1BarrelPartABlueprint"
)
PRODUCT_AMP_PART = (
    "/Lotus/Weapons/Corpus/OperatorAmplifiers/Set1/Barrel/CorpAmpSet1BarrelPartA"
)
# Real /Lotus/Upgrades/ products: Focus lens and Skin are stored in stack sections
# (MiscItems / FlavourItems), only the arcane is an actual upgrade-section item.
BP_LENS = "/Lotus/Types/Recipes/Lens/AttackLensGreaterBlueprint"
PRODUCT_LENS = "/Lotus/Upgrades/Focus/AttackLensGreater"
BP_SKIN = "/Lotus/Types/Recipes/Helmets/NovaAltHelmetBlueprint"
PRODUCT_SKIN = "/Lotus/Upgrades/Skins/AntiMatter/AntiAltHelmet"
BP_ARCANE = "/Lotus/Types/Recipes/SolarisRecipes/Arcanes/EyeInTheSkyBlueprint"
PRODUCT_ARCANE = "/Lotus/Upgrades/CosmeticEnhancers/Offensive/EyeInTheSky"

RECIPES = {
    BP_A: {"result": PRODUCT_A, "num": 1, "ingredients": [ING]},
    BP_B: {"result": PRODUCT_A, "num": 1, "ingredients": []},
    BP_MOD: {"result": PRODUCT_MOD, "num": 1, "ingredients": []},
}


@pytest.fixture()
def env(tmp_path, catalog_path):
    db = Database(tmp_path / "ledger-foundry-jobs.sqlite", catalog_path=catalog_path)
    clock = {"now": 5000.0}
    try:
        yield db, InventoryLedger(db, clock=lambda: clock["now"]), clock
    finally:
        db.close()


def _order(job_id, blueprint=BP_A, completion=0, *, item_id="", known=True):
    return PendingOrder(blueprint, job_id, completion, item_id, known)


def _snap(*, orders=None, pending=None, counts=None, stacks=None, upgrades=None, levels=None):
    snap = InventorySnapshot()
    snap.stacks = dict(stacks or {})
    snap.upgrades = dict(upgrades or {})
    snap.upgrade_levels = levels
    snap.pending = dict(pending or {})
    snap.pending_counts = dict(counts or {})
    if orders is not None:
        snap.pending_orders = tuple(orders)
    return snap


def _seed(led, *, orders, pending=None, counts=None, stacks=None, upgrades=None, levels=None,
          ts=10.0, source="seed"):
    snapshot = _snap(
        orders=orders, pending=pending, counts=counts, stacks=stacks,
        upgrades=upgrades, levels=levels,
    )
    return led.apply_snapshot(snapshot, source, ts=ts)


def _book(db, led):
    """Everything a claim / completion edit must leave unchanged on failure."""
    return {
        "state": db.query("SELECT section, ref, qty FROM ledger_state ORDER BY section, ref"),
        "ranks": db.query("SELECT ref, rank, qty FROM ledger_upgrade_ranks ORDER BY ref, rank"),
        "events": db.query("SELECT * FROM ledger_events ORDER BY id"),
        "jobs": db.query("SELECT * FROM ledger_foundry_jobs ORDER BY job_id"),
        "meta": led._meta(),
        "revision": led._revision(),
    }


def _raise_after(db, monkeypatch, prefix):
    real = db.execute

    def broken(sql, params=()):
        written = real(sql, params)
        if sql.lstrip().startswith(prefix):
            raise sqlite3.OperationalError("simulated I/O error")
        return written

    monkeypatch.setattr(db, "execute", broken)


# --------------------------------------------------------------------------- schema / migration
def test_job_table_schema_index_and_idempotent_reinit(env):
    db, led, _clock = env
    columns = {row["name"] for row in db.query("PRAGMA table_info(ledger_foundry_jobs)")}
    assert columns == {
        "job_id", "blueprint_ref", "item_id", "item_id_known", "completion_ms",
        "status", "started_at", "claimed_at", "claimed_event_id", "claim_dedupe",
        "closed_at", "source", "updated_at",
    }
    indexes = {row["name"] for row in db.query("PRAGMA index_list(ledger_foundry_jobs)")}
    assert "ledger_foundry_jobs_blueprint" in indexes
    _seed(led, orders=(_order("job-1"),), pending={BP_A: 0}, counts={BP_A: 1})
    before = _book(db, led)
    again = InventoryLedger(db, clock=lambda: 5000.0)
    assert _book(db, again) == before
    assert [job["job_id"] for job in again.foundry_jobs()] == ["job-1"]


def test_legacy_db_gets_the_job_table_without_losing_ledger_state(tmp_path, catalog_path):
    db = Database(tmp_path / "legacy-jobs.sqlite", catalog_path=catalog_path)
    try:
        led = InventoryLedger(db)
        led.apply_snapshot(_snap(stacks={ING: 3}), "seed", ts=10.0)
        db.execute("DROP TABLE ledger_foundry_jobs")
        assert db.query_one(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='ledger_foundry_jobs'"
        ) is None
        migrated = InventoryLedger(db)
        assert migrated.state()["stack"][ING] == 3
        assert migrated.foundry_jobs() == []
        _seed(
            migrated, orders=(_order("job-1"),), pending={BP_A: 0}, counts={BP_A: 1},
            stacks={ING: 3}, ts=20.0,
        )
        assert [job["job_id"] for job in migrated.foundry_jobs()] == ["job-1"]
    finally:
        db.close()


# --------------------------------------------------------------------------- apply_snapshot sync
def test_apply_snapshot_inserts_pending_jobs_with_metadata(env):
    db, led, clock = env
    clock["now"] = 10.0
    snap = _snap(
        orders=(
            _order("job-1", completion=70_000_000, item_id="item-1"),
            _order("job-2", BP_B, known=False),
        ),
        pending={BP_A: 70_000_000, BP_B: 0},
        counts={BP_A: 1, BP_B: 1},
    )
    led.apply_snapshot(snap, "alecaframe", ts=10.0)
    jobs = {job["job_id"]: job for job in led.foundry_jobs()}
    assert set(jobs) == {"job-1", "job-2"}
    one = jobs["job-1"]
    assert one["blueprint_ref"] == BP_A
    assert one["item_id"] == "item-1" and one["item_id_known"] is True
    assert one["completion_ms"] == 70_000_000 and one["status"] == "pending"
    assert one["started_at"] == 10.0 and one["updated_at"] == 10.0
    assert one["source"] == "alecaframe"
    assert one["claimed_at"] is None and one["claimed_event_id"] is None
    assert one["claim_dedupe"] is None and one["ready"] is False
    two = jobs["job-2"]
    assert two["item_id"] == "" and two["item_id_known"] is False
    assert two["completion_ms"] == 0 and two["ready"] is False
    # aggregates stay exactly the snapshot's values (never derived from jobs)
    assert led.state()["pending"] == {BP_A: 70_000_000, BP_B: 0}
    assert led.state()["pending_count"] == {BP_A: 1, BP_B: 1}


def test_foundry_job_ready_is_informational_and_claim_is_not_gated_by_clock(env):
    db, led, clock = env
    clock["now"] = 10.0
    _seed(
        led, orders=(_order("job-1", completion=7_000_000),),
        pending={BP_A: 7_000_000}, counts={BP_A: 1},
    )
    assert led.foundry_job("job-1")["ready"] is False
    clock["now"] = 7000.0
    assert led.foundry_job("job-1")["ready"] is True
    clock["now"] = 6999.999
    assert led.foundry_job("job-1")["ready"] is False
    clock["now"] = 10.0
    # not ready (completion is a week away) but the claim is still allowed
    result = led.claim_foundry_job("job-1", recipes=RECIPES, ts=11.0)
    assert result["created"] is True and result["claimed"] is True
    assert led.foundry_job("job-1")["ready"] is False  # claimed => never "ready"


def test_completion_zero_is_unknown_and_never_ready(env):
    db, led, clock = env
    clock["now"] = 10**9
    _seed(
        led, orders=(_order("job-1", completion=0),),
        pending={BP_A: 0}, counts={BP_A: 1},
    )
    clock["now"] = 10**12
    job = led.foundry_job("job-1")
    assert job["completion_ms"] == 0 and job["ready"] is False


def test_apply_snapshot_updates_a_pending_job_and_preserves_started_at(env):
    db, led, clock = env
    clock["now"] = 10.0
    _seed(
        led, orders=(_order("job-1", completion=100, item_id="item-a"),),
        pending={BP_A: 100}, counts={BP_A: 1},
    )
    clock["now"] = 20.0
    snap = _snap(
        orders=(_order("job-1", completion=250, item_id="item-b"),),
        pending={BP_A: 250}, counts={BP_A: 1}, stacks={ING: 5},
    )
    led.apply_snapshot(snap, "import", ts=20.0)
    job = led.foundry_job("job-1")
    assert job["status"] == "pending"
    assert job["completion_ms"] == 250 and job["updated_at"] == 20.0
    assert job["item_id"] == "item-b" and job["item_id_known"] is True
    assert job["started_at"] == 10.0 and job["source"] == "import"
    assert len(led.foundry_jobs()) == 1


def test_removed_pending_job_is_claimed_and_linked_to_inferred_craft_claim(env):
    db, led, clock = env
    clock["now"] = 10.0
    _seed(
        led,
        orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1},
        stacks={BP_A: 1, ING: 2, PRODUCT_A: 0},
    )
    clock["now"] = 20.0
    snap = _snap(orders=(), pending={}, counts={}, stacks={PRODUCT_A: 1, ING: 1})
    result = led.apply_snapshot(snap, "alecaframe", ts=20.0, recipes=RECIPES)
    assert result["first"] is False
    claims = db.query("SELECT * FROM ledger_events WHERE reason = 'craft_claim' ORDER BY id")
    assert len(claims) == 1
    claim = claims[0]
    assert claim["section"] == "stack" and claim["ref"] == PRODUCT_A
    assert claim["delta"] == 1 and claim["resolved"] == 1
    job = led.foundry_job("job-1")
    assert job["status"] == "claimed" and job["claimed_at"] == 20.0
    assert job["claimed_event_id"] == claim["id"] and job["claim_dedupe"] is None
    # No extra/double-counted events: blueprint + ingredient are plain snapshot diffs.
    events = db.query("SELECT ref, reason, resolved FROM ledger_events ORDER BY ref")
    assert events == sorted(
        [
            {"ref": PRODUCT_A, "reason": "craft_claim", "resolved": 1},
            {"ref": BP_A, "reason": "snapshot", "resolved": 0},
            {"ref": ING, "reason": "snapshot", "resolved": 0},
        ],
        key=lambda event: event["ref"],
    )
    assert BP_A not in led.state()["pending"]
    assert BP_A not in led.state()["pending_count"]


def test_removed_pending_job_without_product_diff_is_claimed_without_event_link(env):
    db, led, clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1}, stacks={ING: 3},
    )
    clock["now"] = 20.0
    led.apply_snapshot(
        _snap(orders=(), pending={}, counts={}, stacks={ING: 3}),
        "alecaframe", ts=20.0, recipes=RECIPES,
    )
    assert db.query("SELECT id FROM ledger_events") == []
    job = led.foundry_job("job-1")
    assert job["status"] == "claimed" and job["claimed_at"] == 20.0
    assert job["claimed_event_id"] is None
    assert led.state()["pending"] == {}


def test_same_blueprint_multi_order_partial_removal_then_manual_claim(env):
    db, led, clock = env
    _seed(
        led,
        orders=(_order("job-1", completion=100), _order("job-2", completion=200)),
        pending={BP_A: 999}, counts={BP_A: 2},
    )
    clock["now"] = 20.0
    # Still one job of the same blueprint: aggregate membership is unchanged, so the
    # existing inference emits no craft_claim event for the vanished order.
    led.apply_snapshot(
        _snap(
            orders=(_order("job-2", completion=200),),
            pending={BP_A: 0}, counts={BP_A: 1},
        ),
        "alecaframe", ts=20.0, recipes=RECIPES,
    )
    assert led.foundry_job("job-1")["status"] == "claimed"
    assert led.foundry_job("job-1")["claimed_event_id"] is None
    assert led.foundry_job("job-2")["status"] == "pending"
    assert db.query("SELECT id FROM ledger_events") == []
    assert led.state()["pending"] == {BP_A: 0}
    assert led.state()["pending_count"] == {BP_A: 1}
    # The remaining order is claimed per-order: count 1 -> both aggregate rows go.
    result = led.claim_foundry_job("job-2", recipes=RECIPES, ts=21.0)
    assert result["created"] is True and result["claimed"] is True
    assert led.state()["pending"] == {} and led.state()["pending_count"] == {}
    assert led.foundry_job("job-2")["status"] == "claimed"
    assert db.query_one(
        "SELECT COUNT(*) AS n FROM ledger_events WHERE reason = 'craft_claim'"
    )["n"] == 1


def test_claimed_job_reappearing_in_a_snapshot_is_reactivated_as_pending(env):
    db, led, clock = env
    clock["now"] = 10.0
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1},
    )
    first = led.claim_foundry_job("job-1", recipes=RECIPES, ts=11.0, dedupe="first")
    assert first["created"] is True
    old = led.foundry_job("job-1")
    assert old["status"] == "claimed" and old["claim_dedupe"] == "first"
    clock["now"] = 20.0
    snap = _snap(
        orders=(_order("job-1", completion=300, item_id="reopened"),),
        pending={BP_A: 300}, counts={BP_A: 1}, stacks={PRODUCT_A: 1},
    )
    result = led.apply_snapshot(snap, "alecaframe", ts=20.0)
    assert result["changed"] == 0
    job = led.foundry_job("job-1")
    assert job["status"] == "pending"
    assert job["started_at"] == 20.0 and job["updated_at"] == 20.0
    assert job["completion_ms"] == 300 and job["item_id"] == "reopened"
    assert job["claimed_at"] is None and job["claimed_event_id"] is None
    assert job["claim_dedupe"] is None
    # the old claim journal row is kept; nothing new was emitted by the sync
    assert db.query_one(
        "SELECT COUNT(*) AS n FROM ledger_events WHERE reason = 'craft_claim'"
    )["n"] == 1
    again = led.claim_foundry_job("job-1", recipes=RECIPES, ts=22.0, dedupe="second")
    assert again["created"] is True and again["job"]["claim_dedupe"] == "second"
    assert led.state()["stack"][PRODUCT_A] == 2
    assert db.query_one(
        "SELECT COUNT(*) AS n FROM ledger_events WHERE reason = 'craft_claim'"
    )["n"] == 2


def test_legacy_snapshot_syncs_changed_pending_jobs_to_the_aggregate(env):
    """A legacy snapshot (pending_orders=None) follows its changed aggregate:
    keep the oldest jobs up to the new count, close the excess (never claimed) and
    teach a single order the snapshot completion."""
    db, led, clock = env
    clock["now"] = 10.0
    _seed(
        led,
        orders=(
            _order("job-1", completion=100),
            _order("job-2", completion=150),
            _order("job-3", BP_B, completion=200),
        ),
        pending={BP_A: 150, BP_B: 200}, counts={BP_A: 2, BP_B: 1},
    )
    clock["now"] = 20.0
    legacy = _snap(pending={BP_A: 500, BP_B: 0}, counts={BP_A: 1, BP_B: 1})
    assert legacy.pending_orders is None
    result = led.apply_snapshot(legacy, "alecaframe", ts=20.0)
    assert result["changed"] == 0 and result["added"] == 0 and result["removed"] == 0
    assert db.query("SELECT id FROM ledger_events") == []
    jobs = {job["job_id"]: job for job in led.foundry_jobs()}
    assert jobs["job-1"]["status"] == "pending"
    assert jobs["job-1"]["completion_ms"] == 500 and jobs["job-1"]["updated_at"] == 20.0
    assert jobs["job-1"]["started_at"] == 10.0
    assert jobs["job-2"]["status"] == "closed"
    assert jobs["job-2"]["closed_at"] == 20.0
    assert jobs["job-2"]["claimed_at"] is None and jobs["job-2"]["claimed_event_id"] is None
    assert jobs["job-2"]["claim_dedupe"] is None
    assert jobs["job-3"]["status"] == "pending"
    assert jobs["job-3"]["completion_ms"] == 0 and jobs["job-3"]["updated_at"] == 20.0
    assert all(job["status"] != "claimed" for job in jobs.values())
    assert led.state()["pending"] == {BP_A: 500, BP_B: 0}
    assert led.state()["pending_count"] == {BP_A: 1, BP_B: 1}
    snapshot = led.to_snapshot()
    assert snapshot.pending_orders == (
        PendingOrder(BP_A, "job-1", 500, "job-1", True),
        PendingOrder(BP_B, "job-3", 0, "job-3", True),
    )
    # A second legacy snapshot that clears the aggregate closes every pending job
    # (still without claiming it or writing events).
    clock["now"] = 30.0
    led.apply_snapshot(_snap(pending={}, counts={}), "alecaframe", ts=30.0)
    jobs = {job["job_id"]: job for job in led.foundry_jobs()}
    assert jobs["job-1"]["status"] == "closed" and jobs["job-1"]["closed_at"] == 30.0
    assert jobs["job-3"]["status"] == "closed" and jobs["job-3"]["closed_at"] == 30.0
    assert jobs["job-2"]["status"] == "closed" and jobs["job-2"]["closed_at"] == 20.0
    assert db.query("SELECT id FROM ledger_events") == []
    assert led.state()["pending"] == {} and led.state()["pending_count"] == {}
    assert led.to_snapshot().pending_orders == ()
    before = _book(db, led)
    with pytest.raises(FoundryJobError) as excinfo:
        led.claim_foundry_job("job-1", recipes=RECIPES, ts=77.0)
    assert type(excinfo.value) is FoundryJobError
    assert _book(db, led) == before
    # The snapshot captured after the legacy sync roundtrips through apply_snapshot:
    # its two aggregate-backed orders are reactivated as pending, the excess stays closed.
    other = InventoryLedger(db, clock=lambda: 6000.0)
    applied = other.apply_snapshot(snapshot, "roundtrip", ts=6000.0)
    assert applied["changed"] == 0
    again = other.to_snapshot()
    assert again.pending_orders == snapshot.pending_orders
    assert again.pending == snapshot.pending and again.pending_counts == snapshot.pending_counts
    statuses = {job["job_id"]: job["status"] for job in other.foundry_jobs()}
    assert statuses == {"job-1": "pending", "job-2": "closed", "job-3": "pending"}


def test_legacy_snapshot_with_unchanged_pending_leaves_jobs_untouched(env):
    db, led, clock = env
    clock["now"] = 10.0
    _seed(
        led,
        orders=(_order("job-1", completion=100), _order("job-2", BP_B, completion=200)),
        pending={BP_A: 100, BP_B: 200}, counts={BP_A: 1, BP_B: 1},
    )
    jobs_before = db.query("SELECT * FROM ledger_foundry_jobs ORDER BY job_id")
    clock["now"] = 20.0
    legacy = _snap(pending={BP_A: 100, BP_B: 200}, counts={BP_A: 1, BP_B: 1}, stacks={ING: 5})
    led.apply_snapshot(legacy, "alecaframe", ts=20.0)
    assert db.query("SELECT * FROM ledger_foundry_jobs ORDER BY job_id") == jobs_before
    assert [job["job_id"] for job in led.foundry_jobs(status="pending")] == ["job-1", "job-2"]


def test_legacy_first_snapshot_never_inserts_jobs(env):
    db, led, clock = env
    _seed(led, orders=None, pending={BP_A: 100}, counts={BP_A: 1})
    assert led.foundry_jobs() == []
    assert led.state()["pending"] == {BP_A: 100}
    assert led.state()["pending_count"] == {BP_A: 1}


# --------------------------------------------------------------------------- snapshot validation
@pytest.mark.parametrize(
    "bad",
    [
        {"blueprint_ref": "", "job_id": "j"},
        {"blueprint_ref": 5, "job_id": "j"},
        {"blueprint_ref": BP_A, "job_id": ""},
        {"blueprint_ref": BP_A, "job_id": 7},
        {"blueprint_ref": BP_A, "job_id": "j", "completion_ms": -1},
        {"blueprint_ref": BP_A, "job_id": "j", "completion_ms": True},
        {"blueprint_ref": BP_A, "job_id": "j", "completion_ms": 1.5},
        {"blueprint_ref": BP_A, "job_id": "j", "completion_ms": 2**63},
        {"blueprint_ref": BP_A, "job_id": "j", "item_id_known": "yes"},
        {"blueprint_ref": BP_A, "job_id": "j", "item_id": 5},
        None,
    ],
)
def test_malformed_pending_order_rejects_the_whole_snapshot(env, bad):
    db, led, clock = env
    _seed(led, orders=(_order("job-ok"),), pending={BP_A: 0}, counts={BP_A: 1})
    before = _book(db, led)
    snap = _snap(
        orders=(bad,), pending={BP_A: 0}, counts={BP_A: 1}, stacks={ING: 9},
    )
    clock["now"] = 20.0
    with pytest.raises(FoundryJobValidationError):
        led.apply_snapshot(snap, "bad", ts=20.0)
    assert _book(db, led) == before


@pytest.mark.parametrize(
    "bad_orders",
    [
        "not-a-sequence",
        {"job_id": "j", "blueprint_ref": BP_A},
        42,
        (_order("dup"), _order("dup")),
    ],
)
def test_malformed_pending_orders_sequence_and_duplicate_job_ids_are_rejected(env, bad_orders):
    db, led, _clock = env
    _seed(led, orders=(_order("job-ok"),), pending={BP_A: 0}, counts={BP_A: 1})
    before = _book(db, led)
    snap = _snap(pending={BP_A: 0}, counts={BP_A: 1}, stacks={ING: 9})
    snap.pending_orders = bad_orders
    with pytest.raises(FoundryJobValidationError):
        led.apply_snapshot(snap, "bad", ts=20.0)
    assert _book(db, led) == before


# --------------------------------------------------------------------------- reads
def test_foundry_jobs_filters_and_unknown_reads(env):
    db, led, _clock = env
    _seed(
        led,
        orders=(
            _order("job-a", completion=100),
            _order("job-b", completion=0),
            _order("job-c", BP_B, completion=0),
        ),
        pending={BP_A: 100, BP_B: 0}, counts={BP_A: 2, BP_B: 1},
    )
    assert [job["job_id"] for job in led.foundry_jobs()] == ["job-a", "job-b", "job-c"]
    assert [job["job_id"] for job in led.foundry_jobs(blueprint_ref=BP_A)] == ["job-a", "job-b"]
    assert [
        job["job_id"] for job in led.foundry_jobs(status="pending", blueprint_ref=BP_B)
    ] == ["job-c"]
    assert led.foundry_jobs(status="claimed") == []
    assert led.foundry_job("missing") is None
    assert led.foundry_job("") is None and led.foundry_job(None) is None
    assert led.foundry_job("job-a")["blueprint_ref"] == BP_A
    led.claim_foundry_job("job-a", recipes=RECIPES, ts=20.0)
    assert [job["job_id"] for job in led.foundry_jobs(status="claimed")] == ["job-a"]
    assert [
        job["job_id"] for job in led.foundry_jobs(status="pending", blueprint_ref=BP_A)
    ] == ["job-b"]


# --------------------------------------------------------------------------- set_foundry_job_completion
def test_set_foundry_job_completion_updates_only_completion_and_bumps_revision(env):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1", completion=100, item_id="item-1"),),
        pending={BP_A: 100}, counts={BP_A: 1},
    )
    before_revision = led._revision()
    before_job = led.foundry_job("job-1")
    assert led.set_foundry_job_completion("job-1", 500, ts=30.0) is True
    assert led._revision() == before_revision + 1
    job = led.foundry_job("job-1")
    assert job["completion_ms"] == 500 and job["updated_at"] == 30.0
    for key in (
        "blueprint_ref", "item_id", "item_id_known", "status", "started_at",
        "claimed_at", "claimed_event_id", "claim_dedupe", "source",
    ):
        assert job[key] == before_job[key], key
    # the per-order edit never rewrites the aggregate pending timestamp
    assert led.state()["pending"][BP_A] == 100
    # same value: no-op, no revision bump, no updated_at change
    assert led.set_foundry_job_completion("job-1", 500, ts=40.0) is False
    assert led._revision() == before_revision + 1
    assert led.foundry_job("job-1")["updated_at"] == 30.0
    # 0 = unknown is a valid editable value
    assert led.set_foundry_job_completion("job-1", 0, ts=50.0) is True
    assert led.foundry_job("job-1")["completion_ms"] == 0
    assert led._revision() == before_revision + 2


@pytest.mark.parametrize("bad", [-1, True, 1.5, "5", None, 2**63])
def test_set_foundry_job_completion_validates_completion(env, bad):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1},
    )
    before = _book(db, led)
    with pytest.raises(FoundryJobValidationError):
        led.set_foundry_job_completion("job-1", bad, ts=30.0)
    assert _book(db, led) == before


def test_set_foundry_job_completion_rejects_unknown_and_claimed_jobs(env):
    db, led, _clock = env
    _seed(
        led,
        orders=(_order("job-1", completion=100), _order("job-2", completion=0)),
        pending={BP_A: 100}, counts={BP_A: 2},
    )
    before = _book(db, led)
    with pytest.raises(FoundryJobValidationError):
        led.set_foundry_job_completion("missing", 1, ts=30.0)
    with pytest.raises(FoundryJobValidationError):
        led.set_foundry_job_completion("", 1, ts=30.0)
    with pytest.raises(FoundryJobValidationError):
        led.set_foundry_job_completion("job-1", 1, ts="bad")
    assert _book(db, led) == before
    led.claim_foundry_job("job-1", recipes=RECIPES, ts=30.0)
    after_claim = _book(db, led)
    with pytest.raises(FoundryJobError) as excinfo:
        led.set_foundry_job_completion("job-1", 5, ts=31.0)
    assert type(excinfo.value) is FoundryJobError
    assert _book(db, led) == after_claim


def test_set_foundry_job_completion_rolls_back_on_a_fault(env, monkeypatch):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1},
    )
    before = _book(db, led)
    _raise_after(db, monkeypatch, "UPDATE ledger_foundry_jobs")
    with pytest.raises(sqlite3.OperationalError):
        led.set_foundry_job_completion("job-1", 999, ts=30.0)
    assert _book(db, led) == before


# --------------------------------------------------------------------------- claim_foundry_job: happy paths
def test_claim_count_one_removes_aggregate_adds_product_and_one_event(env):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1}, stacks={ING: 4},
    )
    before_revision = led._revision()
    result = led.claim_foundry_job("job-1", recipes=RECIPES, ts=55.0, dedupe="claim-1")
    assert result["created"] is True and result["claimed"] is True
    assert result["job_id"] == "job-1" and result["blueprint_ref"] == BP_A
    assert result["section"] == "stack" and result["ref"] == PRODUCT_A
    assert result["qty"] == 1 and result["ts"] == 55.0 and result["dedupe"] == "claim-1"
    assert result["revision"] == before_revision + 1 == led._revision()
    events = db.query("SELECT * FROM ledger_events ORDER BY id")
    assert len(events) == 1 and events[0]["id"] == result["event_id"]
    event = events[0]
    assert event["section"] == "stack" and event["ref"] == PRODUCT_A and event["delta"] == 1
    assert event["reason"] == "craft_claim" and event["source"] == FOUNDRY_JOB_SOURCE
    assert event["resolved"] == 1 and event["rank"] is None and event["ts"] == 55.0
    assert "job-1" in event["detail"]
    assert event["dedupe"] == "foundry_job:job-1:claim-1"
    job = led.foundry_job("job-1")
    assert job["status"] == "claimed" and job["claimed_at"] == 55.0
    assert job["claimed_event_id"] == result["event_id"] and job["claim_dedupe"] == "claim-1"
    assert job["ready"] is False
    state = led.state()
    assert BP_A not in state["pending"] and BP_A not in state["pending_count"]
    assert state["stack"] == {PRODUCT_A: 1, ING: 4}
    assert led.foundry_jobs(status="pending") == []


def test_claim_count_two_decrements_and_represents_unknown_completion(env):
    db, led, _clock = env
    _seed(
        led,
        orders=(_order("job-1", completion=777), _order("job-2", completion=0)),
        pending={BP_A: 777}, counts={BP_A: 2},
    )
    before_revision = led._revision()
    result = led.claim_foundry_job("job-1", recipes=RECIPES, ts=55.0)
    assert result["created"] is True and result["claimed"] is True
    assert result["dedupe"] is None and result["qty"] == 1
    assert led.state()["pending"] == {BP_A: 0}
    assert led.state()["pending_count"] == {BP_A: 1}
    assert led._revision() == before_revision + 1
    assert led.foundry_job("job-1")["status"] == "claimed"
    assert led.foundry_job("job-2")["status"] == "pending"
    # aggregate completion unknown, per-order completion of the remaining job intact
    assert led.foundry_job("job-2")["completion_ms"] == 0
    second = led.claim_foundry_job("job-2", recipes=RECIPES, ts=56.0)
    assert second["created"] is True
    assert led.state()["pending"] == {} and led.state()["pending_count"] == {}
    assert led.state()["stack"] == {PRODUCT_A: 2}
    events = db.query("SELECT id, delta, dedupe FROM ledger_events ORDER BY id")
    assert [(e["delta"], e["dedupe"]) for e in events] == [(1, None), (1, None)]
    assert second["event_id"] == events[1]["id"]
    assert led._revision() == before_revision + 2


def test_claim_upgrade_product_adds_rank_zero_and_keeps_the_known_distribution(env):
    db, led, _clock = env
    _seed(
        led,
        orders=(_order("job-mod", BP_MOD),),
        pending={BP_MOD: 0}, counts={BP_MOD: 1},
        upgrades={PRODUCT_MOD: 1}, levels={PRODUCT_MOD: {2: 1}},
    )
    result = led.claim_foundry_job("job-mod", recipes=RECIPES, ts=55.0)
    assert result["section"] == "upgrade" and result["ref"] == PRODUCT_MOD
    event = db.query_one("SELECT * FROM ledger_events WHERE id = ?", (result["event_id"],))
    assert event["section"] == "upgrade" and event["reason"] == "craft_claim"
    assert event["rank"] == 0 and event["delta"] == 1 and event["resolved"] == 1
    assert led.state()["upgrade"][PRODUCT_MOD] == 2
    ranks = {
        row["rank"]: row["qty"]
        for row in db.query(
            "SELECT rank, qty FROM ledger_upgrade_ranks WHERE ref = ?", (PRODUCT_MOD,)
        )
    }
    assert ranks == {2: 1, 0: 1}


def test_claim_upgrade_product_into_an_empty_upgrade_section_creates_rank_zero(env):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-mod", BP_MOD),),
        pending={BP_MOD: 0}, counts={BP_MOD: 1},
    )
    led.claim_foundry_job("job-mod", recipes=RECIPES, ts=55.0)
    assert led.state()["upgrade"][PRODUCT_MOD] == 1
    assert db.query(
        "SELECT rank, qty FROM ledger_upgrade_ranks WHERE ref = ?", (PRODUCT_MOD,)
    ) == [{"rank": 0, "qty": 1}]


def test_claim_upgrade_product_with_unknown_distribution_is_refused_atomically(env):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-mod", BP_MOD),),
        pending={BP_MOD: 0}, counts={BP_MOD: 1},
        upgrades={PRODUCT_MOD: 1}, levels=None,  # aggregate > 0, rank rows unknown
    )
    before = _book(db, led)
    with pytest.raises(FoundryJobError) as excinfo:
        led.claim_foundry_job("job-mod", recipes=RECIPES, ts=55.0, dedupe="d1")
    # add_event refuses to invent a rank bucket; the whole claim is rolled back
    assert type(excinfo.value) is FoundryJobError
    assert _book(db, led) == before
    assert led.foundry_job("job-mod")["status"] == "pending"
    assert led.state()["pending"] == {BP_MOD: 0}
    assert led.state()["pending_count"] == {BP_MOD: 1}


def test_claim_recipe_without_num_defaults_to_one(env):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1"),), pending={BP_A: 0}, counts={BP_A: 1},
    )
    result = led.claim_foundry_job("job-1", recipes={BP_A: {"result": PRODUCT_A}})
    assert result["qty"] == 1
    assert led.state()["stack"][PRODUCT_A] == 1


def test_claim_legacy_pending_only_aggregate_counts_as_one_order(env):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={},
    )
    assert BP_A not in led.state()["pending_count"]
    result = led.claim_foundry_job("job-1", recipes=RECIPES, ts=55.0)
    assert result["created"] is True and result["claimed"] is True
    assert BP_A not in led.state()["pending"] and BP_A not in led.state()["pending_count"]
    assert led.state()["stack"][PRODUCT_A] == 1


# --------------------------------------------------------------------------- claim dedupe / errors
def test_claim_dedupe_replay_is_idempotent_and_other_repeats_are_domain_errors(env):
    db, led, _clock = env
    _seed(
        led,
        orders=(_order("job-1", completion=100), _order("job-2", completion=0)),
        pending={BP_A: 100}, counts={BP_A: 2},
    )
    first = led.claim_foundry_job("job-1", recipes=RECIPES, ts=55.0, dedupe="d1")
    after_first = _book(db, led)
    replay = led.claim_foundry_job("job-1", recipes=RECIPES, ts=99.0, dedupe="d1")
    assert replay["created"] is False and replay["claimed"] is False
    assert replay["job_id"] == "job-1" and replay["revision"] == first["revision"]
    assert replay["job"]["status"] == "claimed"
    assert replay["job"]["claimed_event_id"] == first["event_id"]
    assert _book(db, led) == after_first
    for kwargs in (
        {"recipes": RECIPES, "ts": 99.0},
        {"recipes": RECIPES, "ts": 99.0, "dedupe": "other"},
    ):
        with pytest.raises(FoundryJobError) as excinfo:
            led.claim_foundry_job("job-1", **kwargs)
        assert type(excinfo.value) is FoundryJobError
        assert _book(db, led) == after_first
    # the untouched sibling job can still be claimed without a dedupe key
    second = led.claim_foundry_job("job-2", recipes=RECIPES, ts=100.0)
    assert second["created"] is True and second["dedupe"] is None


def test_claim_without_dedupe_is_not_replayable(env):
    db, led, _clock = env
    _seed(led, orders=(_order("job-1"),), pending={BP_A: 0}, counts={BP_A: 1})
    first = led.claim_foundry_job("job-1", recipes=RECIPES, ts=55.0)
    assert first["created"] is True
    after = _book(db, led)
    with pytest.raises(FoundryJobError) as excinfo:
        led.claim_foundry_job("job-1", recipes=RECIPES, ts=56.0)
    assert type(excinfo.value) is FoundryJobError
    assert _book(db, led) == after


@pytest.mark.parametrize(
    "recipes",
    [
        None,
        [],
        {"other": {"result": PRODUCT_A, "num": 1}},
        {BP_A: {"num": 1}},
        {BP_A: {"result": "", "num": 1}},
        {BP_A: {"result": 5, "num": 1}},
        {BP_A: {"result": PRODUCT_A, "num": 0}},
        {BP_A: {"result": PRODUCT_A, "num": True}},
        {BP_A: {"result": PRODUCT_A, "num": 1.5}},
        {BP_A: {"result": PRODUCT_A, "num": "1"}},
        {BP_A: {"result": PRODUCT_A, "num": 2**63}},
    ],
)
def test_claim_requires_a_valid_recipe_product_and_num(env, recipes):
    db, led, clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1}, stacks={ING: 4},
    )
    clock["now"] = 60.0
    before = _book(db, led)
    with pytest.raises(FoundryJobValidationError):
        led.claim_foundry_job("job-1", recipes=recipes, ts=60.0, dedupe="d1")
    assert _book(db, led) == before


@pytest.mark.parametrize("job_id", ["", "   ", None, 5])
def test_claim_rejects_an_invalid_job_id(env, job_id):
    db, led, _clock = env
    _seed(led, orders=(_order("job-1"),), pending={BP_A: 0}, counts={BP_A: 1})
    before = _book(db, led)
    with pytest.raises(FoundryJobValidationError):
        led.claim_foundry_job(job_id, recipes=RECIPES, ts=60.0)
    assert _book(db, led) == before


@pytest.mark.parametrize("dedupe", ["", "   ", 5, True])
def test_claim_rejects_an_invalid_dedupe(env, dedupe):
    db, led, _clock = env
    _seed(led, orders=(_order("job-1"),), pending={BP_A: 0}, counts={BP_A: 1})
    before = _book(db, led)
    with pytest.raises(FoundryJobValidationError):
        led.claim_foundry_job("job-1", recipes=RECIPES, ts=60.0, dedupe=dedupe)
    assert _book(db, led) == before


def test_claim_unknown_job_is_a_validation_error_without_writes(env):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1}, stacks={ING: 4},
    )
    before = _book(db, led)
    with pytest.raises(FoundryJobValidationError):
        led.claim_foundry_job("no-such-job", recipes=RECIPES, ts=60.0, dedupe="d1")
    assert _book(db, led) == before


@pytest.mark.parametrize("case", ["missing", "zero", "junk", "negative_completion"])
def test_claim_invalid_aggregate_is_refused_before_any_write(env, case):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1", completion=500),),
        pending={BP_A: 500}, counts={BP_A: 1}, stacks={ING: 4},
    )
    if case == "missing":
        db.execute(
            "DELETE FROM ledger_state WHERE section IN ('pending', 'pending_count') AND ref = ?",
            (BP_A,),
        )
    elif case == "zero":
        db.execute(
            "UPDATE ledger_state SET qty = 0 WHERE section = 'pending_count' AND ref = ?",
            (BP_A,),
        )
    elif case == "junk":
        db.execute(
            "UPDATE ledger_state SET qty = 'junk' WHERE section = 'pending_count' AND ref = ?",
            (BP_A,),
        )
    else:
        db.execute(
            "UPDATE ledger_state SET qty = -5 WHERE section = 'pending' AND ref = ?",
            (BP_A,),
        )
    before = _book(db, led)
    with pytest.raises(FoundryJobError) as excinfo:
        led.claim_foundry_job("job-1", recipes=RECIPES, ts=60.0, dedupe="d1")
    assert type(excinfo.value) is FoundryJobError
    assert _book(db, led) == before


def test_claim_fault_after_aggregate_writes_rolls_back_everything(env, monkeypatch):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1}, stacks={ING: 4},
    )
    before = _book(db, led)

    def boom(*_args, **_kwargs):
        raise sqlite3.OperationalError("simulated product fault")

    monkeypatch.setattr(led, "_add_event", boom)
    with pytest.raises(sqlite3.OperationalError):
        led.claim_foundry_job("job-1", recipes=RECIPES, ts=55.0, dedupe="d1")
    assert _book(db, led) == before


def test_claim_fault_while_marking_the_job_claimed_rolls_back_state_event_and_revision(
    env, monkeypatch
):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1}, stacks={ING: 4},
    )
    before = _book(db, led)
    _raise_after(db, monkeypatch, "UPDATE ledger_foundry_jobs")
    with pytest.raises(sqlite3.OperationalError):
        led.claim_foundry_job("job-1", recipes=RECIPES, ts=55.0, dedupe="d1")
    assert _book(db, led) == before
    assert led.foundry_job("job-1")["status"] == "pending"


# --------------------------------------------------------------------------- clear / has_data / retention / roundtrip
def test_clear_and_has_data_include_foundry_jobs(env):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1},
    )
    assert led.has_data() is True
    revision = led._revision()
    led.clear()
    assert led.foundry_jobs() == [] and led.has_data() is False
    assert led._revision() == revision + 1
    # a lone job row (even without any state/events) counts as LedgerX data
    db.execute(
        "INSERT INTO ledger_foundry_jobs (job_id, blueprint_ref) VALUES ('job-only', ?)",
        (BP_A,),
    )
    assert led.has_data() is True
    revision = led._revision()
    led.clear()
    assert led.has_data() is False and led._revision() == revision + 1
    assert db.query("SELECT job_id FROM ledger_foundry_jobs") == []


def test_prune_history_keeps_jobs_and_the_claim_event_they_reference(env):
    db, led, clock = env
    clock["now"] = 1000.0
    _seed(
        led, orders=(_order("job-1", completion=0),),
        pending={BP_A: 0}, counts={BP_A: 1}, stacks={ING: 2}, ts=1000.0,
    )
    clock["now"] = 1100.0
    claim = led.claim_foundry_job("job-1", recipes=RECIPES, ts=1100.0)
    clock["now"] = 1_000_000.0
    assert led.add_event("stack", ING, 1, "reward", "ee_log", ts=1000.0) is True
    old_event_id = db.query_one(
        "SELECT id FROM ledger_events WHERE reason = 'reward'"
    )["id"]
    assert old_event_id != claim["event_id"]
    cutoff = 1_000_000.0 - 10 * 86400
    stats = led.history_retention_stats(cutoff)
    assert stats["kept_job_events"] == 1
    result = led.prune_history(cutoff)
    assert result["events_deleted"] == 1 and result["kept_job_events"] == 1
    remaining = {row["id"] for row in db.query("SELECT id FROM ledger_events")}
    assert remaining == {claim["event_id"]}
    job = led.foundry_job("job-1")
    assert job["status"] == "claimed" and job["claimed_event_id"] == claim["event_id"]
    assert [item["job_id"] for item in led.foundry_jobs()] == ["job-1"]
    assert led.state()["stack"][PRODUCT_A] == 1


def test_to_snapshot_includes_pending_orders_and_roundtrips(env):
    db, led, clock = env
    clock["now"] = 10.0
    _seed(
        led,
        orders=(
            _order("job-a", completion=500, item_id="item-a"),
            _order("job-b", BP_B, completion=0, known=False),
        ),
        pending={BP_A: 500, BP_B: 0}, counts={BP_A: 1, BP_B: 1},
        stacks={ING: 7},
    )
    snapshot = led.to_snapshot()
    assert snapshot.pending_orders == (
        PendingOrder(BP_A, "job-a", 500, "item-a", True),
        PendingOrder(BP_B, "job-b", 0, "", False),
    )
    assert snapshot.pending == {BP_A: 500, BP_B: 0}
    assert snapshot.pending_counts == {BP_A: 1, BP_B: 1}
    assert snapshot.stacks == {ING: 7}
    clock["now"] = 6000.0
    other = InventoryLedger(db, clock=lambda: 6000.0)
    result = other.apply_snapshot(snapshot, "roundtrip", ts=6000.0)
    assert result["changed"] == 0
    again = other.to_snapshot()
    assert again.pending_orders == snapshot.pending_orders
    assert again.pending == snapshot.pending and again.pending_counts == snapshot.pending_counts
    assert [job["status"] for job in other.foundry_jobs()] == ["pending", "pending"]


def test_to_snapshot_lists_only_pending_jobs(env):
    db, led, _clock = env
    _seed(
        led,
        orders=(_order("job-1", completion=100), _order("job-2", completion=0)),
        pending={BP_A: 100}, counts={BP_A: 2},
    )
    led.claim_foundry_job("job-1", recipes=RECIPES, ts=55.0)
    snapshot = led.to_snapshot()
    assert snapshot.pending_orders == (PendingOrder(BP_A, "job-2", 0, "job-2", True),)
    assert snapshot.pending == {BP_A: 0} and snapshot.pending_counts == {BP_A: 1}
    assert [job["status"] for job in led.foundry_jobs()] == ["claimed", "pending"]


# --------------------------------------------------------------------------- product section: equip
def _raw_recipe(blueprint_ref: str) -> dict:
    """A real shipped recipe entry WITHOUT our optional ``section`` metadata."""
    info = load_recipes()[blueprint_ref]
    raw = {key: value for key, value in info.items() if key != "section"}
    assert "section" not in raw
    return raw


def test_load_recipes_carries_backward_compatible_section_metadata():
    recipes = load_recipes()
    assert recipes[BP_VOLT]["section"] == "equip"
    assert recipes[BP_ACCELTRA]["section"] == "equip"
    assert recipes[BP_AMP_PART]["section"] == "stack"
    assert recipes[BP_VOLT_CHASSIS]["section"] == "stack"
    assert recipes[BP_LENS]["section"] == "stack"
    assert recipes[BP_SKIN]["section"] == "stack"
    assert recipes[BP_ARCANE]["section"] == "upgrade"
    # the legacy fields are unchanged
    assert recipes[BP_VOLT]["result"] == PRODUCT_VOLT
    assert recipes[BP_VOLT]["num"] == 1
    assert "ingredients" in recipes[BP_VOLT]


@pytest.mark.parametrize(
    "blueprint,product",
    [(BP_VOLT, PRODUCT_VOLT), (BP_ACCELTRA, PRODUCT_ACCELTRA)],
)
def test_claim_real_equipment_recipe_writes_equip_state_and_event(env, blueprint, product):
    db, led, _clock = env
    _seed(
        led,
        orders=(_order("job-eq", blueprint, completion=0),),
        pending={blueprint: 0}, counts={blueprint: 1},
        stacks={ING: 2},
    )
    info = _raw_recipe(blueprint)
    assert info["result"] == product
    result = led.claim_foundry_job("job-eq", recipes={blueprint: info}, ts=55.0)
    assert result["created"] is True and result["claimed"] is True
    assert result["section"] == "equip" and result["ref"] == product
    assert result["qty"] == 1
    event = db.query_one("SELECT * FROM ledger_events WHERE id = ?", (result["event_id"],))
    assert event["section"] == "equip" and event["ref"] == product
    assert event["reason"] == "craft_claim" and event["source"] == FOUNDRY_JOB_SOURCE
    assert event["delta"] == 1 and event["resolved"] == 1
    state = led.state()
    assert state["equip"][product] == 1
    assert product not in state["stack"]
    assert state["stack"][ING] == 2  # ingredients are not consumed by a claim


def test_claim_real_modular_part_and_component_recipes_stay_stack(env):
    db, led, _clock = env
    for index, (blueprint, product) in enumerate(
        [(BP_AMP_PART, PRODUCT_AMP_PART), (BP_VOLT_CHASSIS, PRODUCT_VOLT_CHASSIS)]
    ):
        snapshot = _snap(
            orders=(_order(f"job-stack-{index}", blueprint, completion=0),),
            pending={blueprint: 0}, counts={blueprint: 1},
        )
        led.apply_snapshot(snapshot, "seed", ts=10.0 + index)
        result = led.claim_foundry_job(
            f"job-stack-{index}",
            recipes={blueprint: _raw_recipe(blueprint)},
            ts=20.0 + index,
        )
        assert result["section"] == "stack" and result["ref"] == product
        assert led.state()["stack"][product] == 1
        assert product not in led.state()["equip"]


@pytest.mark.parametrize(
    "blueprint,product",
    [(BP_LENS, PRODUCT_LENS), (BP_SKIN, PRODUCT_SKIN)],
)
def test_claim_real_focus_lens_and_skin_recipes_stay_stack(env, blueprint, product):
    db, led, _clock = env
    _seed(
        led,
        orders=(_order("job-cosmetic", blueprint, completion=0),),
        pending={blueprint: 0}, counts={blueprint: 1},
    )
    info = _raw_recipe(blueprint)
    assert info["result"] == product
    result = led.claim_foundry_job("job-cosmetic", recipes={blueprint: info}, ts=55.0)
    assert result["created"] is True and result["claimed"] is True
    assert result["section"] == "stack" and result["ref"] == product
    event = db.query_one("SELECT * FROM ledger_events WHERE id = ?", (result["event_id"],))
    assert event["section"] == "stack" and event["ref"] == product
    assert event["reason"] == "craft_claim" and event["delta"] == 1
    state = led.state()
    assert state["stack"][product] == 1
    assert product not in state["upgrade"]
    assert product not in state["equip"]


def test_claim_real_arcane_recipe_uses_upgrade_rank_zero(env):
    db, led, _clock = env
    _seed(
        led,
        orders=(_order("job-arcane", BP_ARCANE, completion=0),),
        pending={BP_ARCANE: 0}, counts={BP_ARCANE: 1},
    )
    info = _raw_recipe(BP_ARCANE)
    assert info["result"] == PRODUCT_ARCANE
    result = led.claim_foundry_job("job-arcane", recipes={BP_ARCANE: info}, ts=55.0)
    assert result["created"] is True and result["claimed"] is True
    assert result["section"] == "upgrade" and result["ref"] == PRODUCT_ARCANE
    event = db.query_one("SELECT * FROM ledger_events WHERE id = ?", (result["event_id"],))
    assert event["section"] == "upgrade" and event["ref"] == PRODUCT_ARCANE
    assert event["reason"] == "craft_claim" and event["rank"] == 0
    assert led.state()["upgrade"][PRODUCT_ARCANE] == 1
    assert PRODUCT_ARCANE not in led.state()["stack"]
    assert db.query(
        "SELECT rank, qty FROM ledger_upgrade_ranks WHERE ref = ?", (PRODUCT_ARCANE,)
    ) == [{"rank": 0, "qty": 1}]


def test_claim_prefers_valid_section_metadata_over_the_ref_fallback(env):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-meta", completion=0),),
        pending={BP_A: 0}, counts={BP_A: 1},
    )
    result = led.claim_foundry_job(
        "job-meta",
        recipes={BP_A: {"result": PRODUCT_A, "num": 1, "section": "equip"}},
        ts=55.0,
    )
    assert result["section"] == "equip" and result["ref"] == PRODUCT_A
    assert led.state()["equip"][PRODUCT_A] == 1
    assert PRODUCT_A not in led.state()["stack"]


# --------------------------------------------------------------------------- aggregate-only reconciliation
def test_reconcile_foundry_count_zero_closes_pending_jobs_without_events(env):
    db, led, clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1}, stacks={ING: 3},
    )
    events_before = db.query("SELECT * FROM ledger_events ORDER BY id")
    revision = led._revision()
    token = led.foundry_reconcile_token()
    result = led.reconcile_foundry(
        token["rows"], {BP_A: {"count": 0}}, token["event_hi"],
        revision=token["revision"], session_id="s1",
    )
    assert result["changed_count"] == 1
    assert led.state()["pending"] == {} and led.state()["pending_count"] == {}
    job = led.foundry_job("job-1")
    assert job["status"] == "closed" and job["closed_at"] == clock["now"]
    assert job["claimed_at"] is None and job["claimed_event_id"] is None
    assert job["claim_dedupe"] is None
    assert db.query("SELECT * FROM ledger_events ORDER BY id") == events_before
    assert led._revision() == revision + 1
    assert led.to_snapshot().pending_orders == ()
    before = _book(db, led)
    with pytest.raises(FoundryJobError) as excinfo:
        led.claim_foundry_job("job-1", recipes=RECIPES, ts=60.0)
    assert type(excinfo.value) is FoundryJobError
    assert _book(db, led) == before


def test_reconcile_foundry_reducing_count_closes_excess_and_syncs_completion(env):
    db, led, clock = env
    clock["now"] = 10.0
    _seed(
        led,
        orders=(
            _order("job-1", completion=100),
            _order("job-2", completion=0),
            _order("job-3", completion=0),
        ),
        pending={BP_A: 0}, counts={BP_A: 3}, stacks={ING: 2},
    )
    clock["now"] = 30.0
    token = led.foundry_reconcile_token()
    result = led.reconcile_foundry(
        token["rows"], {BP_A: {"count": 1, "completion_ms": 7777}},
        token["event_hi"], revision=token["revision"],
    )
    assert result["changed_count"] == 1
    assert led.state()["pending"] == {BP_A: 7777}
    assert led.state()["pending_count"] == {BP_A: 1}
    jobs = {job["job_id"]: job for job in led.foundry_jobs()}
    assert jobs["job-1"]["status"] == "pending"
    assert jobs["job-1"]["completion_ms"] == 7777 and jobs["job-1"]["updated_at"] == 30.0
    assert jobs["job-1"]["started_at"] == 10.0
    assert jobs["job-2"]["status"] == "closed" and jobs["job-2"]["closed_at"] == 30.0
    assert jobs["job-3"]["status"] == "closed" and jobs["job-3"]["closed_at"] == 30.0
    assert all(job["claimed_at"] is None for job in jobs.values())
    assert db.query("SELECT id FROM ledger_events") == []
    snapshot = led.to_snapshot()
    assert snapshot.pending_orders == (PendingOrder(BP_A, "job-1", 7777, "job-1", True),)
    # to_snapshot -> apply_snapshot roundtrip stays coherent
    other = InventoryLedger(db, clock=lambda: 6000.0)
    applied = other.apply_snapshot(snapshot, "roundtrip", ts=6000.0)
    assert applied["changed"] == 0
    again = other.to_snapshot()
    assert again.pending_orders == snapshot.pending_orders
    assert again.pending == snapshot.pending
    assert again.pending_counts == snapshot.pending_counts
    assert [job["job_id"] for job in other.foundry_jobs(status="pending")] == ["job-1"]
    assert [job["job_id"] for job in other.foundry_jobs(status="closed")] == ["job-2", "job-3"]


def test_reconcile_foundry_increasing_count_never_invents_jobs(env):
    db, led, clock = env
    _seed(
        led, orders=(_order("job-1", completion=0),),
        pending={BP_A: 0}, counts={BP_A: 1},
    )
    token = led.foundry_reconcile_token()
    result = led.reconcile_foundry(
        token["rows"], {BP_A: {"count": 3}}, token["event_hi"],
        revision=token["revision"],
    )
    assert result["changed_count"] == 1
    assert led.state()["pending_count"] == {BP_A: 3}
    assert led.state()["pending"] == {BP_A: 0}
    assert [job["job_id"] for job in led.foundry_jobs(status="pending")] == ["job-1"]
    assert led.to_snapshot().pending_orders == (
        PendingOrder(BP_A, "job-1", 0, "job-1", True),
    )
    # claiming the one job reduces the aggregate by one and leaves it backed
    claimed = led.claim_foundry_job("job-1", recipes=RECIPES, ts=60.0)
    assert claimed["claimed"] is True
    assert led.state()["pending_count"] == {BP_A: 2}
    assert led.state()["pending"] == {BP_A: 0}
    assert led.to_snapshot().pending_orders == ()


def test_to_snapshot_filters_jobs_not_backed_by_the_aggregate(env):
    db, led, _clock = env
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1},
    )
    # A stray pending job outside the API is not aggregate-backed: it is older/newer
    # irrelevant, only pending_count=1 job (the oldest) may be returned.
    db.execute(
        "INSERT INTO ledger_foundry_jobs (job_id, blueprint_ref, item_id, "
        "item_id_known, completion_ms, status, started_at, source, updated_at) "
        "VALUES ('job-stray', ?, 'job-stray', 1, 0, 'pending', 999.0, 'manual', 999.0)",
        (BP_A,),
    )
    assert sorted(job["job_id"] for job in led.foundry_jobs(status="pending")) == [
        "job-1", "job-stray",
    ]
    assert led.to_snapshot().pending_orders == (
        PendingOrder(BP_A, "job-1", 100, "job-1", True),
    )
    db.execute(
        "UPDATE ledger_state SET qty = 0 WHERE section = 'pending_count' AND ref = ?",
        (BP_A,),
    )
    assert led.to_snapshot().pending_orders == ()


def test_closed_job_reappearing_in_a_detailed_snapshot_is_reactivated(env):
    db, led, clock = env
    clock["now"] = 10.0
    _seed(
        led, orders=(_order("job-1", completion=100),),
        pending={BP_A: 100}, counts={BP_A: 1}, stacks={ING: 2},
    )
    clock["now"] = 20.0
    led.apply_snapshot(_snap(stacks={ING: 2}, pending={}, counts={}), "alecaframe", ts=20.0)
    assert led.foundry_job("job-1")["status"] == "closed"
    clock["now"] = 30.0
    led.apply_snapshot(
        _snap(
            orders=(_order("job-1", completion=321),),
            pending={BP_A: 321}, counts={BP_A: 1}, stacks={ING: 2},
        ),
        "alecaframe", ts=30.0,
    )
    job = led.foundry_job("job-1")
    assert job["status"] == "pending"
    assert job["started_at"] == 30.0 and job["updated_at"] == 30.0
    assert job["completion_ms"] == 321 and job["closed_at"] is None
    assert job["claimed_at"] is None and job["claimed_event_id"] is None
    result = led.claim_foundry_job("job-1", recipes=RECIPES, ts=31.0)
    assert result["created"] is True and result["section"] == "stack"
    assert led.state()["stack"][PRODUCT_A] == 1


def test_detailed_snapshot_orders_above_the_aggregate_count_are_closed(env):
    db, led, _clock = env
    snapshot = _snap(
        orders=(_order("job-a"), _order("job-b")),
        pending={BP_A: 0}, counts={BP_A: 1},
    )
    led.apply_snapshot(snapshot, "seed", ts=10.0)
    jobs = {job["job_id"]: job for job in led.foundry_jobs()}
    assert jobs["job-a"]["status"] == "pending"
    assert jobs["job-b"]["status"] == "closed" and jobs["job-b"]["closed_at"] == 10.0
    assert jobs["job-a"]["claimed_at"] is None and jobs["job-b"]["claimed_at"] is None
    assert led.to_snapshot().pending_orders == (
        PendingOrder(BP_A, "job-a", 0, "job-a", True),
    )
    with pytest.raises(FoundryJobError):
        led.claim_foundry_job("job-b", recipes=RECIPES, ts=11.0)
    assert led.foundry_job("job-b")["status"] == "closed"
