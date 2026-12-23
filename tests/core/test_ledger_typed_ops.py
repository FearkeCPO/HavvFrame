"""LedgerX typed operations: atomic journal, dedupe, scalar provenance, migration."""
from __future__ import annotations

import json
import sqlite3
import time

import pytest

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import (
    LedgerError,
    SCALARS_META_KEY,
    TYPED_OPERATION_KINDS,
    InventoryLedger,
    TypedOperationError,
    TypedOperationValidationError,
)

KUVA = "/Lotus/Types/Items/MiscItems/Kuva"
RELIC = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"
MOD = "/Lotus/Upgrades/Mods/Test/TestMod"
MOD2 = "/Lotus/Upgrades/Mods/Test/OtherMod"


@pytest.fixture()
def db(tmp_path, catalog_path):
    database = Database(tmp_path / "ledger-typed.sqlite", catalog_path=catalog_path)
    yield database
    database.close()


def _ledger(db, now: float = 1000.0) -> InventoryLedger:
    return InventoryLedger(db, clock=lambda: now)


def _seed(
    led,
    *,
    platinum=100,
    credits=5000,
    ducats=100,
    endo=300,
    stacks=None,
    upgrades=None,
    levels=None,
    ts=1000.0,
):
    snap = InventorySnapshot()
    snap.stacks = dict(stacks) if stacks is not None else {KUVA: 10, RELIC: 5}
    snap.upgrades = dict(upgrades or {})
    snap.upgrade_levels = levels
    snap.platinum = platinum
    snap.credits = credits
    snap.ducats = ducats
    snap.endo = endo
    snap.player_level = 12
    led.apply_snapshot(snap, "test", ts=ts)
    if levels:
        # a seed whose rank distribution disagrees with its aggregate would be
        # silently dropped by apply_snapshot and weaken every rank assertion
        for ref, dist in levels.items():
            assert sum(dist.values()) == int((upgrades or {}).get(ref, 0)), ref


def _stack(ref, qty, section="stack"):
    return {"section": section, "ref": ref, "qty": qty}


def _book(db, led):
    """Every piece of book state a typed operation / rollback may touch."""
    return {
        "state": led.state(),
        "ranks": db.query(
            "SELECT ref, rank, qty FROM ledger_upgrade_ranks ORDER BY ref, rank"
        ),
        "events": db.query("SELECT * FROM ledger_events ORDER BY id"),
        "plat": db.query("SELECT * FROM ledger_plat ORDER BY id"),
        "ops": db.query("SELECT * FROM ledger_operations ORDER BY id"),
        "meta": led._meta(),
        "revision": led._revision(),
        "wallet": led.wallet_state(),
    }


def _fail_execute(db, monkeypatch, prefix):
    real = db.execute

    def broken(sql, params=()):
        if sql.lstrip().startswith(prefix):
            raise sqlite3.OperationalError("simulated I/O error")
        return real(sql, params)

    monkeypatch.setattr(db, "execute", broken)


# --------------------------------------------------------------------------- happy paths
def test_purchase_outputs_negative_platinum_links_events_and_plat(db):
    led = _ledger(db)
    _seed(led)
    res = led.record_operation(
        "purchase",
        outputs=[_stack(KUVA, 3)],
        platinum=-30,
        note="купить",
        dedupe="buy-1",
        ts=1010.0,
    )
    assert res["created"] is True and res["changed"] is True
    assert res["id"] == 1 and res["kind"] == "purchase"
    assert res["revision"] == led._revision() and res["ts"] == 1010.0
    assert res["inputs"] == [] and res["outputs"] == [
        {"section": "stack", "ref": KUVA, "qty": 3, "rank": None}
    ]
    assert (res["platinum"], res["credits"], res["ducats"], res["endo"]) == (-30, 0, 0, 0)
    assert led.state()["stack"][KUVA] == 13

    events = db.query("SELECT * FROM ledger_events ORDER BY id")
    assert len(events) == 1
    event = events[0]
    assert event["section"] == "stack" and event["ref"] == KUVA
    assert event["delta"] == 3 and event["reason"] == "purchase"
    assert event["source"] == "typed" and event["resolved"] == 1 and event["rank"] is None
    assert event["ts"] == 1010.0
    assert event["op_id"] == res["id"]
    assert str(res["id"]) in event["detail"] and "buy-1" in event["detail"]
    assert event["dedupe"] == f"typed:buy-1:ev:0:stack:{KUVA}:-"

    plat = db.query("SELECT * FROM ledger_plat ORDER BY id")
    assert len(plat) == 1
    row = plat[0]
    assert row["delta"] == -30 and row["category"] == "purchase"
    assert row["qty"] == 3 and row["unit_price"] == 10
    assert row["source"] == "typed" and row["note"] == "купить" and row["ts"] == 1010.0
    assert row["op_id"] == res["id"] and row["dedupe"] == "typed:buy-1:plat"
    assert KUVA in row["item"]
    assert res["plat_id"] == row["id"]

    wallet = led.wallet_state()
    assert wallet["amount"] == 70 and wallet["confidence"] == "derived"
    assert wallet["pending_net"] == -30
    assert [entry["delta"] for entry in wallet["pending"]] == [-30]
    snap = led.to_snapshot()
    assert snap.platinum == 70 and snap.platinum_as_of == 1010.0
    assert snap.platinum_source == "snapshot+pending"
    # purchase never touches the non-platinum scalars or their provenance
    meta = led._meta()
    assert (meta["credits"], meta["ducats"], meta["endo"]) == (5000, 100, 300)
    assert meta[SCALARS_META_KEY]["credits"]["source"] == "snapshot"


