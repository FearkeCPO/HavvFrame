"""Stage 11: manual profile/currency reconciliation (LedgerX) — core guarantees.

Covers the five allowed fields only (platinum, credits, ducats, endo,
player_level): token values/per-field provenance/global event_hi/epoch, the
terminal platinum anchor semantics with pending classification, per-field
scalars_v1 provenance, rollback, clear and strict isolation.
"""
from __future__ import annotations

import json
import sqlite3
import time

import pytest

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import (
    PROFILE_RECONCILE_MAX,
    PROFILE_RECONCILE_META_KEY,
    SCALARS_META_KEY,
    WALLET_META_KEY,
    WALLET_VERSION,
    InventoryLedger,
    ProfileReconcileConflict,
    ProfileReconcileValidationError,
)

#: a realistic report clock: small test timestamps would fall before the epoch
#: in a 14-day report window on Windows (mktime overflow).
_NOW = time.mktime((2026, 12, 23, 15, 0, 0, 0, 0, -1))

STACK_REF = "/Lotus/Types/Items/MiscItems/Kuva"
EQUIP_REF = "/Lotus/Types/Items/Suits/Excalibur"
MOD10 = "/Lotus/Upgrades/Mods/Warframe/DualStat/CorruptedPowerEfficiencyWarframe"
INVENTORY_TABLES = (
    "inventory_stacks",
    "inventory_equipment",
    "inventory_mastery",
    "inventory_pending",
    "inventory_pending_counts",
    "inventory_upgrades",
    "inventory_upgrade_levels",
    "inventory_meta",
)
FIELDS = ("platinum", "credits", "ducats", "endo", "player_level")


def _make(tmp_path, catalog_path, now=_NOW):
    db = Database(tmp_path / "ledger-profile-reconcile.sqlite", catalog_path=catalog_path)
    clock = {"now": float(now)}
    ledger = InventoryLedger(db, clock=lambda: clock["now"])
    return db, ledger, clock


def _snap(*, platinum=100, credits=500, ducats=30, endo=5, mastery_xp=900,
          player_level=3, avatar="avatar-a"):
    snap = InventorySnapshot()
    snap.stacks = {STACK_REF: 7}
    snap.equipment = {EQUIP_REF: 2}
    snap.upgrades = {MOD10: 2}
    snap.upgrade_levels = {MOD10: {5: 2}}
    snap.mastery = {"/Lotus/Mastery/Excalibur": 100}
    snap.pending = {"/Lotus/Recipe/Gun": 111}
    snap.pending_counts = {"/Lotus/Recipe/Gun": 2}
    snap.credits = credits
    snap.platinum = platinum
    snap.ducats = ducats
    snap.endo = endo
    snap.mastery_xp = mastery_xp
    snap.player_level = player_level
    snap.avatar_id = avatar
    return snap


def _seed(ledger, *, ts=10.0, **kwargs):
    ledger.apply_snapshot(_snap(**kwargs), "alecaframe", ts=ts)


def _dump(db):
    return {
        "state": db.query(
            "SELECT section, ref, qty, updated_at FROM ledger_state ORDER BY section, ref"
        ),
        "events": db.query(
            "SELECT id, ts, section, ref, delta, reason, source, detail, dedupe, resolved, rank "
            "FROM ledger_events ORDER BY id"
        ),
        "meta": db.query("SELECT key, value FROM ledger_meta ORDER BY key"),
        "plat": db.query(
            "SELECT id, ts, delta, category, item, qty, unit_price, source, note, dedupe "
            "FROM ledger_plat ORDER BY id"
        ),
        "balance": db.query("SELECT id, ts, balance, source FROM ledger_balance ORDER BY id"),
        "ranks": db.query(
            "SELECT ref, rank, qty, updated_at FROM ledger_upgrade_ranks ORDER BY ref, rank"
        ),
        "revision": db.query("SELECT id, revision FROM ledger_revision ORDER BY id"),
        "inventory": {t: db.query(f"SELECT * FROM {t}") for t in INVENTORY_TABLES},
        "wf_tables": [
            str(r["name"])
            for r in db.query(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'wf_%' ORDER BY name"
            )
        ],
        "user_version": db.query_one("PRAGMA user_version"),
    }


def _meta(ledger):
    return ledger._meta()


def _token(ledger):
    tok = ledger.profile_reconcile_token()
    return tok, tok["values"], tok["epoch"], tok["event_hi"], tok["session_id"]


def _commit(ledger, tok, targets, **kw):
    kw.setdefault("expected_provenance", tok["provenance"])
    return ledger.reconcile_profile(
        tok["values"], targets, tok["event_hi"], revision=tok["epoch"],
        session_id=tok["session_id"], **kw
    )


