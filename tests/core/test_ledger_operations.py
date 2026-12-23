"""Stage 7: LedgerX operational readiness — indexes, full clear, wallet ack, cheap aggregates."""
from __future__ import annotations

import json
import sqlite3
import time

import pytest

from havvframe.core.db import Database, SCHEMA_VERSION
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import WALLET_META_KEY, InventoryLedger
from havvframe.market.wf_order_store import WfOrderStore

KUVA = "/Lotus/Types/Items/MiscItems/Kuva"
MOD = "/Lotus/Upgrades/Mods/Test/TestMod"
#: realistic report clock (small 100..400 timestamps overflow mktime on Windows).
_NOW = time.mktime((2026, 12, 23, 15, 0, 0, 0, 0, -1))

_LEDGER_INDEXES = {
    "ledger_events_ts",
    "ledger_events_unresolved",
    "ledger_events_deficits",
    "ledger_plat_ts",
    "ledger_balance_ts",
}


@pytest.fixture()
def db(tmp_path, catalog_path):
    database = Database(tmp_path / "ledger_ops.sqlite", catalog_path=catalog_path)
    yield database
    database.close()


def _snap(platinum=100, kuva=5, credits=None, mods=None):
    snapshot = InventorySnapshot()
    snapshot.stacks = {KUVA: kuva} if kuva else {}
    if mods:
        snapshot.upgrades = {MOD: sum(mods.values())}
        snapshot.upgrade_levels = {MOD: dict(mods)}
    snapshot.platinum = platinum
    snapshot.credits = credits
    return snapshot


def _led(db):
    return InventoryLedger(db, clock=lambda: 1000.0)


def _indexes(database):
    return {
        str(r["name"])
        for r in database.query("SELECT name FROM sqlite_master WHERE type = 'index'")
    }


def _populate_ledger(db):
    led = _led(db)
    led.apply_snapshot(
        _snap(100, kuva=5, credits=10, mods={0: 1, 5: 1}), "seed", ts=100.0
    )
    led.add_plat(25, "trade", "X", 1, 25, ts=110.0)
    led.apply_snapshot(
        _snap(110, kuva=2, credits=20, mods={0: 1, 5: 1}), "alecaframe", ts=200.0
    )
    led._emit(300.0, "stack", KUVA, -1, "manual", "manual", "test", None, 0)
    return led


# --------------------------------------------------------------------------- indexes
def test_ledger_indexes_exist_with_expected_columns_and_are_idempotent(db):
    InventoryLedger(db)
    names = _indexes(db)
    assert _LEDGER_INDEXES <= names

    def key_cols(index):
        rows = db.query(f"PRAGMA index_xinfo({index})")
        return [(str(r["name"]), int(r["desc"] or 0)) for r in rows if int(r["key"] or 0)]

    assert key_cols("ledger_events_ts") == [("ts", 1), ("id", 1)]
    assert key_cols("ledger_events_unresolved") == [("ts", 1), ("id", 1)]
    assert key_cols("ledger_events_deficits") == [
        ("ref", 0), ("rank", 0), ("ts", 0), ("id", 0)
    ]
    assert key_cols("ledger_plat_ts") == [("ts", 1), ("id", 1)]
    assert key_cols("ledger_balance_ts") == [("ts", 0), ("id", 0)]
    sql = {
        str(r["name"]): str(r["sql"] or "")
        for r in db.query("SELECT name, sql FROM sqlite_master WHERE type = 'index'")
    }
    assert "WHERE resolved = 0" in sql["ledger_events_unresolved"]
    assert "WHERE resolved = 0 AND delta < 0" in sql["ledger_events_deficits"]

    # Re-init (second ledger object) and ensure_catalog are idempotent.
    InventoryLedger(db)
    db.ensure_catalog()
    assert _LEDGER_INDEXES <= _indexes(db)


def test_existing_db_without_indexes_gets_them_on_ledger_init(db):
    InventoryLedger(db)
    for name in sorted(_LEDGER_INDEXES):
        db.execute(f"DROP INDEX {name}")
    assert not (_LEDGER_INDEXES & _indexes(db))

    InventoryLedger(db)
    assert _LEDGER_INDEXES <= _indexes(db)
    # repeated init does not error or duplicate anything
    InventoryLedger(db)
    assert _LEDGER_INDEXES <= _indexes(db)