def test_trade_swap_with_platinum_uses_typed_events_and_derived_dedupe(db):
    led = _ledger(db)
    _seed(led)
    res = led.record_operation(
        "trade",
        inputs=[_stack(KUVA, 2)],
        outputs=[_stack(RELIC, 1)],
        platinum=15,
        dedupe="tr-1",
        ts=1020.0,
    )
    assert res["created"] is True and res["revision"] == led._revision()
    assert led.state()["stack"] == {KUVA: 8, RELIC: 6}
    events = db.query(
        "SELECT section, ref, delta, reason, source, op_id, dedupe, resolved, rank "
        "FROM ledger_events ORDER BY id"
    )
    assert [(e["ref"], e["delta"]) for e in events] == [(KUVA, -2), (RELIC, 1)]
    assert all(
        e["reason"] == "trade" and e["source"] == "typed"
        and e["op_id"] == res["id"] and e["resolved"] == 1 and e["rank"] is None
        for e in events
    )
    assert events[0]["dedupe"] == f"typed:tr-1:ev:0:stack:{KUVA}:-"
    assert events[1]["dedupe"] == f"typed:tr-1:ev:1:stack:{RELIC}:-"
    row = db.query_one("SELECT * FROM ledger_plat")
    assert row["delta"] == 15 and row["category"] == "trade"
    assert row["qty"] == 3 and row["unit_price"] == 0
    assert row["op_id"] == res["id"] and row["dedupe"] == "typed:tr-1:plat"
    assert led.balance_now() == 115
    assert led.wallet_state()["source"] == "snapshot+pending"


def test_npc_moves_stacks_and_all_scalars_with_provenance(db):
    led = _ledger(db)
    _seed(led)
    res = led.record_operation(
        "npc",
        inputs=[_stack(KUVA, 2)],
        outputs=[_stack(RELIC, 1)],
        platinum=7,
        credits=-100,
        ducats=5,
        endo=-10,
        dedupe="npc-1",
        ts=1030.0,
    )
    assert res["created"] is True
    assert led.state()["stack"] == {KUVA: 8, RELIC: 6}
    meta = led._meta()
    assert (meta["credits"], meta["ducats"], meta["endo"]) == (4900, 105, 290)
    provenance = meta[SCALARS_META_KEY]
    for field in ("credits", "ducats", "endo"):
        assert provenance[field] == {
            "as_of": 1030.0, "source": "typed", "confidence": "exact"
        }
    assert provenance["player_level"]["source"] == "snapshot"
    snap = led.to_snapshot()
    assert (snap.credits, snap.ducats, snap.endo) == (4900, 105, 290)
    assert snap.scalars_v1["credits"] == {
        "as_of": 1030.0, "source": "typed", "confidence": "exact"
    }
    assert snap.scalars_v1["player_level"]["source"] == "snapshot"
    # every scalar write belongs to the same revision as the op
    assert res["revision"] == led._revision()
    assert db.query_one("SELECT revision FROM ledger_operations WHERE id = ?", (res["id"],))[
        "revision"
    ] == res["revision"]


def test_ducats_exchange_positive_and_negative_deltas(db):
    led = _ledger(db)
    _seed(led)
    first = led.record_operation(
        "ducats",
        inputs=[_stack(KUVA, 1)],
        ducats=-10,
        dedupe="d-1",
        ts=1040.0,
    )
    assert first["created"] is True and led.state()["stack"][KUVA] == 9
    assert led._meta()["ducats"] == 90
    assert led._meta()["credits"] == 5000 and led._meta()["endo"] == 300
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 0
    assert led.balance_now() == 100
    second = led.record_operation(
        "ducats",
        inputs=[_stack(KUVA, 2)],
        outputs=[_stack(RELIC, 1)],
        ducats=25,
        ts=1041.0,
    )
    assert second["created"] is True
    assert led.state()["stack"] == {KUVA: 7, RELIC: 6}
    meta = led._meta()
    assert meta["ducats"] == 115
    assert meta[SCALARS_META_KEY]["ducats"] == {
        "as_of": 1041.0, "source": "typed", "confidence": "exact"
    }
    assert meta["credits"] == 5000 and meta["endo"] == 300
    assert led.wallet_state()["pending"] == []


