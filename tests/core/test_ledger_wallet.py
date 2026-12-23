"""LedgerX live platinum wallet: snapshot anchor + pending ledger_plat deltas (0.9.x)."""
from __future__ import annotations

import json
import sqlite3
import time

import pytest

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import WALLET_META_KEY, InventoryLedger

KUVA = "/Lotus/Types/Items/MiscItems/Kuva"
#: a realistic report clock: the test timestamps (100..400) would fall before the
#: epoch in a 14-day report window on Windows (mktime overflow).
_NOW = time.mktime((2026, 12, 23, 15, 0, 0, 0, 0, -1))


@pytest.fixture()
def db(tmp_path, catalog_path):
    database = Database(tmp_path / "ledger_wallet.sqlite", catalog_path=catalog_path)
    yield database
    database.close()


def _snap(platinum=100, kuva=5, credits=None):
    snapshot = InventorySnapshot()
    snapshot.stacks = {KUVA: kuva}
    snapshot.platinum = platinum
    snapshot.credits = credits
    return snapshot


def _led(db):
    return InventoryLedger(db, clock=lambda: 1000.0)


def test_anchor_plus_pending_is_live_everywhere_and_survives_restart(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    assert led.to_snapshot().platinum == 100
    assert led.balance_now() == 100
    assert led.wallet_state()["confidence"] == "exact"
    row_id = led.add_plat(25, "trade", "X", 1, 25, source="manual", ts=110.0)
    view = led.wallet_state()
    assert view["amount"] == 125 and view["pending_net"] == 25
    assert view["source"] == "snapshot+pending" and view["confidence"] == "derived"
    assert view["as_of"] == 110.0 and view["anchor"]["amount"] == 100
    assert [p["id"] for p in view["pending"]] == [row_id]
    snap = led.to_snapshot()
    assert snap.platinum == 125
    assert snap.platinum_as_of == 110 and snap.platinum_source == "snapshot+pending"
    assert snap.platinum_confidence == "derived" and snap.wallet_conflict is False
    assert snap.scalars_as_of == 100
    rep = led.platinum_report(now=_NOW)
    assert rep["balance_now"] == 125
    assert rep["balance_now_source"] == "snapshot+pending"
    assert rep["balance_now_confidence"] == "derived"
    assert rep["balance_now_as_of"] == 110.0
    assert rep["wallet"]["amount"] == 125 and rep["wallet"]["pending"][0]["id"] == row_id
    # History tables stay untouched by the overlay: ledger_plat still has the delta,
    # ledger_balance still only the snapshot absolute, meta platinum is the anchor.
    assert [r["delta"] for r in led.plat_tx()] == [25]
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1
    assert led.meta_get("platinum") == 100
    again = InventoryLedger(db, clock=lambda: 1000.0)
    assert again.to_snapshot().platinum == 125
    assert again.balance_now() == 125
    assert again.wallet_state()["pending"][0]["id"] == row_id


def test_snapshot_including_pending_confirms_it_without_double_count(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    led.add_plat(25, ts=110.0)
    led.apply_snapshot(_snap(125), "alecaframe", ts=200.0)
    view = led.wallet_state()
    assert view["amount"] == 125 and view["pending"] == [] and view["pending_net"] == 0
    assert view["source"] == "snapshot" and view["confidence"] == "exact"
    assert view["anchor"]["amount"] == 125 and view["as_of"] == 200.0
    assert led.balance_now() == 125 and led.to_snapshot().platinum == 125
    assert led.platinum_report(now=_NOW)["balance_now"] == 125
    # a repeated snapshot with the same absolute never adds the confirmed delta again
    led.apply_snapshot(_snap(125), "alecaframe", ts=300.0)
    assert led.balance_now() == 125 and led.to_snapshot().platinum == 125
    assert led.wallet_state()["pending"] == []


def test_snapshot_without_the_sale_keeps_pending_overlay_alive(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    led.add_plat(25, ts=110.0)
    led.apply_snapshot(_snap(100), "alecaframe", ts=200.0)  # unique k=0
    view = led.wallet_state()
    assert view["anchor"]["amount"] == 100 and view["amount"] == 125
    assert view["pending_net"] == 25 and len(view["pending"]) == 1
    assert view["confidence"] == "derived" and view["conflict"] is None
    led.apply_snapshot(_snap(125), "alecaframe", ts=300.0)  # now unique k=1
    view = led.wallet_state()
    assert view["amount"] == 125 and view["pending"] == []
    assert view["anchor"]["amount"] == 125


def test_partial_prefix_confirmation_keeps_the_tail_pending(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    led.add_plat(10, ts=110.0)
    second = led.add_plat(15, ts=120.0)
    led.apply_snapshot(_snap(110), "alecaframe", ts=200.0)  # matches k=1 only
    view = led.wallet_state()
    assert view["anchor"]["amount"] == 110 and view["anchor"]["ts"] == 200.0
    assert [p["id"] for p in view["pending"]] == [second]
    assert view["amount"] == 125 and view["confidence"] == "derived"
    assert view["conflict"] is None
    led.apply_snapshot(_snap(125), "alecaframe", ts=300.0)  # the tail is confirmed
    view = led.wallet_state()
    assert view["amount"] == 125 and view["pending"] == []
    assert view["anchor"]["amount"] == 125


def test_mismatching_snapshot_is_anchored_and_old_pending_goes_to_conflict(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    row_id = led.add_plat(25, ts=110.0)
    led.apply_snapshot(_snap(110), "alecaframe", ts=200.0)  # no prefix gives 110
    view = led.wallet_state()
    assert view["anchor"]["amount"] == 110 and view["amount"] == 110
    assert view["pending"] == [] and view["source"] == "snapshot"
    conflict = view["conflict"]
    assert conflict["reason"] == "mismatch" and conflict["observed"] == 110
    assert conflict["anchor"] == 100 and conflict["matches"] == 0
    assert [p["id"] for p in conflict["pending"]] == [row_id]
    # never guessed into live; new operations after the conflict work from the new anchor
    led.add_plat(5, ts=210.0)
    assert led.balance_now() == 115
    led.apply_snapshot(_snap(115), "alecaframe", ts=300.0)
    assert led.balance_now() == 115 and led.wallet_state()["pending"] == []
    # a uniquely proven reconciliation resolves the conflict
    assert led.wallet_state()["conflict"] is None


def test_ambiguous_prefix_conflicts_instead_of_guessing(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    led.add_plat(10, ts=110.0)
    led.add_plat(-10, ts=120.0)
    led.apply_snapshot(_snap(100), "alecaframe", ts=200.0)  # k=0 and k=2 both match
    view = led.wallet_state()
    assert view["amount"] == 100 and view["anchor"]["amount"] == 100
    assert view["pending"] == []
    conflict = view["conflict"]
    assert conflict["reason"] == "ambiguous" and conflict["matches"] == 2
    assert [p["delta"] for p in conflict["pending"]] == [10, -10]
    # after the conflict the new anchor + fresh pending reconcile normally again
    led.apply_snapshot(_snap(100), "alecaframe", ts=300.0)
    assert led.balance_now() == 100 and led.wallet_state()["pending"] == []
    led.add_plat(25, ts=310.0)
    led.apply_snapshot(_snap(125), "alecaframe", ts=400.0)
    assert led.balance_now() == 125 and led.wallet_state()["pending"] == []


def test_first_anchor_with_pending_before_it_does_not_add_them(db):
    led = _led(db)
    assert led.to_snapshot().platinum is None and led.balance_now() is None
    row_id = led.add_plat(25, ts=110.0)
    view = led.wallet_state()
    assert view["amount"] is None and view["anchor"] is None and view["pending_net"] == 25
    assert view["confidence"] == "unknown" and view["source"] == "pending"
    snap = led.to_snapshot()
    assert snap.platinum is None
    assert snap.platinum_source == "pending" and snap.platinum_confidence == "unknown"
    rep = led.platinum_report(now=_NOW)
    assert rep["balance_now"] is None and rep["all_time"]["earned"] == 25
    led.apply_snapshot(_snap(200), "alecaframe", ts=200.0)
    view = led.wallet_state()
    assert view["amount"] == 200 and view["anchor"]["amount"] == 200
    assert view["pending"] == []
    conflict = view["conflict"]
    assert conflict["reason"] == "no_anchor"
    assert [p["id"] for p in conflict["pending"]] == [row_id]
    assert led.to_snapshot().platinum == 200
    # after the anchor, normal pending logic resumes
    led.add_plat(5, ts=210.0)
    assert led.balance_now() == 205
    led.apply_snapshot(_snap(205), "alecaframe", ts=300.0)
    assert led.balance_now() == 205 and led.wallet_state()["pending"] == []


def test_snapshot_without_platinum_keeps_anchor_live_and_as_of(db):
    led = _led(db)
    led.apply_snapshot(_snap(100, credits=10), "alecaframe", ts=100.0)
    led.add_plat(25, ts=110.0)
    before = led.wallet_state()
    led.apply_snapshot(_snap(None, credits=50), "alecaframe", ts=200.0)
    after = led.wallet_state()
    assert after["amount"] == 125 and after["as_of"] == before["as_of"] == 110.0
    assert after["anchor"] == before["anchor"] and after["pending"] == before["pending"]
    snap = led.to_snapshot()
    assert snap.platinum == 125 and snap.platinum_as_of == 110
    assert snap.credits == 50 and snap.scalars_as_of == 200
    assert led.meta_get("platinum") == 100  # the last snapshot absolute was not erased
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1


def test_wallet_writes_roll_back_with_the_enclosing_transaction(db, monkeypatch):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    # an outer transaction rollback undoes both the delta row and the pending overlay
    with pytest.raises(RuntimeError):
        with db.transaction():
            led.add_plat(25, ts=110.0)
            raise RuntimeError("boom")
    assert led.plat_tx() == [] and led.balance_now() == 100
    assert led.wallet_state()["pending"] == []
    # failure after the plat insert but before the wallet save → no row, no overlay
    real_execute = db.execute

    def failing(sql, params=()):
        if sql.lstrip().startswith("INSERT OR REPLACE INTO ledger_meta"):
            raise sqlite3.OperationalError("meta write failed")
        return real_execute(sql, params)

    monkeypatch.setattr(db, "execute", failing)
    with pytest.raises(sqlite3.OperationalError):
        led.add_plat(25, ts=110.0)
    monkeypatch.setattr(db, "execute", real_execute)
    assert [r["delta"] for r in led.plat_tx()] == []
    assert led.balance_now() == 100 and led.wallet_state()["pending"] == []
    # snapshot reconciliation + state/meta/balance rollback together when wallet save fails
    assert led.add_plat(25, ts=110.0) > 0
    monkeypatch.setattr(db, "execute", failing)
    with pytest.raises(sqlite3.OperationalError):
        led.apply_snapshot(_snap(125), "alecaframe", ts=200.0)
    monkeypatch.setattr(db, "execute", real_execute)
    assert led.balance_now() == 125  # anchor 100 + pending 25, snapshot did not commit
    assert led.wallet_state()["anchor"]["amount"] == 100
    assert led.meta_get("ts") == 100.0
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1
    # retry applies the snapshot once and confirms the pending
    led.apply_snapshot(_snap(125), "alecaframe", ts=200.0)
    assert led.balance_now() == 125 and led.wallet_state()["pending"] == []
    assert led.meta_get("ts") == 200.0


def test_legacy_db_without_wallet_record_does_not_replay_old_plat_history(db):
    _led(db)  # creates the ledger_* tables
    db.execute("DELETE FROM ledger_meta")
    db.execute("DELETE FROM ledger_plat")
    meta_rows = {
        "ts": 100.0,
        "source": "alecaframe",
        "platinum": 100,
        "credits": 500,
        "fetched_at": 100,
    }
    for key, value in meta_rows.items():
        db.execute(
            "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
            (key, json.dumps(value)),
        )
    db.execute(
        "INSERT INTO ledger_plat (ts, delta, category, item, qty, unit_price, source, note) "
        "VALUES (110.0, 25, 'trade', 'X', 1, 25, 'wfmarket', '')"
    )
    legacy = InventoryLedger(db, clock=lambda: 1000.0)
    assert legacy.to_snapshot().platinum == 100  # the snapshot anchor, not 100+25
    assert legacy.balance_now() == 100
    assert legacy.wallet_state()["pending"] == []
    assert db.query_one("SELECT value FROM ledger_meta WHERE key = ?", (WALLET_META_KEY,)) is None
    assert [r["delta"] for r in legacy.plat_tx()] == [25]  # history stays readable
    rep = legacy.platinum_report(now=_NOW)
    assert rep["balance_now"] == 100 and rep["has_data"] is True
    # the first new operation only adds itself to the overlay, then persists wallet_v1
    row_id = legacy.add_plat(10, ts=120.0)
    assert legacy.balance_now() == 110
    assert [p["id"] for p in legacy.wallet_state()["pending"]] == [row_id]
    assert legacy.meta_get(WALLET_META_KEY)["version"] == 1
    # a legacy DB without any absolute platinum: unknown live, never 0 / the history sum
    db.execute("DELETE FROM ledger_meta")
    db.execute("DELETE FROM ledger_plat")
    db.execute(
        "INSERT INTO ledger_plat (ts, delta, category, item, qty, unit_price, source, note) "
        "VALUES (110.0, 25, 'trade', 'X', 1, 25, 'wfmarket', '')"
    )
    no_anchor = InventoryLedger(db, clock=lambda: 1000.0)
    assert no_anchor.to_snapshot().platinum is None
    assert no_anchor.balance_now() is None
    no_anchor.add_plat(5, ts=120.0)
    assert no_anchor.balance_now() is None
    assert [p["delta"] for p in no_anchor.wallet_state()["pending"]] == [5]


def test_zero_and_invalid_plat_operations_do_not_touch_wallet(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    assert led.add_plat(0) == 0
    assert led.add_plat("bad") == 0
    assert led.balance_now() == 100 and led.wallet_state()["pending"] == []


def test_corrupted_wallet_json_is_unknown_and_keeps_its_pending_data(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    old_id = led.add_plat(25, ts=110.0)
    raw_before = db.query_one(
        "SELECT value FROM ledger_meta WHERE key = ?", (WALLET_META_KEY,)
    )["value"]
    db.execute(
        "UPDATE ledger_meta SET value = ? WHERE key = ?",
        ("{broken json " + raw_before, WALLET_META_KEY),
    )
    again = InventoryLedger(db, clock=lambda: 1000.0)
    view = again.wallet_state()
    # the record exists but is unreadable: never fall back to «100 exact»
    assert view["amount"] is None and view["confidence"] == "unknown"
    assert view["anchor"] is None and view["pending"] == []
    assert view["conflict"]["reason"] == "invalid_wallet"
    assert "broken json" in view["conflict"]["raw"]
    assert "25" in view["conflict"]["raw"]  # the lost delta id/data stays for review
    assert again.balance_now() is None
    snap = again.to_snapshot()
    assert snap.platinum is None and snap.platinum_confidence == "unknown"
    # the next operation does not silently overwrite the corrupt record: live stays
    # unknown, the new delta goes to pending and the old raw record is preserved
    new_id = again.add_plat(5, ts=120.0)
    assert again.balance_now() is None
    view = again.wallet_state()
    assert view["amount"] is None and view["confidence"] == "unknown"
    assert [p["id"] for p in view["pending"]] == [new_id]
    assert view["conflict"]["reason"] == "invalid_wallet"
    assert "broken json" in view["conflict"]["raw"]
    saved = again.meta_get(WALLET_META_KEY)
    assert saved["version"] == 1 and saved["anchor"] is None
    assert "25" in saved["conflict"]["raw"] and old_id != new_id
    # a snapshot becomes the new anchor; the untrusted pending is kept in conflict
    again.apply_snapshot(_snap(200), "alecaframe", ts=200.0)
    assert again.balance_now() == 200
    conflict = again.wallet_state()["conflict"]
    assert conflict["reason"] == "no_anchor"
    assert [p["id"] for p in conflict["pending"]] == [new_id]
    assert conflict["previous"]["reason"] == "invalid_wallet"
    assert "broken json" in conflict["previous"]["raw"]


def test_unknown_wallet_version_is_not_exact(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    db.execute(
        "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
        (WALLET_META_KEY, json.dumps({"version": 99, "anchor": {"amount": 1}})),
    )
    again = InventoryLedger(db, clock=lambda: 1000.0)
    view = again.wallet_state()
    assert view["amount"] is None and view["confidence"] == "unknown"
    assert view["conflict"]["reason"] == "invalid_wallet"
    assert again.to_snapshot().platinum is None
    again.add_plat(5, ts=110.0)
    assert again.balance_now() is None
    assert [p["delta"] for p in again.wallet_state()["pending"]] == [5]
    assert again.wallet_state()["conflict"]["reason"] == "invalid_wallet"
    again.apply_snapshot(_snap(50), "alecaframe", ts=200.0)
    assert again.balance_now() == 50


@pytest.mark.parametrize(
    "pending",
    [
        [{"delta": "x"}],
        [{"delta": True}],
        [{"delta": 25}, {"delta": 5, "ts": "yesterday"}],
        [{"delta": 25}, "not-an-object"],
        {"delta": 25},
    ],
    ids=["bad-delta", "bool-delta", "bad-ts", "non-object-entry", "not-a-list"],
)
def test_invalid_pending_element_invalidates_the_whole_wallet(db, pending):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    record = {
        "version": 1,
        "anchor": {"amount": 100, "ts": 100.0, "source": "alecaframe"},
        "pending": pending,
        "conflict": None,
    }
    db.execute(
        "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
        (WALLET_META_KEY, json.dumps(record)),
    )
    again = InventoryLedger(db, clock=lambda: 1000.0)
    view = again.wallet_state()
    # no partial interpretation: neither 125/105 nor the old anchor as exact live
    assert view["amount"] is None and view["confidence"] == "unknown"
    assert view["pending"] == [] and view["anchor"] is None
    assert view["conflict"]["reason"] == "invalid_wallet"
    assert again.balance_now() is None
    again.add_plat(7, ts=110.0)
    assert again.balance_now() is None
    assert [p["delta"] for p in again.wallet_state()["pending"]] == [7]
    assert again.wallet_state()["conflict"]["reason"] == "invalid_wallet"
    again.apply_snapshot(_snap(100), "alecaframe", ts=200.0)
    assert again.balance_now() == 100