def test_query_plans_use_the_new_indexes(db):
    InventoryLedger(db)

    def plan(sql, params=()):
        rows = db.query("EXPLAIN QUERY PLAN " + sql, params)
        return " ".join(str(r["detail"]) for r in rows)

    assert "ledger_events_ts" in plan(
        "SELECT id, ts, section, ref FROM ledger_events ORDER BY ts DESC, id DESC LIMIT 20"
    )
    assert "ledger_events_unresolved" in plan(
        "SELECT id, ts FROM ledger_events WHERE resolved = 0 ORDER BY ts DESC, id DESC LIMIT 30"
    )
    assert "ledger_events_deficits" in plan(
        "SELECT id, ts, delta FROM ledger_events WHERE resolved = 0 AND delta < 0 "
        "AND ref = ? AND rank IS ? ORDER BY ts ASC, id ASC",
        ("x", None),
    )
    assert "ledger_plat_ts" in plan(
        "SELECT id, ts FROM ledger_plat ORDER BY ts DESC, id DESC"
    )
    assert "ledger_balance_ts" in plan(
        "SELECT ts, balance FROM ledger_balance ORDER BY ts, id"
    )


# --------------------------------------------------------------------------- full clear
def test_clear_wipes_every_ledger_table_but_keeps_inventory_and_wf(db):
    led = _populate_ledger(db)
    # foreign data that clear() must not touch
    db.execute(
        "INSERT OR REPLACE INTO inventory_stacks (game_ref, item_count, sections, updated_at) "
        "VALUES (?, ?, ?, ?)",
        (KUVA, 9, None, 1),
    )
    db.execute(
        "INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('marker', 'keep-me')"
    )
    WfOrderStore(db)
    db.execute(
        "INSERT INTO wf_order_accounts (account, seeded_at, last_reconcile) VALUES ('acc', 1, 1)"
    )
    db.execute(
        "INSERT INTO wf_orders_seen (account, order_id, item_id, first_seen, last_seen) "
        "VALUES ('acc', 'o1', 'i1', 1, 1)"
    )
    tables = (
        "ledger_state", "ledger_events", "ledger_meta", "ledger_upgrade_ranks",
        "ledger_plat", "ledger_balance",
    )
    for table in tables:
        assert db.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"] > 0, table
    assert led.has_data() is True
    version_before = db.query_one("PRAGMA user_version")["user_version"]
    assert version_before == SCHEMA_VERSION

    led.clear()

    for table in tables:
        assert db.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"] == 0, table
    # consistent empty views
    assert led.has_data() is False
    st = led.stats()
    assert st["has_state"] is False and st["events"] == 0 and st["unresolved"] == 0
    assert led.events() == [] and led.plat_tx() == [] and led.unresolved() == []
    wallet = led.wallet_state()
    assert wallet["amount"] is None and wallet["anchor"] is None
    assert wallet["pending"] == [] and wallet["conflict"] is None
    assert wallet["confidence"] == "unknown"
    assert led.balance_now() is None
    assert led.to_snapshot().platinum is None
    rep = led.platinum_report(now=_NOW)
    assert rep["has_data"] is False and rep["balance_now"] is None
    assert rep["recent"] == [] and rep["all_time"]["earned"] == 0
    assert rep["balance_now_source"] == "" and rep["wallet"]["conflict"] is None
    # foreign data survived, user_version was NOT reset
    assert db.query_one("SELECT item_count FROM inventory_stacks WHERE game_ref = ?", (KUVA,))["item_count"] == 9
    assert db.query_one("SELECT value FROM inventory_meta WHERE key = 'marker'")["value"] == "keep-me"
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_order_accounts")["n"] == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_orders_seen")["n"] == 1
    assert db.query_one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
    # a fresh (even older-ts) snapshot seeds the empty book again as «first»
    res = led.apply_snapshot(_snap(50, kuva=1), "seed", ts=50.0)
    assert res["first"] is True and led.balance_now() == 50