def test_fusion_consumes_exact_rank_buckets_and_credits_endo(db):
    led = _ledger(db)
    _seed(led, upgrades={MOD: 4}, levels={MOD: {0: 2, 5: 2}})
    res = led.record_operation(
        "fusion",
        inputs=[
            {"section": "upgrade", "ref": MOD, "qty": 2, "rank": 0},
            {"section": "upgrade", "ref": MOD, "qty": 1, "rank": 5},
        ],
        outputs=[{"section": "upgrade", "ref": MOD2, "qty": 1}],
        credits=-50,
        endo=-100,
        dedupe="f-1",
        ts=1050.0,
    )
    assert res["created"] is True
    assert led.state()["upgrade"] == {MOD: 1, MOD2: 1}
    assert led.to_snapshot().upgrade_levels == {MOD: {5: 1}}
    events = db.query(
        "SELECT ref, delta, rank, reason, op_id, dedupe FROM ledger_events ORDER BY id"
    )
    assert [(e["ref"], e["delta"], e["rank"]) for e in events] == [
        (MOD, -2, 0), (MOD, -1, 5), (MOD2, 1, None)
    ]
    assert all(e["reason"] == "fusion" and e["op_id"] == res["id"] for e in events)
    assert events[0]["dedupe"] == f"typed:f-1:ev:0:upgrade:{MOD}:0"
    assert events[1]["dedupe"] == f"typed:f-1:ev:1:upgrade:{MOD}:5"
    assert events[2]["dedupe"] == f"typed:f-1:ev:2:upgrade:{MOD2}:-"
    meta = led._meta()
    assert meta["credits"] == 4950 and meta["endo"] == 200
    assert meta["ducats"] == 100
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 0
    assert led.wallet_state()["pending"] == []


def test_dissolve_consumes_ranked_upgrade_and_grants_credits_endo(db):
    led = _ledger(db)
    _seed(led, upgrades={MOD: 4}, levels={MOD: {0: 2, 5: 2}})
    res = led.record_operation(
        "dissolve",
        inputs=[{"section": "upgrade", "ref": MOD, "qty": 2, "rank": 5}],
        credits=25,
        endo=10,
        ts=1060.0,
    )
    assert res["created"] is True
    assert led.state()["upgrade"] == {MOD: 2}
    assert led.to_snapshot().upgrade_levels == {MOD: {0: 2}}
    assert led._meta()["credits"] == 5025 and led._meta()["endo"] == 310
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 0
    events = db.query(
        "SELECT ref, delta, rank, reason, source, op_id FROM ledger_events ORDER BY id"
    )
    assert len(events) == 1
    assert events[0]["ref"] == MOD and events[0]["delta"] == -2
    assert events[0]["rank"] == 5 and events[0]["reason"] == "dissolve"
    assert events[0]["source"] == "typed" and events[0]["op_id"] == res["id"]
    assert TYPED_OPERATION_KINDS == (
        "purchase", "trade", "npc", "ducats", "fusion", "dissolve"
    )


def test_equip_section_works_for_plain_item_lines(db):
    led = _ledger(db)
    _seed(led, stacks={KUVA: 2})
    res = led.record_operation(
        "npc",
        outputs=[_stack("/Lotus/Weapons/TestRifle", 1, section="equip")],
        credits=-10,
        ts=1070.0,
    )
    assert res["created"] is True
    assert led.state()["equip"] == {"/Lotus/Weapons/TestRifle": 1}
    events = led.operation_events(res["id"])
    assert len(events) == 1 and events[0]["section"] == "equip"
    assert events[0]["delta"] == 1 and events[0]["rank"] is None


def test_rankless_upgrade_line_uses_aggregate_and_invalidates_ranks(db):
    led = _ledger(db)
    _seed(led, upgrades={MOD: 4}, levels={MOD: {0: 2, 5: 2}})
    res = led.record_operation(
        "fusion",
        inputs=[{"section": "upgrade", "ref": MOD, "qty": 1}],
        outputs=[{"section": "upgrade", "ref": MOD2, "qty": 1}],
    )
    assert res["created"] is True
    assert led.state()["upgrade"] == {MOD: 3, MOD2: 1}
    assert led.to_snapshot().upgrade_levels == {}
    events = db.query("SELECT rank, delta, ref FROM ledger_events ORDER BY id")
    assert [(e["ref"], e["delta"], e["rank"]) for e in events] == [
        (MOD, -1, None), (MOD2, 1, None)
    ]


def test_ranked_line_requires_a_known_distribution(db):
    led = _ledger(db)
    _seed(led, upgrades={MOD: 4})  # aggregate without an exact breakdown = unknown
    before = _book(db, led)
    with pytest.raises(TypedOperationValidationError):
        led.record_operation(
            "fusion",
            inputs=[{"section": "upgrade", "ref": MOD, "qty": 1, "rank": 0}],
        )
    with pytest.raises(TypedOperationValidationError):
        led.record_operation(
            "fusion",
            outputs=[{"section": "upgrade", "ref": MOD, "qty": 1, "rank": 0}],
        )
    assert _book(db, led) == before
    # a rank-less aggregate edit is still allowed and consumes real stock
    res = led.record_operation(
        "dissolve",
        inputs=[{"section": "upgrade", "ref": MOD, "qty": 1}],
        endo=5,
    )
    assert res["created"] is True and led.state()["upgrade"] == {MOD: 3}