# --------------------------------------------------------------------------- token/provenance
def test_token_known_values_provenance_and_read_only(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    before = _dump(db)
    tok = led.profile_reconcile_token()
    assert set(tok["values"]) == set(FIELDS)
    assert tok["values"] == {"platinum": 100, "credits": 500, "ducats": 30, "endo": 5,
                             "player_level": 3}
    assert set(tok["provenance"]) == set(FIELDS)
    for field in ("credits", "ducats", "endo", "player_level"):
        assert tok["provenance"][field] == {
            "as_of": 10.0, "source": "snapshot", "confidence": "exact",
        }
    assert tok["provenance"]["platinum"] == {
        "as_of": 10.0, "source": "snapshot", "confidence": "exact",
    }
    assert tok["wallet_state"]["amount"] == 100
    assert tok["event_hi"] == 0
    assert tok["epoch"] == tok["revision"] == 1
    assert isinstance(tok["session_id"], str) and len(tok["session_id"]) == 32
    assert "mastery_xp" not in tok["values"]
    assert "avatar_id" not in tok["values"]
    # token is a pure read: nothing but the autoincrement-independent state changed
    assert _dump(db) == before
    assert led.profile_reconcile_status() is None


def test_token_unknowns_are_none_not_zero(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    tok = led.profile_reconcile_token()
    assert tok["values"] == {f: None for f in FIELDS}
    for field in FIELDS:
        assert tok["provenance"][field]["confidence"] == "unknown"
        assert tok["provenance"][field]["as_of"] is None
    assert tok["wallet_state"]["amount"] is None
    assert tok["event_hi"] == 0 and tok["epoch"] == 0
    # confirming one unknown field works and leaves the others unknown
    res = _commit(led, tok, {"credits": 0})
    assert res["checked_fields"] == ["credits"]
    assert res["changed_fields"] == ["credits"]  # None → 0 is a real change
    snap = led.to_snapshot()
    assert snap.credits == 0 and snap.platinum is None and snap.ducats is None
    tok2 = led.profile_reconcile_token()
    assert tok2["values"] == {"platinum": None, "credits": 0, "ducats": None,
                              "endo": None, "player_level": None}
    # omitted unknowns stay unknown
    _commit(led, tok2, {"credits": 7})
    assert led.profile_reconcile_token()["values"]["ducats"] is None


def test_scalar_reconcile_updates_value_provenance_and_keeps_everything_else(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    snap0 = led.to_snapshot()
    assert snap0.scalars_v1["credits"] == {
        "as_of": 10.0, "source": "snapshot", "confidence": "exact",
    }
    report_before = led.platinum_report(now=_NOW)
    tok = led.profile_reconcile_token()
    events_before = db.query("SELECT * FROM ledger_events ORDER BY id")
    plat_before = db.query("SELECT * FROM ledger_plat ORDER BY id")
    balance_before = db.query("SELECT * FROM ledger_balance ORDER BY id")
    ranks_before = db.query("SELECT * FROM ledger_upgrade_ranks ORDER BY ref, rank")
    state_before = db.query("SELECT * FROM ledger_state ORDER BY section, ref")
    clock["now"] = 2000.0
    res = _commit(led, tok, {"credits": 2**31 + 5, "ducats": 44, "player_level": 9})
    assert res["checked_fields"] == ["credits", "ducats", "player_level"]
    assert set(res["changed_fields"]) == {"credits", "ducats", "player_level"}
    assert res["scope"] == "profile_numeric" and res["source"] == "manual_reconcile"
    assert res["revision"] == 2 and res["confirmed_at"] == 2000.0
    assert res["session_id"] == tok["session_id"]
    meta = _meta(led)
    assert meta["credits"] == 2**31 + 5 and meta["ducats"] == 44 and meta["player_level"] == 9
    assert meta["endo"] == 5  # not in targets: unchanged
    prov = meta[SCALARS_META_KEY]
    for f in ("credits", "ducats", "player_level"):
        assert prov[f] == {"as_of": 2000.0, "source": "manual_reconcile",
                           "confidence": "exact"}
    assert prov["endo"] == {"as_of": 10.0, "source": "snapshot", "confidence": "exact"}
    # mastery_xp read-only, avatar/exp/loadout untouched
    assert meta["mastery_xp"] == 900
    assert prov["mastery_xp"] == {"as_of": 10.0, "source": "snapshot",
                                  "confidence": "exact"}
    assert meta["avatar_id"] == "avatar-a"
    # platinum NOT in targets: wallet/conflict/history/meta watermark untouched
    assert meta["platinum"] == 100
    assert db.query("SELECT * FROM ledger_balance ORDER BY id") == balance_before
    assert db.query("SELECT * FROM ledger_plat ORDER BY id") == plat_before
    # no journal rows, no state/rank changes
    assert db.query("SELECT * FROM ledger_events ORDER BY id") == events_before
    assert db.query("SELECT * FROM ledger_state ORDER BY section, ref") == state_before
    assert db.query("SELECT * FROM ledger_upgrade_ranks ORDER BY ref, rank") == ranks_before
    # wallet state untouched
    assert led.wallet_state()["amount"] == 100
    assert led.wallet_state()["anchor"]["source"] == "alecaframe"
    # snapshot carries the manual scalars + per-field provenance
    snap = led.to_snapshot()
    assert snap.credits == 2**31 + 5 and snap.ducats == 44 and snap.player_level == 9
    assert snap.endo == 5
    assert snap.scalars_v1["credits"]["source"] == "manual_reconcile"
    assert snap.scalars_v1["credits"]["as_of"] == 2000.0
    assert snap.scalars_v1["endo"]["source"] == "snapshot"
    assert snap.platinum == 100 and snap.platinum_source == "snapshot"
    rep = led.platinum_report(now=_NOW)
    assert rep["today"]["earned"] == report_before["today"]["earned"]
    assert rep["today"]["spent"] == report_before["today"]["spent"]
    assert rep["balance_now"] == 100
    assert led.profile_reconcile_status()["revision"] == 2
    assert db.query_one("PRAGMA user_version") == _dump(db)["user_version"]
    # isolation tables unchanged
    for t in INVENTORY_TABLES:
        assert db.query(f"SELECT * FROM {t}") == []


def test_same_numbers_still_refresh_provenance_confirmation_and_epoch(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    tok = led.profile_reconcile_token()
    clock["now"] = 2000.0
    res = _commit(led, tok, {"credits": 500, "player_level": 3})
    assert res["checked_fields"] == ["credits", "player_level"]
    assert res["changed_fields"] == []  # same numbers are still a manual confirmation
    assert res["revision"] == 2
    meta = _meta(led)
    assert meta[SCALARS_META_KEY]["credits"] == {
        "as_of": 2000.0, "source": "manual_reconcile", "confidence": "exact",
    }
    assert meta[SCALARS_META_KEY]["player_level"]["source"] == "manual_reconcile"
    # other fields keep their snapshot provenance
    assert meta[SCALARS_META_KEY]["ducats"]["source"] == "snapshot"
    assert led.profile_reconcile_status()["changed_fields"] == []
    # no events and epoch advanced
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 0
    assert led._revision() == 2
    # manual as_of survives a re-read
    tok2 = led.profile_reconcile_token()
    assert tok2["provenance"]["credits"]["source"] == "manual_reconcile"
    assert tok2["provenance"]["credits"]["as_of"] == 2000.0
    assert tok2["provenance"]["ducats"]["source"] == "snapshot"
    # a second identical confirm refreshes as_of again
    clock["now"] = 3000.0
    _commit(led, tok2, {"credits": 500})
    assert _meta(led)[SCALARS_META_KEY]["credits"]["as_of"] == 3000.0
    assert led._revision() == 3


# --------------------------------------------------------------------------- platinum anchor semantics
def test_manual_platinum_full_prefix_confirm_anchor_exactly(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led, ts=_NOW - 300)
    id1 = led.add_plat(25, "trade", "X", 1, 25, source="wfmarket", ts=_NOW - 200)
    id2 = led.add_plat(-10, "purchase", "Y", 1, 10, source="manual", ts=_NOW - 100)
    assert led.wallet_state()["amount"] == 115
    plat_rows = db.query("SELECT * FROM ledger_plat ORDER BY id")
    events_before = db.query("SELECT * FROM ledger_events ORDER BY id")
    balance_before = db.query("SELECT * FROM ledger_balance ORDER BY id")
    report_before = led.platinum_report(now=_NOW)
    tok = led.profile_reconcile_token()
    assert tok["wallet_state"]["pending_net"] == 15 and len(tok["wallet_state"]["pending"]) == 2
    res = _commit(led, tok, {"platinum": 115})
    assert res["checked_fields"] == ["platinum"]
    assert res["changed_fields"] == []  # same number, but anchor/provenance refreshed
    assert res["revision"] == led._revision()
    assert "unconfirmed" not in res and "unconfirmed_plat_ids" not in res
    wallet = led.wallet_state()
    assert wallet["amount"] == 115
    assert wallet["anchor"] == {"amount": 115, "ts": _NOW, "source": "manual_reconcile"}
    assert wallet["pending"] == [] and wallet["conflict"] is None
    assert wallet["source"] == "manual_reconcile" and wallet["confidence"] == "exact"
    raw_wallet = _meta(led)[WALLET_META_KEY]
    assert raw_wallet == {
        "version": 1,
        "anchor": {"amount": 115, "ts": _NOW, "source": "manual_reconcile"},
        "pending": [], "conflict": None,
    }
    # one new ledger_balance anchor, ledger_plat/events untouched
    balance_after = db.query("SELECT * FROM ledger_balance ORDER BY id")
    assert balance_after[:len(balance_before)] == balance_before
    assert len(balance_after) == len(balance_before) + 1
    assert balance_after[-1]["ts"] == _NOW
    assert balance_after[-1]["balance"] == 115
    assert balance_after[-1]["source"] == "manual_reconcile"
    assert db.query("SELECT * FROM ledger_plat ORDER BY id") == plat_rows
    assert [r["id"] for r in plat_rows] == [id1, id2]
    assert db.query("SELECT * FROM ledger_events ORDER BY id") == events_before
    # snapshot watermark (snapshot absolute/ts/fetched_at) not touched
    meta = _meta(led)
    assert meta["platinum"] == 100 and meta["ts"] == _NOW - 300
    # report: earned/spent unchanged; balance now the anchor; correction unexplained
    rep = led.platinum_report(now=_NOW)
    assert rep["today"]["earned"] == report_before["today"]["earned"]
    assert rep["today"]["spent"] == report_before["today"]["spent"]
    assert rep["balance_now"] == 115
    assert rep["today"]["balance_end"] == 115
    assert rep["today"]["balance_delta"] == 15
    assert rep["today"]["unexplained"] == 0
    # snapshot carries manual source (never "snapshot") / exact confidence
    snap = led.to_snapshot()
    assert snap.platinum == 115 and snap.platinum_source == "manual_reconcile"
    assert snap.platinum_confidence == "exact"
    assert snap.platinum_as_of == _NOW
    assert snap.wallet_conflict is False
    # new pending after the manual anchor resumes normal overlay logic
    led.add_plat(5, ts=_NOW + 10)
    view = led.wallet_state()
    assert view["amount"] == 120 and view["source"] == "manual_reconcile+pending"
    assert view["confidence"] == "derived"


def test_manual_platinum_partial_prefix_records_unconfirmed_tail(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led, ts=_NOW - 400)
    id1 = led.add_plat(10, ts=_NOW - 300)
    id2 = led.add_plat(20, ts=_NOW - 200)
    id3 = led.add_plat(-5, ts=_NOW - 100)
    rows_before = db.query("SELECT * FROM ledger_plat ORDER BY id")
    tok = led.profile_reconcile_token()
    res = _commit(led, tok, {"platinum": 110})  # first delta proven, tail not
    assert res["unconfirmed_plat_ids"] == [id2, id3]
    assert [e["id"] for e in res["unconfirmed"]] == [id2, id3]
    assert [e["delta"] for e in res["unconfirmed"]] == [20, -5]
    wallet = led.wallet_state()
    assert wallet["amount"] == 110
    assert wallet["pending"] == [] and wallet["conflict"] is None
    assert wallet["anchor"] == {"amount": 110, "ts": _NOW, "source": "manual_reconcile"}
    assert db.query("SELECT * FROM ledger_plat ORDER BY id") == rows_before
    status = led.profile_reconcile_status()
    assert status["unconfirmed_plat_ids"] == [id2, id3]
    assert [e["delta"] for e in status["unconfirmed"]] == [20, -5]
    # report earned/spent count ledger_plat only, unaffected by the manual anchor
    rep = led.platinum_report(now=_NOW)
    assert rep["today"]["earned"] == 30 and rep["today"]["spent"] == 5
    # tail never comes back into the live balance
    assert led.balance_now() == 110


def test_manual_platinum_ambiguous_prefix_becomes_unconfirmed(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    id1 = led.add_plat(10, ts=10.0)
    id2 = led.add_plat(-10, ts=12.0)
    assert led.wallet_state()["amount"] == 100
    clock["now"] = 2000.0
    tok = led.profile_reconcile_token()
    res = _commit(led, tok, {"platinum": 100})
    assert res["unconfirmed_plat_ids"] == [id1, id2]
    wallet = led.wallet_state()
    assert wallet["amount"] == 100 and wallet["pending"] == [] and wallet["conflict"] is None
    assert wallet["anchor"]["source"] == "manual_reconcile"
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 2


def test_manual_platinum_clears_mismatch_conflict_and_keeps_conflict_pending(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    pid = led.add_plat(10, ts=10.0)
    led.apply_snapshot(_snap(platinum=150), "alecaframe", ts=20.0)
    view = led.wallet_state()
    assert view["conflict"]["reason"] == "mismatch" and view["amount"] == 150
    assert view["pending"] == []
    assert [e["id"] for e in view["conflict"]["pending"]] == [pid]
    clock["now"] = 2000.0
    tok = led.profile_reconcile_token()
    res = _commit(led, tok, {"platinum": 160})
    assert res["unconfirmed_plat_ids"] == [pid]
    assert res["unconfirmed"][0]["delta"] == 10
    wallet = led.wallet_state()
    assert wallet["amount"] == 160 and wallet["pending"] == [] and wallet["conflict"] is None
    assert wallet["anchor"]["amount"] == 160 and wallet["anchor"]["source"] == "manual_reconcile"
    tok2 = led.profile_reconcile_token()
    assert tok2["wallet_state"]["conflict"] is None


def test_manual_platinum_clears_no_anchor_wallet(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    led.meta_set(
        WALLET_META_KEY,
        {"version": 1, "anchor": None, "pending": [
            {"id": 7, "delta": 5, "ts": 10.0, "source": "manual"}
        ], "conflict": None},
    )
    tok = led.profile_reconcile_token()
    assert tok["values"]["platinum"] is None
    assert tok["wallet_state"]["amount"] is None
    clock["now"] = 2000.0
    res = _commit(led, tok, {"platinum": 100})
    assert res["unconfirmed_plat_ids"] == [7]
    wallet = led.wallet_state()
    assert wallet["amount"] == 100 and wallet["pending"] == [] and wallet["conflict"] is None
    assert wallet["anchor"] == {"amount": 100, "ts": 2000.0, "source": "manual_reconcile"}
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1


def test_manual_platinum_replaces_invalid_wallet(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    led.meta_set(WALLET_META_KEY, {"version": 99, "anchor": "broken"})
    view = led.wallet_state()
    assert view["conflict"]["reason"] == "invalid_wallet" and view["amount"] is None
    tok = led.profile_reconcile_token()
    assert tok["values"]["platinum"] is None
    clock["now"] = 2000.0
    res = _commit(led, tok, {"platinum": 42})
    assert "unconfirmed" not in res and "unconfirmed_plat_ids" not in res
    wallet = led.wallet_state()
    assert wallet["amount"] == 42 and wallet["pending"] == [] and wallet["conflict"] is None
    assert wallet["anchor"] == {"amount": 42, "ts": 2000.0, "source": "manual_reconcile"}
    assert wallet["source"] == "manual_reconcile" and wallet["confidence"] == "exact"
    assert "pending" not in view["conflict"]  # nothing readable to preserve
    assert _meta(led)[WALLET_META_KEY] == {
        "version": 1,
        "anchor": {"amount": 42, "ts": 2000.0, "source": "manual_reconcile"},
        "pending": [], "conflict": None,
    }
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1


def test_invalid_wallet_readable_pending_saved_as_unconfirmed(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    led.meta_set(
        WALLET_META_KEY,
        {
            "version": WALLET_VERSION,
            "anchor": {"amount": "broken", "ts": 10.0, "source": "seed"},
            "pending": [
                {"id": 41, "delta": 10, "ts": 11.0, "source": "wfmarket"},
                {"id": 42, "delta": -3, "ts": 12.0, "source": "manual"},
                {"delta": "garbage"},  # unreadable element: skipped, not fatal
                "not-an-entry",  # unreadable element: skipped
            ],
            "conflict": None,
        },
    )
    view = led.wallet_state()
    assert view["conflict"]["reason"] == "invalid_wallet"
    assert view["amount"] is None and view["pending"] == []  # never in the overlay
    assert [p["id"] for p in view["conflict"]["pending"]] == [41, 42]
    assert [p["delta"] for p in view["conflict"]["pending"]] == [10, -3]
    tok = led.profile_reconcile_token()
    assert tok["values"]["platinum"] is None
    assert [p["id"] for p in tok["wallet_state"]["conflict"]["pending"]] == [41, 42]
    clock["now"] = 2000.0
    res = _commit(led, tok, {"platinum": 100})
    assert res["unconfirmed_plat_ids"] == [41, 42]
    assert [e["delta"] for e in res["unconfirmed"]] == [10, -3]
    wallet = led.wallet_state()
    assert wallet["amount"] == 100 and wallet["pending"] == [] and wallet["conflict"] is None
    assert wallet["anchor"] == {"amount": 100, "ts": 2000.0, "source": "manual_reconcile"}
    # no ledger_plat rows are created/changed by the manual confirmation
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 0
    status = led.profile_reconcile_status()
    assert status["unconfirmed_plat_ids"] == [41, 42]


def test_unconfirmed_history_is_merged_across_confirmations(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    id1 = led.add_plat(10, ts=10.0)
    id2 = led.add_plat(20, ts=11.0)
    id3 = led.add_plat(-5, ts=12.0)
    tok = led.profile_reconcile_token()
    res = _commit(led, tok, {"platinum": 110})
    assert res["unconfirmed_plat_ids"] == [id2, id3]
    # a later confirmation WITHOUT platinum must not erase the unconfirmed history
    tok2 = led.profile_reconcile_token()
    res2 = _commit(led, tok2, {"credits": 700})
    assert res2["checked_fields"] == ["credits"]
    assert res2["unconfirmed_plat_ids"] == [id2, id3]
    assert [e["delta"] for e in res2["unconfirmed"]] == [20, -5]
    status = led.profile_reconcile_status()
    assert status["unconfirmed_plat_ids"] == [id2, id3]
    assert [e["id"] for e in status["unconfirmed"]] == [id2, id3]
    # a new platinum confirmation appends its own tail to the same history
    id4 = led.add_plat(7, ts=13.0)
    id5 = led.add_plat(9, ts=14.0)
    tok3 = led.profile_reconcile_token()
    assert tok3["values"]["platinum"] == 126
    res3 = _commit(led, tok3, {"platinum": 117})  # 110 + 7 confirmed, tail [id5]
    assert res3["unconfirmed_plat_ids"] == [id2, id3, id5]
    assert [e["delta"] for e in res3["unconfirmed"]] == [20, -5, 9]
    assert led.wallet_state()["amount"] == 117
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 5
    assert sorted(r["id"] for r in led.plat_tx(limit=10)) == sorted([id1, id2, id3, id4, id5])


def test_manual_platinum_omitted_keeps_wallet_and_conflict(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    led.add_plat(10, ts=10.0)
    led.apply_snapshot(_snap(platinum=150), "alecaframe", ts=20.0)
    before_wallet = db.query_one(
        "SELECT value FROM ledger_meta WHERE key = ?", (WALLET_META_KEY,)
    )
    before_balance = db.query("SELECT * FROM ledger_balance ORDER BY id")
    clock["now"] = 2000.0
    tok = led.profile_reconcile_token()
    res = _commit(led, tok, {"credits": 700})
    assert res["checked_fields"] == ["credits"]
    assert db.query_one(
        "SELECT value FROM ledger_meta WHERE key = ?", (WALLET_META_KEY,)
    ) == before_wallet
    assert db.query("SELECT * FROM ledger_balance ORDER BY id") == before_balance
    view = led.wallet_state()
    assert view["conflict"]["reason"] == "mismatch" and view["amount"] == 150
    assert len(view["conflict"]["pending"]) == 1


def test_manual_platinum_same_anchor_number_refreshes_anchor(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    clock["now"] = 2000.0
    tok = led.profile_reconcile_token()
    res = _commit(led, tok, {"platinum": 100})
    assert res["changed_fields"] == []  # same number: anchor source is still refreshed
    assert res["revision"] == 2
    tok2 = led.profile_reconcile_token()
    clock["now"] = 3000.0
    res2 = _commit(led, tok2, {"platinum": 100})
    assert res2["changed_fields"] == []  # already manual, same number, no pending/conflict
    assert res2["revision"] == 3
    assert led.wallet_state()["anchor"]["ts"] == 3000.0
    bal = db.query("SELECT ts, balance, source FROM ledger_balance ORDER BY id")
    assert [b["source"] for b in bal] == ["alecaframe", "manual_reconcile", "manual_reconcile"]


# --------------------------------------------------------------------------- validation / conflicts
@pytest.mark.parametrize(
    "targets",
    [
        {},
        {"mastery_xp": 5},
        {"avatar_id": "x"},
        {"unknown": 1},
        {"platinum": True},
        {"platinum": False},
        {"credits": -1},
        {"credits": 1.5},
        {"credits": 5.0},
        {"credits": "5"},
        {"credits": None},
        {"credits": 2**63},
        {"credits": 10**30},
        {"platinum": [1]},
    ],
)
def test_invalid_targets_are_rejected_without_changes(tmp_path, catalog_path, targets):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    tok = led.profile_reconcile_token()
    before = _dump(db)
    with pytest.raises(ProfileReconcileValidationError):
        led.reconcile_profile(tok["values"], targets, tok["event_hi"],
                              revision=tok["epoch"], session_id=tok["session_id"],
                              expected_provenance=tok["provenance"])
    assert _dump(db) == before


def test_invalid_expected_event_hi_revision_are_rejected(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    tok = led.profile_reconcile_token()
    before = _dump(db)
    with pytest.raises(ProfileReconcileValidationError):
        led.reconcile_profile("nope", {"credits": 1}, tok["event_hi"], revision=tok["epoch"])
    with pytest.raises(ProfileReconcileValidationError):
        led.reconcile_profile({"mastery_xp": 1}, {"credits": 1}, tok["event_hi"],
                              revision=tok["epoch"], expected_provenance=tok["provenance"])
    with pytest.raises(ProfileReconcileValidationError):
        led.reconcile_profile(tok["values"], {"credits": 1}, True, revision=tok["epoch"],
                              expected_provenance=tok["provenance"])
    with pytest.raises(ProfileReconcileValidationError):
        led.reconcile_profile(tok["values"], {"credits": 1}, tok["event_hi"], revision=-1,
                              expected_provenance=tok["provenance"])
    # provenance is a REQUIRED part of the contract: no silent provenance-less commit
    with pytest.raises(ProfileReconcileValidationError):
        led.reconcile_profile(tok["values"], {"credits": 1}, tok["event_hi"],
                              revision=tok["epoch"])
    with pytest.raises(ProfileReconcileValidationError):
        led.reconcile_profile(tok["values"], {"credits": 1}, tok["event_hi"],
                              revision=tok["epoch"], expected_provenance=None)
    assert _dump(db) == before


def test_max_63bit_values_accepted(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    tok = led.profile_reconcile_token()
    res = _commit(led, tok, {"credits": PROFILE_RECONCILE_MAX, "ducats": 0})
    assert res["changed_fields"] == ["credits", "ducats"]
    snap = led.to_snapshot()
    assert snap.credits == PROFILE_RECONCILE_MAX and snap.ducats == 0
    assert _meta(led)[SCALARS_META_KEY]["credits"]["source"] == "manual_reconcile"


def test_conflicts_on_value_event_hi_epoch_or_clear(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    tok = led.profile_reconcile_token()
    # value changed
    led.apply_snapshot(_snap(credits=501), "alecaframe", ts=11.0)
    before = _dump(db)
    with pytest.raises(ProfileReconcileConflict):
        _commit(led, tok, {"credits": 777})
    assert _dump(db) == before
    # new token, then a no-value event moved event_hi only
    tok = led.profile_reconcile_token()
    assert led.add_event("stack", STACK_REF, 1, "manual")
    before = _dump(db)
    with pytest.raises(ProfileReconcileConflict):
        _commit(led, tok, {"credits": 777})
    assert _dump(db) == before
    # new token, then an event-less epoch bump (acknowledge-free snapshot with same values)
    tok = led.profile_reconcile_token()
    led.apply_snapshot(_snap(credits=501), "alecaframe", ts=12.0)
    before = _dump(db)
    with pytest.raises(ProfileReconcileConflict):
        _commit(led, tok, {"credits": 777})
    assert _dump(db) == before
    # token from before clear → conflict after clear bumped the epoch
    tok = led.profile_reconcile_token()
    led.clear()
    before = _dump(db)
    with pytest.raises(ProfileReconcileConflict):
        _commit(led, tok, {"credits": 777})
    assert _dump(db) == before
    # fresh token after clear works
    tok = led.profile_reconcile_token()
    res = _commit(led, tok, {"credits": 777})
    assert res["checked_fields"] == ["credits"] and led._revision() > 0


def test_strict_status_rejects_foreign_scope_or_source(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    tok = led.profile_reconcile_token()
    _commit(led, tok, {"credits": 100})
    raw = json.loads(db.query_one(
        "SELECT value FROM ledger_meta WHERE key = ?", (PROFILE_RECONCILE_META_KEY,)
    )["value"])
    raw["scope"] = "equip"
    led.meta_set(PROFILE_RECONCILE_META_KEY, raw)
    assert led.profile_reconcile_status() is None
    raw["scope"] = "profile_numeric"
    raw["source"] = "snapshot"
    led.meta_set(PROFILE_RECONCILE_META_KEY, raw)
    assert led.profile_reconcile_status() is None
    raw["source"] = "manual_reconcile"
    raw["confirmed_at"] = "garbage"
    led.meta_set(PROFILE_RECONCILE_META_KEY, raw)
    assert led.profile_reconcile_status() is None


# --------------------------------------------------------------------------- rollback / isolation / lifecycle
@pytest.mark.parametrize("where", ["meta", "scalars", "wallet", "balance", "revision"])
def test_failed_write_rolls_back_everything(tmp_path, catalog_path, monkeypatch, where):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    led.add_plat(10, ts=10.0)
    tok = led.profile_reconcile_token()
    before = _dump(db)

    real_set_meta = led._set_meta
    real_save_wallet = led._save_wallet
    real_execute = db.execute
    real_bump = led._bump_revision

    def boom(*_a, **_k):
        raise sqlite3.OperationalError(f"injected {where} failure")

    if where == "meta":
        def failing_set_meta(**values):
            if PROFILE_RECONCILE_META_KEY in values:
                raise sqlite3.OperationalError("injected meta failure")
            return real_set_meta(**values)
        monkeypatch.setattr(led, "_set_meta", failing_set_meta)
    elif where == "scalars":
        def failing_set_meta(**values):
            if SCALARS_META_KEY in values:
                raise sqlite3.OperationalError("injected scalars failure")
            return real_set_meta(**values)
        monkeypatch.setattr(led, "_set_meta", failing_set_meta)
    elif where == "wallet":
        monkeypatch.setattr(led, "_save_wallet", boom)
    elif where == "balance":
        def failing_execute(sql, params=()):
            if "INSERT INTO ledger_balance" in sql:
                raise sqlite3.OperationalError("injected balance failure")
            return real_execute(sql, params)
        monkeypatch.setattr(db, "execute", failing_execute)
    else:
        monkeypatch.setattr(led, "_bump_revision", boom)

    with pytest.raises(sqlite3.OperationalError):
        _commit(led, tok, {"credits": 999, "platinum": 150})
    assert _dump(db) == before
    # the session token is still usable after a rolled-back failure (core-level)
    assert led.wallet_state()["amount"] == 110
    assert led.wallet_state()["pending"][0]["delta"] == 10
    assert _meta(led)["credits"] == 500
    assert led.profile_reconcile_status() is None


def test_clear_removes_confirmation_values_wallet_and_bumps_epoch(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    tok = led.profile_reconcile_token()
    _commit(led, tok, {"credits": 800, "platinum": 130})
    assert led.profile_reconcile_status() is not None
    assert SCALARS_META_KEY in _meta(led)
    rev = led._revision()
    led.clear()
    assert led._revision() == rev + 1
    assert led.profile_reconcile_status() is None
    assert led.profile_reconcile_token()["values"] == {f: None for f in FIELDS}
    meta_keys = {str(r["key"]) for r in db.query("SELECT key FROM ledger_meta")}
    assert PROFILE_RECONCILE_META_KEY not in meta_keys
    assert SCALARS_META_KEY not in meta_keys
    assert WALLET_META_KEY not in meta_keys
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 0


def test_apply_snapshot_none_keeps_manual_and_non_none_overwrites_provenance(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    tok = led.profile_reconcile_token()
    _commit(led, tok, {"credits": 999, "endo": 77, "player_level": 9})
    clock["now"] = 2000.0
    # all scalars None, no platinum: manual values and their provenance survive
    snap = InventorySnapshot()
    snap.stacks = {STACK_REF: 7}
    led.apply_snapshot(snap, "alecaframe", ts=20.0)
    s = led.to_snapshot()
    assert s.credits == 999 and s.endo == 77 and s.player_level == 9
    assert s.platinum == 100
    prov = _meta(led)[SCALARS_META_KEY]
    assert prov["credits"]["source"] == "manual_reconcile"
    assert prov["credits"]["as_of"] == _NOW
    assert prov["mastery_xp"]["source"] == "snapshot"
    # a fresh non-None snapshot value replaces the manual one + provenance
    clock["now"] = 3000.0
    led.apply_snapshot(
        _snap(platinum=None, credits=123, ducats=None, endo=8, mastery_xp=None,
              player_level=None),
        "alecaframe", ts=30.0,
    )
    s2 = led.to_snapshot()
    assert s2.credits == 123 and s2.endo == 8
    assert s2.ducats == 30 and s2.mastery_xp == 900 and s2.player_level == 9
    prov2 = _meta(led)[SCALARS_META_KEY]
    assert prov2["credits"] == {"as_of": 30.0, "source": "snapshot",
                                "confidence": "exact"}
    assert prov2["endo"] == {"as_of": 30.0, "source": "snapshot",
                             "confidence": "exact"}
    assert prov2["ducats"]["source"] == "snapshot"
    assert prov2["player_level"]["source"] == "manual_reconcile"
    assert prov2["mastery_xp"]["source"] == "snapshot"
    # to_snapshot scalars_v1 reflects the overwrite
    assert s2.scalars_v1["credits"]["source"] == "snapshot"
    assert s2.scalars_v1["player_level"]["source"] == "manual_reconcile"


def test_manual_reconcile_does_not_touch_mastery_or_journal_or_inventory(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    led.add_event("stack", STACK_REF, 1, "manual")
    tok = led.profile_reconcile_token()
    events_before = db.query("SELECT * FROM ledger_events ORDER BY id")
    state_before = db.query("SELECT * FROM ledger_state ORDER BY section, ref")
    inventory_before = _dump(db)["inventory"]
    mast_value = _meta(led)["mastery_xp"]
    mast_prov = _meta(led)[SCALARS_META_KEY]["mastery_xp"]
    res = _commit(led, tok, {"credits": 1, "ducats": 2, "endo": 3, "player_level": 4,
                             "platinum": 500})
    assert set(res["checked_fields"]) == set(FIELDS)
    assert db.query("SELECT * FROM ledger_events ORDER BY id") == events_before
    assert db.query("SELECT * FROM ledger_state ORDER BY section, ref") == state_before
    assert _dump(db)["inventory"] == inventory_before
    assert _meta(led)["mastery_xp"] == mast_value
    assert _meta(led)[SCALARS_META_KEY]["mastery_xp"] == mast_prov
    assert _meta(led)["avatar_id"] == "avatar-a"
    assert "unconfirmed_plat_ids" not in res


def test_pending_and_wallet_only_touched_when_platinum_in_targets(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    pid = led.add_plat(10, ts=10.0)
    tok = led.profile_reconcile_token()
    wallet_before = _meta(led)[WALLET_META_KEY]
    balance_before = db.query("SELECT * FROM ledger_balance ORDER BY id")
    res = _commit(led, tok, {"endo": 42})
    assert res["checked_fields"] == ["endo"]
    assert _meta(led)[WALLET_META_KEY] == wallet_before
    assert db.query("SELECT * FROM ledger_balance ORDER BY id") == balance_before
    assert [p["id"] for p in led.wallet_state()["pending"]] == [pid]
    # now confirm platinum too: wallet is anchored and tail classified
    tok2 = led.profile_reconcile_token()
    res2 = _commit(led, tok2, {"endo": 42, "platinum": 110})
    assert "unconfirmed_plat_ids" not in res2
    assert led.wallet_state()["pending"] == []
    assert led.wallet_state()["anchor"]["amount"] == 110


def test_manual_platinum_clears_real_no_anchor_conflict(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    # no anchor yet: a pending delta appears before the first snapshot
    pid = led.add_plat(10, ts=10.0)
    assert led.wallet_state()["amount"] is None
    led.apply_snapshot(_snap(platinum=100), "alecaframe", ts=20.0)
    view = led.wallet_state()
    assert view["conflict"]["reason"] == "no_anchor"
    assert [e["id"] for e in view["conflict"]["pending"]] == [pid]
    assert view["amount"] == 100
    tok = led.profile_reconcile_token()
    clock["now"] = 2000.0
    res = _commit(led, tok, {"platinum": 120})
    assert res["unconfirmed_plat_ids"] == [pid]
    wallet = led.wallet_state()
    assert wallet["amount"] == 120 and wallet["pending"] == [] and wallet["conflict"] is None
    assert wallet["anchor"] == {"amount": 120, "ts": 2000.0, "source": "manual_reconcile"}


def test_conflict_when_provenance_changed_under_the_token(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    _seed(led)
    tok = led.profile_reconcile_token()
    before = _dump(db)
    raw = _meta(led)[SCALARS_META_KEY]
    raw["credits"] = {"as_of": 999.0, "source": "manual_reconcile", "confidence": "exact"}
    led.meta_set(SCALARS_META_KEY, raw)
    tampered = _dump(db)
    with pytest.raises(ProfileReconcileConflict):
        led.reconcile_profile(
            tok["values"], {"credits": 1}, tok["event_hi"], revision=tok["epoch"],
            session_id=tok["session_id"], expected_provenance=tok["provenance"],
        )
    assert _dump(db) == tampered
    # passing the whole token as ``expected`` is the safe convenience form
    with pytest.raises(ProfileReconcileConflict):
        led.reconcile_profile(
            tok, {"credits": 1}, tok["event_hi"], revision=tok["epoch"],
            session_id=tok["session_id"],
        )
    assert _dump(db) == tampered
    # an omitted provenance is a validation error, never a provenance-less commit
    with pytest.raises(ProfileReconcileValidationError):
        led.reconcile_profile(
            tok["values"], {"credits": 1}, tok["event_hi"], revision=tok["epoch"],
            session_id=tok["session_id"],
        )
    assert _dump(db) == tampered
    assert tok["provenance"]["credits"] != raw["credits"]
    assert before != tampered


def test_legacy_scalar_provenance_is_frozen_before_snapshot_watermark_moves(tmp_path, catalog_path):
    db, led, clock = _make(tmp_path, catalog_path)
    led.meta_set("credits", 500)
    led.meta_set("ts", 100.0)
    led.meta_set("source", "alecaframe")
    led.apply_snapshot(_snap(credits=None, platinum=100), "alecaframe", ts=200.0)
    meta = _meta(led)
    assert meta["credits"] == 500  # None from the new snapshot did not erase it
    assert meta[SCALARS_META_KEY]["credits"] == {
        "as_of": 100.0, "source": "snapshot", "confidence": "exact",
    }
    snap = led.to_snapshot()
    assert snap.credits == 500
    assert snap.scalars_v1["credits"]["as_of"] == 100.0
    # a fresh non-None value then takes the new watermark
    clock["now"] = 3000.0
    led.apply_snapshot(_snap(credits=600, platinum=100), "alecaframe", ts=300.0)
    assert _meta(led)[SCALARS_META_KEY]["credits"]["as_of"] == 300.0