def test_clear_rolls_back_all_deletes_on_error(db, monkeypatch):
    led = _populate_ledger(db)
    tables = (
        "ledger_state", "ledger_events", "ledger_meta", "ledger_upgrade_ranks",
        "ledger_plat", "ledger_balance",
    )
    before = {t: db.query_one(f"SELECT COUNT(*) AS n FROM {t}")["n"] for t in tables}
    assert all(n > 0 for n in before.values())
    amount_before = led.balance_now()
    real_execute = db.execute

    def failing(sql, params=()):
        if str(sql).strip().upper() == "DELETE FROM LEDGER_PLAT":
            raise sqlite3.OperationalError("delete failed")
        return real_execute(sql, params)

    monkeypatch.setattr(db, "execute", failing)
    with pytest.raises(sqlite3.OperationalError):
        led.clear()
    monkeypatch.setattr(db, "execute", real_execute)
    after = {t: db.query_one(f"SELECT COUNT(*) AS n FROM {t}")["n"] for t in tables}
    assert after == before
    assert led.balance_now() == amount_before
    assert led.has_data() is True


# --------------------------------------------------------------------------- wallet conflict acknowledge
def test_acknowledge_mismatch_clears_only_conflict_and_keeps_history(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    led.add_plat(25, ts=110.0)
    led.apply_snapshot(_snap(110), "alecaframe", ts=200.0)  # no prefix gives 110
    before = led.wallet_state()
    assert before["conflict"]["reason"] == "mismatch"
    plat_before = led.plat_tx()
    bal_before = db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"]
    assert plat_before and bal_before == 2

    assert led.acknowledge_wallet_conflict() is True

    after = led.wallet_state()
    assert after["conflict"] is None
    assert after["anchor"] == before["anchor"]
    assert after["pending"] == before["pending"] == []
    assert after["amount"] == before["amount"] == 110
    assert led.plat_tx() == plat_before
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == bal_before
    assert led.meta_get("platinum") == 110
    rep = led.platinum_report(now=_NOW)
    assert rep["wallet"]["conflict"] is None and rep["wallet_conflict"] is False
    assert rep["wallet_conflict_reason"] == "" and rep["balance_now"] == 110
    # idempotent refusal: nothing left to acknowledge
    assert led.acknowledge_wallet_conflict() is False


def test_acknowledge_ambiguous_and_no_anchor_conflicts(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    led.add_plat(10, ts=110.0)
    led.add_plat(-10, ts=120.0)
    led.apply_snapshot(_snap(100), "alecaframe", ts=200.0)  # k=0 and k=2
    before = led.wallet_state()
    assert before["conflict"]["reason"] == "ambiguous"
    assert led.acknowledge_wallet_conflict() is True
    after = led.wallet_state()
    assert after["conflict"] is None and after["anchor"] == before["anchor"]
    assert after["amount"] == before["amount"] == 100

    led.clear()
    # pending before the first anchor: the snapshot anchors 200 but flags no_anchor
    led.add_plat(25, ts=310.0)
    led.apply_snapshot(_snap(200), "alecaframe", ts=300.0)
    before = led.wallet_state()
    assert before["conflict"]["reason"] == "no_anchor"
    assert before["anchor"]["amount"] == 200 and before["pending"] == []
    assert led.acknowledge_wallet_conflict() is True
    after = led.wallet_state()
    assert after["conflict"] is None and after["anchor"] == before["anchor"]
    assert after["pending"] == [] and after["amount"] == 200
    # the old pending delta is only in the conflict snapshot; ledger_plat history stays
    assert [r["delta"] for r in led.plat_tx()] == [25]


def test_acknowledge_keeps_existing_pending_and_anchor(db):
    led = _led(db)
    record = {
        "version": 1,
        "anchor": {"amount": 100, "ts": 100.0, "source": "alecaframe"},
        "pending": [{"id": 7, "delta": 25, "ts": 110.0, "source": "manual"}],
        "conflict": {"reason": "mismatch", "anchor": 100},
    }
    db.execute(
        "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
        (WALLET_META_KEY, json.dumps(record)),
    )
    assert led.balance_now() == 125
    assert led.acknowledge_wallet_conflict() is True
    view = led.wallet_state()
    assert view["conflict"] is None
    assert view["pending"] == record["pending"]
    assert view["anchor"]["amount"] == 100
    assert view["amount"] == 125 and view["confidence"] == "derived"


def test_invalid_wallet_without_anchor_refuses_ack_until_new_snapshot(db):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    db.execute(
        "UPDATE ledger_meta SET value = ? WHERE key = ?", ("{broken json", WALLET_META_KEY)
    )
    assert led.acknowledge_wallet_conflict() is False
    view = led.wallet_state()
    assert view["conflict"]["reason"] == "invalid_wallet"
    assert view["anchor"] is None and view["amount"] is None
    # the raw record was not overwritten / “repaired”
    assert db.query_one(
        "SELECT value FROM ledger_meta WHERE key = ?", (WALLET_META_KEY,)
    )["value"] == "{broken json"

    led.add_plat(5, ts=120.0)
    view = led.wallet_state()
    assert view["anchor"] is None and view["conflict"]["reason"] == "invalid_wallet"
    assert [p["delta"] for p in view["pending"]] == [5]
    assert led.acknowledge_wallet_conflict() is False
    assert [p["delta"] for p in led.wallet_state()["pending"]] == [5]

    led.apply_snapshot(_snap(200), "alecaframe", ts=200.0)
    assert led.wallet_state()["conflict"]["reason"] == "no_anchor"
    assert led.acknowledge_wallet_conflict() is True
    assert led.wallet_state()["conflict"] is None and led.balance_now() == 200
    assert [r["delta"] for r in led.plat_tx()] == [5]


def test_acknowledge_rolls_back_on_write_error(db, monkeypatch):
    led = _led(db)
    led.apply_snapshot(_snap(100), "alecaframe", ts=100.0)
    led.add_plat(25, ts=110.0)
    led.apply_snapshot(_snap(110), "alecaframe", ts=200.0)
    real_execute = db.execute

    def failing(sql, params=()):
        if str(sql).lstrip().startswith("INSERT OR REPLACE INTO ledger_meta"):
            raise sqlite3.OperationalError("wallet save failed")
        return real_execute(sql, params)

    monkeypatch.setattr(db, "execute", failing)
    with pytest.raises(sqlite3.OperationalError):
        led.acknowledge_wallet_conflict()
    monkeypatch.setattr(db, "execute", real_execute)
    assert led.wallet_state()["conflict"]["reason"] == "mismatch"
    assert led.acknowledge_wallet_conflict() is True
    assert led.wallet_state()["conflict"] is None


# --------------------------------------------------------------------------- cheap SQL aggregates
def test_sql_period_aggregates_match_platinum_report(db):
    led = _led(db)
    ops = [
        (10, _NOW - 3600),          # today +
        (-4, _NOW - 1800),          # today −
        (20, _NOW - 86400),         # yesterday +
        (-2, _NOW - 86400 + 60),    # yesterday −
        (7, _NOW - 3 * 86400),      # 3 days ago (inside or outside the current week)
        (5, _NOW - 40 * 86400),     # previous month
    ]
    for delta, ts in ops:
        assert led.add_plat(delta, "trade", "X", 1, abs(delta), ts=ts) > 0
    rep = led.platinum_report(now=_NOW)
    earned = led.earned_in_periods(now=_NOW)
    for key in ("today", "week", "month"):
        assert earned[key] == rep[key]["earned"], key
    assert earned["today"] == 10
    # yesterday range: +20 and −2 → count 2, earned 20 (no 1000-row limit)
    yday = time.localtime(_NOW - 86400)
    ys = time.mktime((yday.tm_year, yday.tm_mon, yday.tm_mday, 0, 0, 0, 0, 0, -1))
    summary = led.plat_range_summary(ys, ys + 86400.0)
    assert summary == {"earned": 20, "count": 2}
    # truly empty range
    assert led.plat_range_summary(0.0, 1.0) == {"earned": 0, "count": 0}