# --------------------------------------------------------------------------- read API
def test_operations_api_newest_first_clamped_and_payload_canonical(db):
    led = _ledger(db)
    _seed(led)
    r1 = led.record_operation(
        "npc", outputs=[_stack(KUVA, 1)], platinum=-10, note="a", dedupe="a", ts=1010.0
    )
    r2 = led.record_operation(
        "dissolve", inputs=[_stack(KUVA, 2)], credits=5, note="b", dedupe="b", ts=1020.0
    )
    r3 = led.record_operation("npc", inputs=[_stack(KUVA, 1)], credits=1, ts=1030.0)
    ops = led.operations()
    assert [o["id"] for o in ops] == [r3["id"], r2["id"], r1["id"]]
    assert ops[0]["kind"] == "npc" and ops[0]["note"] == "" and ops[0]["dedupe"] is None
    assert ops[0]["inputs"] == [
        {"section": "stack", "ref": KUVA, "qty": 1, "rank": None}
    ]
    assert ops[0]["outputs"] == [] and ops[0]["platinum"] == 0 and ops[0]["credits"] == 1
    assert ops[1]["outputs"] == [] and ops[1]["credits"] == 5 and ops[1]["dedupe"] == "b"
    assert ops[1]["note"] == "b" and ops[1]["platinum"] == 0
    assert ops[2]["note"] == "a" and ops[2]["platinum"] == -10
    assert all(o["revision"] > 0 and "payload" not in o for o in ops)
    # clamp 1..200, invalid limit -> default (all three rows fit)
    assert [o["id"] for o in led.operations(limit=1)] == [r3["id"]]
    assert [o["id"] for o in led.operations(limit=0)] == [r3["id"]]
    assert [o["id"] for o in led.operations(limit=-5)] == [r3["id"]]
    assert len(led.operations(limit=1000)) == 3
    assert len(led.operations(limit="bad")) == 3
    # payload in the DB is canonical JSON with exactly the documented keys
    for row in db.query("SELECT payload FROM ledger_operations ORDER BY id"):
        parsed = json.loads(row["payload"])
        assert row["payload"] == json.dumps(
            parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        assert set(parsed) == {
            "inputs", "outputs", "platinum", "credits", "ducats", "endo", "note"
        }
    # single lookup + linked events
    assert led.operation(r2["id"]) == ops[1]
    assert led.operation(99999) is None
    assert led.operation("nope") is None
    assert led.operation(True) is None
    linked = led.operation_events(r2["id"])
    assert len(linked) == 1 and linked[0]["delta"] == -2 and linked[0]["op_id"] == r2["id"]
    assert led.operation_events(99999) == []


# --------------------------------------------------------------------------- dedupe
def test_dedupe_replay_returns_existing_operation_without_any_change(db):
    led = _ledger(db)
    _seed(led, upgrades={MOD: 4}, levels={MOD: {0: 2, 5: 2}})
    kwargs = dict(
        inputs=[{"section": "upgrade", "ref": MOD, "qty": 1, "rank": 0}],
        outputs=[_stack(RELIC, 2)],
        platinum=-5,
        credits=-10,
        ducats=1,
        endo=-2,
        note="x",
        dedupe="idem-1",
        ts=1100.0,
    )
    first = led.record_operation("npc", **kwargs)
    assert first["created"] is True
    before = _book(db, led)
    # a different payload with the same key is still the same operation
    again = led.record_operation(
        "purchase",
        outputs=[_stack(KUVA, 9)],
        platinum=-999,
        dedupe="idem-1",
        ts=2000.0,
    )
    assert again["created"] is False and again["changed"] is False
    assert again["id"] == first["id"] and again["revision"] == first["revision"]
    assert again["kind"] == "npc" and again["ts"] == 1100.0
    assert again["inputs"] == first["inputs"] and again["outputs"] == first["outputs"]
    assert again["platinum"] == -5 and again["credits"] == -10
    assert again["dedupe"] == "idem-1" and again["note"] == "x"
    assert _book(db, led) == before
    # replay after reopening the ledger is the same no-op
    reopened = InventoryLedger(db, clock=lambda: 5000.0)
    replay = reopened.record_operation("npc", **kwargs)
    assert replay["created"] is False and replay["changed"] is False
    assert replay["id"] == first["id"] and replay["revision"] == first["revision"]
    assert _book(db, led) == before
    assert len(led.operations()) == 1


# --------------------------------------------------------------------------- validation: state
def test_insufficient_items_raise_before_any_write(db):
    led = _ledger(db)
    _seed(led, upgrades={MOD: 4}, levels={MOD: {0: 1, 5: 3}})
    before = _book(db, led)
    cases = [
        ("trade", dict(inputs=[_stack(KUVA, 11)])),
        ("trade", dict(inputs=[_stack(KUVA, 5), _stack(KUVA, 5), _stack(KUVA, 1)])),
        ("trade", dict(inputs=[_stack("/not/owned", 1)])),
        ("trade", dict(inputs=[_stack("/not/owned", 1, section="equip")])),
        # outputs of the same op never fund its inputs
        ("trade", dict(inputs=[_stack(KUVA, 11)], outputs=[_stack(KUVA, 5)])),
        ("fusion", dict(inputs=[{"section": "upgrade", "ref": MOD, "qty": 2, "rank": 0}])),
        ("fusion", dict(inputs=[{"section": "upgrade", "ref": MOD, "qty": 4, "rank": 5}])),
        ("fusion", dict(inputs=[{"section": "upgrade", "ref": MOD, "qty": 5}])),
    ]
    for kind, kwargs in cases:
        with pytest.raises(TypedOperationValidationError):
            led.record_operation(kind, **kwargs)
        assert _book(db, led) == before, (kind, kwargs)
    # an exact boundary input is accepted
    ok = led.record_operation("trade", inputs=[_stack(KUVA, 10)], ts=1010.0)
    assert ok["created"] is True and KUVA not in led.state().get("stack", {})


def test_validation_rejects_bad_shapes_bools_and_unknown_sections(db):
    led = _ledger(db)
    _seed(led)
    before = _book(db, led)
    good = _stack(KUVA, 1)
    upgrade = {"section": "upgrade", "ref": MOD, "qty": 1}
    cases = [
        ("bogus", {}),
        ("gift", dict(outputs=[good])),
        ("", dict(outputs=[good])),
        (None, dict(outputs=[good])),
        ("npc", dict(outputs=[{"section": "mastery", "ref": KUVA, "qty": 1}])),
        ("npc", dict(outputs=[{"section": "pending", "ref": KUVA, "qty": 1}])),
        ("npc", dict(outputs=[{"section": "stack", "ref": "", "qty": 1}])),
        ("npc", dict(outputs=[{"section": "stack", "ref": 123, "qty": 1}])),
        ("npc", dict(outputs=[{"ref": KUVA, "qty": 1}])),
        ("npc", dict(outputs=[{"section": "stack", "ref": KUVA, "qty": True}])),
        ("npc", dict(outputs=[{"section": "stack", "ref": KUVA, "qty": 0}])),
        ("npc", dict(outputs=[{"section": "stack", "ref": KUVA, "qty": -1}])),
        ("npc", dict(outputs=[{"section": "stack", "ref": KUVA, "qty": 1.0}])),
        ("npc", dict(outputs=[{"section": "stack", "ref": KUVA, "qty": "1"}])),
        ("npc", dict(outputs=[{"section": "stack", "ref": KUVA, "qty": 1, "rank": 0}])),
        ("npc", dict(outputs=[{"section": "equip", "ref": KUVA, "qty": 1, "rank": 0}])),
        ("npc", dict(outputs=[{"section": "upgrade", "ref": MOD, "qty": 1, "rank": True}])),
        ("npc", dict(outputs=[{"section": "upgrade", "ref": MOD, "qty": 1, "rank": -1}])),
        ("npc", dict(outputs=[{"section": "upgrade", "ref": MOD, "qty": 1, "rank": 1.0}])),
        ("npc", dict(outputs=["not-a-map"])),
        ("npc", dict(outputs="abc")),
        ("npc", dict(outputs=123)),
        ("npc", dict(inputs=[good], platinum=True)),
        ("npc", dict(outputs=[good], credits=1.0)),
        ("npc", dict(outputs=[good], ducats="1")),
        ("npc", dict(outputs=[good], endo=None)),
        ("npc", dict(outputs=[good], note=5)),
        ("npc", dict(outputs=[good], dedupe=5)),
        ("npc", dict(outputs=[good], ts="bad")),
        ("npc", dict(outputs=[good], ts=float("nan"))),
        ("purchase", dict(outputs=[good], platinum=0)),
        ("purchase", dict(outputs=[good], platinum=10)),
        ("purchase", dict(platinum=-10)),
        ("purchase", dict(inputs=[good], outputs=[good], platinum=-10)),
        ("purchase", dict(outputs=[good], platinum=-10, credits=1)),
        ("trade", {}),
        ("trade", dict(inputs=[good], credits=5)),
        ("trade", dict(platinum=0)),
        ("npc", {}),
        ("ducats", dict(ducats=0, inputs=[good])),
        ("ducats", dict(ducats=5)),
        ("ducats", dict(ducats=5, inputs=[good], platinum=1)),
        ("ducats", dict(ducats=5, inputs=[good], credits=1)),
        ("ducats", dict(ducats=5, inputs=[good], endo=1)),
        ("fusion", dict(credits=-1)),
        ("fusion", dict(inputs=[upgrade], endo=1)),
        ("fusion", dict(inputs=[upgrade], credits=1)),
        ("fusion", dict(inputs=[upgrade], platinum=1)),
        ("fusion", dict(inputs=[upgrade], ducats=1)),
        ("dissolve", dict(credits=1)),
        ("dissolve", dict(inputs=[good], outputs=[good])),
        ("dissolve", dict(inputs=[good], endo=-1)),
        ("dissolve", dict(inputs=[good], credits=-1)),
        ("dissolve", dict(inputs=[good], platinum=1)),
        ("dissolve", dict(inputs=[good], ducats=1)),
    ]
    for kind, kwargs in cases:
        with pytest.raises(TypedOperationValidationError):
            led.record_operation(kind, **kwargs)
        assert _book(db, led) == before, (kind, kwargs)
    # the new exception is a LedgerError subclass
    assert issubclass(TypedOperationValidationError, TypedOperationError)
    assert issubclass(TypedOperationValidationError, LedgerError)


def test_unknown_scalar_blocks_only_nonzero_delta_and_writes_nothing(db):
    led = _ledger(db)
    snap = InventorySnapshot()
    snap.stacks = {KUVA: 5}
    snap.platinum = 100
    snap.credits = None
    snap.ducats = 7
    snap.endo = None
    led.apply_snapshot(snap, "test", ts=1000.0)
    before = _book(db, led)
    for field, delta in (("credits", -10), ("endo", 5)):
        with pytest.raises(TypedOperationValidationError):
            led.record_operation(
                "npc", outputs=[_stack(KUVA, 1)], **{field: delta}, dedupe="need-" + field
            )
        assert _book(db, led) == before
    # a known scalar is untouched when another requested delta has no balance
    led.meta_set("credits", 100)
    before = _book(db, led)
    with pytest.raises(TypedOperationValidationError):
        led.record_operation(
            "npc", outputs=[_stack(KUVA, 1)], credits=-10, endo=5, dedupe="mixed"
        )
    assert _book(db, led) == before
    # zero delta does not need the scalar at all
    res = led.record_operation(
        "npc", outputs=[_stack(KUVA, 1)], endo=0, dedupe="zero-endo", ts=1010.0
    )
    assert res["created"] is True and led.state()["stack"][KUVA] == 6
    meta = led._meta()
    assert meta.get("credits") == 100 and meta.get("endo") is None
    assert "endo" not in meta[SCALARS_META_KEY]
    assert meta[SCALARS_META_KEY]["ducats"]["source"] == "snapshot"
    # a stored None/bool scalar is unknown as well
    led.meta_set("credits", None)
    before = _book(db, led)
    with pytest.raises(TypedOperationValidationError):
        led.record_operation("npc", outputs=[_stack(KUVA, 1)], credits=1)
    assert _book(db, led) == before


# --------------------------------------------------------------------------- rollback
@pytest.mark.parametrize(
    "prefix",
    [
        "INSERT INTO ledger_operations",
        "INSERT INTO ledger_events",
        "INSERT INTO ledger_plat",
        "INSERT OR REPLACE INTO ledger_meta",
        "INSERT OR REPLACE INTO ledger_revision",
        "UPDATE ledger_operations",
    ],
)
def test_fault_on_any_write_rolls_back_the_whole_operation(db, monkeypatch, prefix):
    led = _ledger(db)
    _seed(led, upgrades={MOD: 4}, levels={MOD: {0: 2, 5: 2}})
    before = _book(db, led)
    kwargs = dict(
        inputs=[{"section": "upgrade", "ref": MOD, "qty": 1, "rank": 5}],
        outputs=[_stack(KUVA, 2)],
        platinum=-7,
        credits=-11,
        ducats=3,
        endo=-4,
        note="fault",
        dedupe="fault-1",
        ts=1200.0,
    )
    with monkeypatch.context() as m:
        _fail_execute(db, m, prefix)
        with pytest.raises(sqlite3.OperationalError):
            led.record_operation("npc", **kwargs)
    assert _book(db, led) == before
    # the failed idempotency key is not poisoned: retry succeeds and links cleanly
    result = led.record_operation("npc", **kwargs)
    assert result["created"] is True and result["id"] == 1
    assert result["revision"] == led._revision()
    assert len(led.operations()) == 1
    assert len(led.operation_events(result["id"])) == 2
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_plat WHERE op_id = ?", (1,))["n"] == 1
    assert led.state()["stack"][KUVA] == before["state"]["stack"][KUVA] + 2


def test_scalar_write_failure_rolls_back_events_and_operation(db, monkeypatch):
    led = _ledger(db)
    _seed(led)
    before = _book(db, led)

    def broken(**values):
        raise sqlite3.OperationalError("simulated scalar failure")

    with monkeypatch.context() as m:
        m.setattr(led, "_set_meta", broken)
        with pytest.raises(sqlite3.OperationalError):
            led.record_operation(
                "dissolve",
                inputs=[_stack(KUVA, 1)],
                credits=5,
                dedupe="scalar-fault",
                ts=1210.0,
            )
    assert _book(db, led) == before
    # a clean retry works
    res = led.record_operation(
        "dissolve", inputs=[_stack(KUVA, 1)], credits=5, dedupe="scalar-fault", ts=1210.0
    )
    assert res["created"] is True and led._meta()["credits"] == 5005


# --------------------------------------------------------------------------- migration
def _create_legacy_schema(db):
    db.execute(
        "CREATE TABLE ledger_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, "
        "section TEXT, ref TEXT, delta INTEGER, reason TEXT, source TEXT, detail TEXT, "
        "dedupe TEXT)"
    )
    db.execute(
        "CREATE UNIQUE INDEX ledger_events_dedupe "
        "ON ledger_events(dedupe) WHERE dedupe IS NOT NULL"
    )
    db.execute(
        "INSERT INTO ledger_events (ts, section, ref, delta, reason, source, detail) "
        "VALUES (1.0, 'stack', ?, -1, 'snapshot', 'alecaframe', '')",
        (KUVA,),
    )
    db.execute(
        "CREATE TABLE ledger_plat (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, "
        "delta INTEGER, category TEXT, item TEXT, qty INTEGER, unit_price INTEGER, "
        "source TEXT, note TEXT)"
    )
    db.execute(
        "INSERT INTO ledger_plat (ts, delta, category, item, qty, unit_price, source, note) "
        "VALUES (1.0, 5, 'trade', 'x', 1, 5, 'test', '')"
    )


def test_legacy_db_migration_adds_op_columns_and_operations_table(db):
    _create_legacy_schema(db)
    led = InventoryLedger(db)
    event_cols = [r["name"] for r in db.query("PRAGMA table_info(ledger_events)")]
    plat_cols = [r["name"] for r in db.query("PRAGMA table_info(ledger_plat)")]
    for required in ("resolved", "rank", "op_id"):
        assert event_cols.count(required) == 1, required
    for required in ("dedupe", "op_id"):
        assert plat_cols.count(required) == 1, required
    op_cols = [r["name"] for r in db.query("PRAGMA table_info(ledger_operations)")]
    assert op_cols == ["id", "ts", "kind", "dedupe", "payload", "note", "revision"]
    indexes = {
        r["name"]: r
        for r in db.query("PRAGMA index_list(ledger_operations)")
    }
    assert "ledger_operations_dedupe" in indexes
    assert int(indexes["ledger_operations_dedupe"]["unique"]) == 1
    assert int(indexes["ledger_operations_dedupe"]["partial"]) == 1
    # legacy rows survive with NULL op_id
    old_event = db.query_one("SELECT op_id FROM ledger_events ORDER BY id LIMIT 1")
    old_plat = db.query_one("SELECT op_id FROM ledger_plat ORDER BY id LIMIT 1")
    assert old_event["op_id"] is None and old_plat["op_id"] is None
    # the migrated book accepts typed operations and links new rows
    db.execute(
        "INSERT INTO ledger_state (section, ref, qty, updated_at) VALUES ('stack', ?, 2, 1.0)",
        (KUVA,),
    )
    led.meta_set("credits", 100)
    res = led.record_operation(
        "npc", outputs=[_stack(KUVA, 1)], credits=-5, dedupe="mig", ts=2000.0
    )
    assert res["created"] is True and res["id"] == 1
    new_event = db.query_one(
        "SELECT op_id, reason, source FROM ledger_events ORDER BY id DESC LIMIT 1"
    )
    assert new_event == {"op_id": 1, "reason": "npc", "source": "typed"}
    assert led._meta()["credits"] == 95
    # repeated init is idempotent and preserves the new data
    again = InventoryLedger(db)
    assert [r["name"] for r in db.query("PRAGMA table_info(ledger_events)")].count("op_id") == 1
    assert [r["name"] for r in db.query("PRAGMA table_info(ledger_plat)")].count("op_id") == 1
    assert again.operation(1)["dedupe"] == "mig"
    assert again.operations()[0]["credits"] == -5


def test_legacy_plat_op_id_migration_failure_propagates_and_rolls_back(db, monkeypatch):
    _create_legacy_schema(db)
    real = db.execute

    def broken(sql, params=()):
        if sql.lstrip().upper().startswith("ALTER TABLE LEDGER_PLAT"):
            raise sqlite3.OperationalError("simulated migration failure")
        return real(sql, params)

    with monkeypatch.context() as m:
        m.setattr(db, "execute", broken)
        with pytest.raises(sqlite3.OperationalError):
            InventoryLedger(db)
    cols = [r["name"] for r in db.query("PRAGMA table_info(ledger_plat)")]
    assert "op_id" not in cols and "dedupe" not in cols
    # the transaction rolled back; a retry migrates both columns cleanly
    led = InventoryLedger(db)
    cols = [r["name"] for r in db.query("PRAGMA table_info(ledger_plat)")]
    assert cols.count("op_id") == 1 and cols.count("dedupe") == 1
    assert led.has_data() is True


# --------------------------------------------------------------------------- lifecycle
def test_add_plat_negative_delta_and_add_event_keep_their_old_contract(db):
    led = _ledger(db)
    _seed(led)
    row_id = led.add_plat(-20, category="trade", item="X", qty=1, unit_price=20, ts=1010.0)
    assert row_id == 1 and led.balance_now() == 80
    assert [p["delta"] for p in led.wallet_state()["pending"]] == [-20]
    assert db.query_one("SELECT op_id, dedupe FROM ledger_plat WHERE id = ?", (row_id,)) == {
        "op_id": None, "dedupe": None
    }
    assert led.add_event("stack", KUVA, -1, "manual", ts=1011.0) is True
    latest = db.query_one(
        "SELECT op_id, dedupe, reason, source FROM ledger_events ORDER BY id DESC LIMIT 1"
    )
    assert latest == {"op_id": None, "dedupe": None, "reason": "manual", "source": "ee_log"}
    assert led.state()["stack"][KUVA] == 9


def test_clear_removes_operations_keeps_epoch_rule_and_allows_reuse(db):
    led = _ledger(db)
    _seed(led)
    res = led.record_operation(
        "dissolve", inputs=[_stack(KUVA, 1)], credits=5, dedupe="clear-1", ts=1010.0
    )
    assert res["created"] is True and len(led.operations()) == 1
    revision_before = led._revision()
    assert led.has_data() is True
    led.clear()
    assert led.operations() == [] and led.operation(res["id"]) is None
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_operations")["n"] == 0
    assert led._revision() == revision_before + 1
    assert led.has_data() is False
    # operations alone make has_data() true
    db.execute(
        "INSERT INTO ledger_operations (ts, kind, payload, revision) "
        "VALUES (1.0, 'trade', '{}', 0)"
    )
    assert led.has_data() is True
    led.clear()
    assert led.has_data() is False and led._revision() == revision_before + 2
    # the dedupe key is free again after a clear
    led.meta_set("credits", 10)
    led.set_qty(KUVA, 2)
    again = led.record_operation(
        "dissolve", inputs=[_stack(KUVA, 1)], credits=5, dedupe="clear-1", ts=1020.0
    )
    assert again["created"] is True and again["id"] != res["id"]
    assert led._meta()["credits"] == 15 and led.state()["stack"][KUVA] == 1


def test_retention_keeps_operations_and_dedupe_protected_typed_rows(db):
    now = time.mktime((2026, 12, 23, 15, 0, 0, 0, 0, -1))
    day = 86400.0
    cutoff = now - 30 * day
    led = InventoryLedger(db, clock=lambda: now)
    _seed(led, ts=cutoff - 20 * day)
    keep_event = led.record_operation(
        "dissolve",
        inputs=[_stack(KUVA, 1)],
        credits=5,
        dedupe="ret-keep",
        ts=cutoff - 5 * day,
    )
    keep_plat = led.record_operation(
        "npc",
        outputs=[_stack(KUVA, 1)],
        platinum=-10,
        dedupe="ret-keep-plat",
        ts=cutoff - 4 * day,
    )
    prunable = led.record_operation(
        "npc",
        outputs=[_stack(KUVA, 1)],
        ts=cutoff - 3 * day,
    )
    assert led.state()["stack"][KUVA] == 11
    stats = led.history_retention_stats(cutoff)
    assert stats["kept_dedupe_events"] == 2
    assert stats["events_deleted"] == 1
    result = led.prune_history(cutoff)
    assert result["events_deleted"] == 1 and result["plat_deleted"] == 0
    assert [op["id"] for op in led.operations()] == [
        prunable["id"], keep_plat["id"], keep_event["id"]
    ]
    event_rows = db.query("SELECT id, op_id, dedupe FROM ledger_events ORDER BY id")
    assert len(event_rows) == 2
    assert all(row["dedupe"] is not None for row in event_rows)
    assert {row["op_id"] for row in event_rows} == {keep_event["id"], keep_plat["id"]}
    plat_rows = db.query("SELECT op_id, dedupe FROM ledger_plat")
    assert plat_rows == [{"op_id": keep_plat["id"], "dedupe": "typed:ret-keep-plat:plat"}]
    # state/snapshot and the operation audit survive retention unchanged
    assert led.state()["stack"][KUVA] == 11
    assert led.to_snapshot().platinum == 90
    assert len(led.operation_events(keep_event["id"])) == 1
    assert led.operation(prunable["id"])["kind"] == "npc"
    # the next typed op still works on the pruned book
    next_op = led.record_operation(
        "npc", inputs=[_stack(KUVA, 1)], credits=1, dedupe="after-prune", ts=now - 10
    )
    assert next_op["created"] is True and led.state()["stack"][KUVA] == 10
