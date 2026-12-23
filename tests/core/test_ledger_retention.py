"""Stage 13: LedgerX manual history retention (backup-first, atomic delete)."""
from __future__ import annotations

import sqlite3
import time

import pytest

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory import ledger as ledger_module
from havvframe.inventory.ledger import (
    RETENTION_DEFAULT_DAYS,
    RETENTION_MAX_DAYS,
    RETENTION_META_KEY,
    RETENTION_MIN_AGE_SECONDS,
    WALLET_META_KEY,
    InventoryLedger,
    LedgerRetentionError,
    StackReconcileConflict,
    retention_cutoff,
)
from havvframe.market.wf_order_store import WfOrderStore

NOW = time.mktime((2026, 12, 23, 15, 0, 0, 0, 0, -1))
DAY = 86400.0
CUTOFF = NOW - 30 * DAY
KUVA = "/Lotus/Types/Items/MiscItems/Kuva"


@pytest.fixture()
def db(tmp_path, catalog_path):
    database = Database(tmp_path / "retention.sqlite", catalog_path=catalog_path)
    yield database
    database.close()


def _led(db):
    return InventoryLedger(db, clock=lambda: NOW)


def _event(
    db,
    ts,
    *,
    resolved=1,
    dedupe=None,
    ref="/r/test",
    delta=1,
    reason="reward",
    source="test",
):
    db.execute(
        "INSERT INTO ledger_events "
        "(ts, section, ref, delta, reason, source, detail, dedupe, resolved, rank) "
        "VALUES (?, 'stack', ?, ?, ?, ?, '', ?, ?, NULL)",
        (float(ts), ref, int(delta), reason, source, dedupe, int(resolved)),
    )


def _last_id(db):
    return int((db.query_one("SELECT last_insert_rowid() AS id") or {})["id"])


def _plat(db, ts, *, delta=10, category="trade", item="X", source="test", dedupe=None):
    db.execute(
        "INSERT INTO ledger_plat (ts, delta, category, item, qty, unit_price, source, note, dedupe) "
        "VALUES (?, ?, ?, ?, 1, ?, ?, '', ?)",
        (float(ts), int(delta), category, item, abs(int(delta)), source, dedupe),
    )
    return _last_id(db)


def _balance(db, ts, balance, source="seed"):
    db.execute(
        "INSERT INTO ledger_balance (ts, balance, source) VALUES (?, ?, ?)",
        (float(ts), int(balance), source),
    )
    return _last_id(db)


def _rows(db, table):
    return db.query(f"SELECT * FROM {table} ORDER BY rowid")


def _snap():
    return InventorySnapshot(stacks={KUVA: 5}, platinum=100)


# --------------------------------------------------------------------------- events
def test_prune_events_only_old_resolved_without_dedupe_and_bumps_epoch(db):
    led = _led(db)
    led.meta_set("marker", {"keep": [1, 2]})
    db.execute(
        "INSERT INTO ledger_state (section, ref, qty, updated_at) VALUES ('stack', ?, 7, 100.0)",
        (KUVA,),
    )
    db.execute(
        "INSERT INTO ledger_upgrade_ranks (ref, rank, qty, updated_at) "
        "VALUES ('/m/test', 5, 2, 100.0)"
    )
    _event(db, CUTOFF - 100, resolved=1)                        # deleted
    _event(db, CUTOFF - 0.5, resolved=1)                        # deleted
    _event(db, CUTOFF - 50, resolved=1, dedupe="keep-dedupe")   # kept idempotency
    _event(db, CUTOFF - 50, resolved=0)                         # kept unresolved
    _event(db, CUTOFF, resolved=1)                              # kept (not older)
    _event(db, CUTOFF + 1, resolved=1)                          # kept fresh
    _event(db, CUTOFF + 1, resolved=0)                          # kept fresh unresolved
    assert led._revision() == 0

    stats = led.history_retention_stats(CUTOFF)
    assert stats["events_deleted"] == 2
    assert stats["kept_unresolved"] == 1
    assert stats["kept_dedupe_events"] == 1
    assert stats["kept_newer_events"] == 3
    assert stats["plat_deleted"] == 0 and stats["balance_deleted"] == 0
    assert stats["changed"] is True and stats["dry_run"] is True
    assert stats["revision"] == 0
    assert led._revision() == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 7
    assert RETENTION_META_KEY not in led._meta()

    result = led.prune_history(CUTOFF)
    assert result["events_deleted"] == 2
    assert result["kept_unresolved"] == 1
    assert result["kept_dedupe_events"] == 1
    assert result["changed"] is True
    assert result["revision"] == 1 and result["revision_before"] == 0
    assert result["dry_run"] is False and result["backup"] is None
    assert led._revision() == 1
    remaining = db.query("SELECT ts, resolved, dedupe FROM ledger_events ORDER BY ts")
    assert len(remaining) == 5
    assert all(
        not (r["resolved"] == 1 and r["dedupe"] is None and r["ts"] < CUTOFF)
        for r in remaining
    )
    assert sum(1 for r in remaining if r["resolved"] == 0) == 2
    assert any(r["dedupe"] == "keep-dedupe" for r in remaining)
    # state / ranks / other meta are untouched
    assert db.query_one(
        "SELECT qty FROM ledger_state WHERE section='stack' AND ref=?", (KUVA,)
    )["qty"] == 7
    assert db.query_one(
        "SELECT qty FROM ledger_upgrade_ranks WHERE ref='/m/test' AND rank=5"
    )["qty"] == 2
    meta_after = led._meta()
    last = meta_after.pop(RETENTION_META_KEY)
    assert meta_after == {"marker": {"keep": [1, 2]}}
    assert last["before_ts"] == CUTOFF and last["events_deleted"] == 2
    assert last["revision"] == 1 and last["changed"] is True
    assert last["at"] == NOW and last["dry_run"] is False
    assert last["kept_balance_anchor"] == 0
    assert led.last_retention_status() == last

    # a second prune is a no-op: counts 0 and the epoch stays
    again = led.prune_history(CUTOFF)
    assert again["changed"] is False
    assert again["events_deleted"] == 0 and again["plat_deleted"] == 0
    assert again["balance_deleted"] == 0
    assert again["revision"] == 1 and again["revision_before"] == 1
    assert led._revision() == 1


# --------------------------------------------------------------------------- platinum
def test_prune_plat_keeps_all_overlay_ids_conflict_chain_unconfirmed_and_dedupe(db):
    led = _led(db)
    a = _plat(db, CUTOFF - 500)                     # deletable
    b = _plat(db, CUTOFF - 400)                     # wallet.pending
    c = _plat(db, CUTOFF - 300)                     # conflict.pending
    d = _plat(db, CUTOFF - 200)                     # conflict.previous.pending
    e = _plat(db, CUTOFF - 100)                     # profile unconfirmed id
    f = _plat(db, CUTOFF - 90, dedupe="sale:plat")  # dedupe idempotency anchor
    g = _plat(db, CUTOFF + 10)                      # fresh
    h = _plat(db, CUTOFF)                           # exactly the cutoff
    i = _plat(db, CUTOFF + 20)                      # fresh pending
    wallet = {
        "version": 1,
        "anchor": {"amount": 100, "ts": CUTOFF - 1000, "source": "seed"},
        "pending": [
            {"id": b, "delta": 5, "ts": CUTOFF - 400, "source": "manual"},
            {"id": i, "delta": 7, "ts": CUTOFF + 20, "source": "manual"},
        ],
        "conflict": {
            "reason": "mismatch",
            "anchor": 100,
            "observed": 105,
            "matches": 0,
            "pending": [{"id": c, "delta": 3, "ts": CUTOFF - 300, "source": "manual"}],
            "previous": {
                "reason": "mismatch",
                "pending": [{"id": d, "delta": 4, "ts": CUTOFF - 200, "source": "manual"}],
            },
        },
    }
    led.meta_set(WALLET_META_KEY, wallet)
    led.meta_set(
        "profile_reconcile_v1",
        {
            "confirmed_at": CUTOFF - 50,
            "scope": "profile_numeric",
            "source": "manual_reconcile",
            "checked_fields": ["platinum"],
            "changed_fields": ["platinum"],
            "unconfirmed": [{"id": e, "delta": -2, "ts": CUTOFF - 100}],
            "unconfirmed_plat_ids": [e],
        },
    )
    before_wallet = led.wallet_state()
    stats = led.history_retention_stats(CUTOFF)
    assert stats["plat_deleted"] == 1
    assert stats["kept_pending_plat"] == 4
    assert stats["kept_dedupe_plat"] == 1
    assert stats["kept_newer_plat"] == 3
    assert stats["kept_invalid_wallet_plat"] == 0

    result = led.prune_history(CUTOFF)
    assert result["plat_deleted"] == 1
    ids = {int(r["id"]) for r in db.query("SELECT id FROM ledger_plat")}
    assert a not in ids
    assert ids == {b, c, d, e, f, g, h, i}
    # wallet, conflict chain and the manual confirmation are untouched
    meta = led._meta()
    assert meta[WALLET_META_KEY] == wallet
    assert meta["profile_reconcile_v1"]["unconfirmed_plat_ids"] == [e]
    assert led.wallet_state() == before_wallet
    assert led.wallet_state()["amount"] == 112
    assert led.balance_now() == 112
    rep = led.platinum_report(now=NOW)
    assert rep["balance_now"] == 112
    assert [int(p["id"]) for p in rep["wallet"]["pending"]] == [b, i]
    assert rep["wallet_conflict"] is True
    assert rep["wallet_conflict_reason"] == "mismatch"


def test_prune_plat_protects_all_when_wallet_v1_is_unreadable(db):
    led = _led(db)
    ids = [_plat(db, CUTOFF - n) for n in (300, 200, 100)]
    led.meta_set(
        WALLET_META_KEY,
        {"version": 1, "anchor": {"amount": "broken", "ts": 1, "source": "seed"}, "pending": []},
    )
    before_conflict = led.wallet_state()["conflict"]
    assert before_conflict["reason"] == "invalid_wallet"
    stats = led.history_retention_stats(CUTOFF)
    assert stats["plat_deleted"] == 0
    assert stats["kept_invalid_wallet_plat"] == 3
    result = led.prune_history(CUTOFF)
    assert result["plat_deleted"] == 0 and result["changed"] is False
    assert result["revision"] == 0 and result["revision_before"] == 0
    assert {int(r["id"]) for r in db.query("SELECT id FROM ledger_plat")} == set(ids)
    assert led.wallet_state()["conflict"] == before_conflict
    assert led._revision() == 0


def test_prune_plat_protects_ids_from_malformed_overlay_entries(db):
    led = _led(db)
    a = _plat(db, CUTOFF - 500)   # deletable
    b = _plat(db, CUTOFF - 400)   # conflict.pending with a broken delta
    c = _plat(db, CUTOFF - 300)   # nested previous.pending with junk fields
    d = _plat(db, CUTOFF - 200)   # profile unconfirmed entry with broken delta
    e = _plat(db, CUTOFF - 100)   # profile unconfirmed_plat_ids integer
    wallet = {
        "version": 1,
        "anchor": {"amount": 100, "ts": CUTOFF - 1000, "source": "seed"},
        "pending": [],
        "conflict": {
            "reason": "mismatch",
            "pending": [{"id": b, "delta": "bad", "extra": ["junk"]}],
            "previous": {
                "reason": "mismatch",
                "pending": [{"id": c, "delta": None, "ts": "not-a-number"}],
            },
        },
    }
    led.meta_set(WALLET_META_KEY, wallet)
    led.meta_set(
        "profile_reconcile_v1",
        {
            "confirmed_at": 1.0,
            "scope": "profile_numeric",
            "source": "manual_reconcile",
            "unconfirmed_plat_ids": [e],
            "unconfirmed": [{"id": d, "delta": "bad", "ts": "bad"}],
        },
    )
    # conflict content is opaque to the wallet parser: the wallet stays readable
    assert led.wallet_state()["conflict"]["reason"] == "mismatch"
    stats = led.history_retention_stats(CUTOFF)
    assert stats["plat_deleted"] == 1
    assert stats["kept_pending_plat"] == 4
    assert stats["kept_invalid_wallet_plat"] == 0
    result = led.prune_history(CUTOFF)
    assert result["plat_deleted"] == 1
    ids = {int(r["id"]) for r in db.query("SELECT id FROM ledger_plat")}
    assert ids == {b, c, d, e}
    assert a not in ids
    assert led._meta()[WALLET_META_KEY] == wallet


def test_prune_plat_protects_everything_for_suspicious_overlay_entries(db):
    led = _led(db)
    ids = [_plat(db, CUTOFF - n) for n in (300, 200, 100)]
    led.meta_set(
        WALLET_META_KEY,
        {
            "version": 1,
            "anchor": {"amount": 100, "ts": CUTOFF - 1000, "source": "seed"},
            "pending": [],
            "conflict": {"reason": "mismatch", "pending": ["not-a-mapping"]},
        },
    )
    assert led.wallet_state()["conflict"]["reason"] == "mismatch"
    stats = led.history_retention_stats(CUTOFF)
    assert stats["plat_deleted"] == 0
    assert stats["kept_invalid_wallet_plat"] == 3
    result = led.prune_history(CUTOFF)
    assert result["plat_deleted"] == 0 and result["changed"] is False
    assert {int(r["id"]) for r in db.query("SELECT id FROM ledger_plat")} == set(ids)


def test_prune_plat_protects_everything_for_malformed_profile_confirmation(db):
    led = _led(db)
    ids = [_plat(db, CUTOFF - n) for n in (300, 200)]
    led.meta_set("profile_reconcile_v1", "broken-confirmation-record")
    stats = led.history_retention_stats(CUTOFF)
    assert stats["plat_deleted"] == 0
    assert stats["kept_invalid_wallet_plat"] == 2
    result = led.prune_history(CUTOFF)
    assert result["plat_deleted"] == 0
    assert {int(r["id"]) for r in db.query("SELECT id FROM ledger_plat")} == set(ids)

    led.meta_set(
        "profile_reconcile_v1",
        {
            "confirmed_at": 1.0,
            "scope": "profile_numeric",
            "source": "manual_reconcile",
            "unconfirmed_plat_ids": [ids[0], "junk"],
            "unconfirmed": [],
        },
    )
    stats = led.history_retention_stats(CUTOFF)
    assert stats["plat_deleted"] == 0
    assert stats["kept_invalid_wallet_plat"] == 2
    assert {int(r["id"]) for r in db.query("SELECT id FROM ledger_plat")} == set(ids)


# --------------------------------------------------------------------------- balances
def test_prune_balance_keeps_last_old_anchor_all_newer_and_wallet_anchor(db):
    led = _led(db)
    _balance(db, CUTOFF - 300, 10, "seed")
    _balance(db, CUTOFF - 200, 20, "seed")
    keep = _balance(db, CUTOFF - 100, 30, "seed")
    at_cutoff = _balance(db, CUTOFF, 40, "seed")
    newer = _balance(db, NOW - 2 * DAY, 50, "manual_reconcile")
    wallet_record = {
        "version": 1,
        "anchor": {"amount": 50, "ts": CUTOFF - 100, "source": "seed"},
        "pending": [],
        "conflict": None,
    }
    led.meta_set(WALLET_META_KEY, wallet_record)
    rep_before = led.platinum_report(now=NOW)
    wallet_before = led.wallet_state()
    stats = led.history_retention_stats(CUTOFF)
    assert stats["balance_deleted"] == 2
    assert stats["kept_balance_anchor"] == 1
    assert stats["kept_newer_balance"] == 2
    result = led.prune_history(CUTOFF)
    assert result["balance_deleted"] == 2
    left = [int(r["id"]) for r in db.query("SELECT id FROM ledger_balance ORDER BY ts, id")]
    assert left == [keep, at_cutoff, newer]
    rep_after = led.platinum_report(now=NOW)
    for period in ("today", "week", "month"):
        assert rep_after[period]["balance_start"] == rep_before[period]["balance_start"]
    assert rep_before["month"]["balance_start"] == 40
    assert rep_before["today"]["balance_start"] == 50
    assert rep_after["balance_now"] == rep_before["balance_now"] == 50
    assert led.wallet_state() == wallet_before
    assert led._meta()[WALLET_META_KEY] == wallet_record


# --------------------------------------------------------------------------- untouched tables
def test_prune_leaves_state_ranks_meta_inventory_wf_and_user_version_untouched(db):
    led = _led(db)
    WfOrderStore(db)
    db.execute(
        "INSERT INTO ledger_state (section, ref, qty, updated_at) VALUES ('stack', ?, 9, 1.0)",
        (KUVA,),
    )
    db.execute(
        "INSERT INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('upgrade', '/m/test', 2, 1.0)"
    )
    db.execute(
        "INSERT INTO ledger_upgrade_ranks (ref, rank, qty, updated_at) "
        "VALUES ('/m/test', 5, 2, 1.0)"
    )
    db.execute(
        "INSERT INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', '/bp/test', 123, 1.0)"
    )
    db.execute(
        "INSERT INTO inventory_stacks (game_ref, item_count, sections, updated_at) "
        "VALUES (?, 3, '[]', 5)",
        (KUVA,),
    )
    db.execute("INSERT INTO inventory_meta (key, value) VALUES ('marker', 'keep')")
    db.execute(
        "INSERT INTO wf_orders_seen (account, order_id, item_id, baseline_qty, quantity, "
        "first_seen, last_seen) VALUES ('acc', 'ord', 'item', 1, 0, 1.0, 2.0)"
    )
    db.execute(
        "INSERT INTO wf_sale_applied (sale_key, account, order_id, qty, applied_at) "
        "VALUES ('k', 'acc', 'ord', 1, 1.0)"
    )
    led.meta_set(WALLET_META_KEY, {
        "version": 1,
        "anchor": {"amount": 100, "ts": CUTOFF - 1000, "source": "seed"},
        "pending": [],
        "conflict": None,
    })
    led.meta_set("scalars_v1", {
        "credits": {"as_of": 1.0, "source": "snapshot", "confidence": "exact"}
    })
    led.meta_set("profile_reconcile_v1", {
        "confirmed_at": 1.0, "scope": "profile_numeric", "source": "manual_reconcile",
        "checked_fields": ["platinum"], "changed_fields": [],
    })
    _event(db, CUTOFF - 10, resolved=1)   # deleted
    _event(db, CUTOFF - 20, resolved=0)   # kept
    _plat(db, CUTOFF - 10)                # deleted
    _balance(db, CUTOFF - 20, 1)          # kept as the old anchor (only old row)
    _balance(db, CUTOFF - 10, 2)          # kept as the old anchor (latest old)
    _balance(db, CUTOFF + 5, 3)           # kept (newer)

    untouched = (
        "ledger_state", "ledger_upgrade_ranks", "inventory_stacks", "inventory_meta",
        "wf_orders_seen", "wf_sale_applied", "wf_sale_observations", "wf_order_accounts",
    )
    before = {table: _rows(db, table) for table in untouched}
    meta_before = led._meta()
    user_version_before = db.query_one("PRAGMA user_version")["user_version"]

    result = led.prune_history(CUTOFF)
    assert result["changed"] is True
    assert result["events_deleted"] == 1
    assert result["plat_deleted"] == 1
    assert result["balance_deleted"] == 1
    for table in untouched:
        assert _rows(db, table) == before[table], table
    meta_after = led._meta()
    last = meta_after.pop(RETENTION_META_KEY)
    assert meta_after == meta_before
    assert last["backup"] is None
    assert db.query_one("PRAGMA user_version")["user_version"] == user_version_before


# --------------------------------------------------------------------------- backup
def test_backup_is_created_before_delete_and_its_path_is_returned(db, tmp_path):
    led = _led(db)
    _event(db, CUTOFF - 10)
    _event(db, CUTOFF - 5, resolved=0)
    _plat(db, CUTOFF - 10)
    _balance(db, CUTOFF - 10, 1)
    _balance(db, CUTOFF - 5, 2)
    dest = tmp_path / "backups" / "pre-retention.sqlite"
    result = led.prune_history(CUTOFF, backup=dest)
    assert result["backup"] == str(dest)
    assert dest.is_file()
    con = sqlite3.connect(str(dest))
    try:
        assert con.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == 2
        assert con.execute("SELECT COUNT(*) FROM ledger_plat").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM ledger_balance").fetchone()[0] == 2
    finally:
        con.close()
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1
    assert result["events_deleted"] == 1
    assert result["plat_deleted"] == 1
    assert result["balance_deleted"] == 1
    assert led.meta_get(RETENTION_META_KEY)["backup"] == str(dest)


def test_failed_backup_prevents_prune_and_changes_nothing(db, tmp_path, monkeypatch):
    led = _led(db)
    _event(db, CUTOFF - 10)
    _event(db, CUTOFF - 5, resolved=0)
    _plat(db, CUTOFF - 10)
    _balance(db, CUTOFF - 10, 1)
    _balance(db, CUTOFF - 5, 2)
    before = {
        "events": _rows(db, "ledger_events"),
        "plat": _rows(db, "ledger_plat"),
        "balance": _rows(db, "ledger_balance"),
        "meta": led._meta(),
        "revision": led._revision(),
    }
    # a directory is refused by Database.backup (and never treated as a file)
    with pytest.raises(Exception):
        led.prune_history(CUTOFF, backup=tmp_path)
    assert {
        "events": _rows(db, "ledger_events"),
        "plat": _rows(db, "ledger_plat"),
        "balance": _rows(db, "ledger_balance"),
        "meta": led._meta(),
        "revision": led._revision(),
    } == before

    calls = []

    def boom(dest):
        calls.append(str(dest))
        raise RuntimeError("backup failed")

    monkeypatch.setattr(db, "backup", boom)
    target = tmp_path / "never-created.sqlite"
    with pytest.raises(RuntimeError, match="backup failed"):
        led.prune_history(CUTOFF, backup=target)
    assert calls == [str(target)]
    assert not target.exists()
    assert {
        "events": _rows(db, "ledger_events"),
        "plat": _rows(db, "ledger_plat"),
        "balance": _rows(db, "ledger_balance"),
        "meta": led._meta(),
        "revision": led._revision(),
    } == before
    assert RETENTION_META_KEY not in led._meta()


def test_successful_backup_stays_on_disk_when_the_delete_transaction_fails(
    db, tmp_path, monkeypatch
):
    led = _led(db)
    _event(db, CUTOFF - 10)
    _event(db, CUTOFF - 5, resolved=0)
    _plat(db, CUTOFF - 10)
    _balance(db, CUTOFF - 10, 1)
    _balance(db, CUTOFF - 5, 2)
    before = {
        "events": _rows(db, "ledger_events"),
        "plat": _rows(db, "ledger_plat"),
        "balance": _rows(db, "ledger_balance"),
        "meta": led._meta(),
        "revision": led._revision(),
    }
    dest = tmp_path / "backups" / "before-failed-prune.sqlite"
    original = ledger_module._LedgerConnection.execute

    def broken(self, sql, params=()):
        if "DELETE FROM ledger_plat" in sql:
            raise sqlite3.OperationalError("simulated delete failure")
        return original(self, sql, params)

    monkeypatch.setattr(ledger_module._LedgerConnection, "execute", broken)
    with pytest.raises(sqlite3.OperationalError, match="simulated delete failure"):
        led.prune_history(CUTOFF, backup=dest)
    # the backup is a normal pre-prune snapshot and is NOT rolled back
    assert dest.is_file()
    con = sqlite3.connect(str(dest))
    try:
        assert con.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == 2
        assert con.execute("SELECT COUNT(*) FROM ledger_plat").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM ledger_balance").fetchone()[0] == 2
    finally:
        con.close()
    # the live DB transaction was fully rolled back
    assert {
        "events": _rows(db, "ledger_events"),
        "plat": _rows(db, "ledger_plat"),
        "balance": _rows(db, "ledger_balance"),
        "meta": led._meta(),
        "revision": led._revision(),
    } == before
    assert led._revision() == 0
    assert RETENTION_META_KEY not in led._meta()


# --------------------------------------------------------------------------- cancellation / no-op
def test_empty_db_and_noop_are_successful_with_zero_counts_and_no_epoch_bump(db):
    led = _led(db)
    stats = led.history_retention_stats(CUTOFF)
    assert stats["changed"] is False
    assert stats["events_deleted"] == 0 and stats["plat_deleted"] == 0
    assert stats["balance_deleted"] == 0
    result = led.prune_history(CUTOFF)
    assert result["changed"] is False
    assert result["events_deleted"] == 0 and result["plat_deleted"] == 0
    assert result["balance_deleted"] == 0
    assert result["revision"] == 0 and result["revision_before"] == 0
    assert led._revision() == 0
    assert db.query_one("PRAGMA user_version")["user_version"] >= 1
    assert led.meta_get(RETENTION_META_KEY)["changed"] is False

    _event(db, CUTOFF, resolved=1)
    _event(db, CUTOFF - 100, resolved=0)
    _plat(db, CUTOFF + 5)
    _balance(db, CUTOFF - 10, 5)
    led._bump_revision()
    result = led.prune_history(CUTOFF)
    assert result["changed"] is False and result["balance_deleted"] == 0
    assert result["kept_balance_anchor"] == 1
    assert result["revision"] == 1 and result["revision_before"] == 1
    assert led._revision() == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 2
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1


# --------------------------------------------------------------------------- rollback
@pytest.mark.parametrize(
    "fail_on",
    [
        "DELETE FROM ledger_plat",
        "INSERT OR REPLACE INTO ledger_revision",
        "INSERT OR REPLACE INTO ledger_meta",
    ],
)
def test_prune_rolls_back_deletes_epoch_and_meta_together_on_error(db, monkeypatch, fail_on):
    led = _led(db)
    _event(db, CUTOFF - 10)
    _event(db, CUTOFF - 5, resolved=0)
    _plat(db, CUTOFF - 10)
    _balance(db, CUTOFF - 10, 1)
    _balance(db, CUTOFF - 5, 2)
    led._bump_revision()  # starting epoch = 1
    led.meta_set("marker", {"keep": True})
    before = {
        "events": _rows(db, "ledger_events"),
        "plat": _rows(db, "ledger_plat"),
        "balance": _rows(db, "ledger_balance"),
        "meta": led._meta(),
        "revision": led._revision(),
    }
    original = ledger_module._LedgerConnection.execute

    def broken(self, sql, params=()):
        if fail_on in sql:
            raise sqlite3.OperationalError("simulated failure: " + fail_on)
        return original(self, sql, params)

    monkeypatch.setattr(ledger_module._LedgerConnection, "execute", broken)
    with pytest.raises(sqlite3.OperationalError, match="simulated failure"):
        led.prune_history(CUTOFF)
    assert {
        "events": _rows(db, "ledger_events"),
        "plat": _rows(db, "ledger_plat"),
        "balance": _rows(db, "ledger_balance"),
        "meta": led._meta(),
        "revision": led._revision(),
    } == before
    assert led._revision() == 1
    assert RETENTION_META_KEY not in led._meta()


# --------------------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "bad",
    [
        0, -1, -CUTOFF, NOW + 1, NOW, NOW - 10,
        NOW - RETENTION_MIN_AGE_SECONDS + 1,
        float("nan"), float("inf"), float("-inf"),
        True, False, "1700000000", None,
    ],
)
def test_invalid_cutoff_is_refused_before_backup_or_changes(db, tmp_path, bad):
    led = _led(db)
    _event(db, CUTOFF - 10)
    _plat(db, CUTOFF - 10)
    before_events = _rows(db, "ledger_events")
    before_plat = _rows(db, "ledger_plat")
    backup = tmp_path / "never.sqlite"
    with pytest.raises(LedgerRetentionError):
        led.history_retention_stats(bad)
    with pytest.raises(LedgerRetentionError):
        led.prune_history(bad)
    with pytest.raises(LedgerRetentionError):
        led.prune_history(bad, backup=backup)
    assert not backup.exists()
    assert _rows(db, "ledger_events") == before_events
    assert _rows(db, "ledger_plat") == before_plat
    assert led._revision() == 0
    assert RETENTION_META_KEY not in led._meta()


def test_cutoff_exactly_one_day_old_is_accepted(db):
    led = _led(db)
    cutoff = NOW - RETENTION_MIN_AGE_SECONDS
    _event(db, cutoff - 1)
    result = led.prune_history(cutoff)
    assert result["events_deleted"] == 1
    assert result["before_ts"] == cutoff


def test_retention_cutoff_days_validation():
    now = 1_800_000_000.0
    assert RETENTION_DEFAULT_DAYS == 90
    assert retention_cutoff(1, now=now) == now - 86400.0
    assert retention_cutoff(RETENTION_DEFAULT_DAYS, now=now) == now - 90 * 86400.0
    assert retention_cutoff(RETENTION_MAX_DAYS, now=now) == now - 3650 * 86400.0
    for bad in (0, -1, True, False, 1.0, 1.5, "7", None, RETENTION_MAX_DAYS + 1):
        with pytest.raises(LedgerRetentionError):
            retention_cutoff(bad, now=now)


# --------------------------------------------------------------------------- invariants after prune
def test_report_wallet_pending_unresolved_and_consume_deficits_survive_prune(db):
    led = _led(db)
    led.apply_snapshot(_snap(), "seed", ts=NOW - 100 * DAY)
    p1 = led.add_plat(25, "trade", "X", 1, 25, ts=NOW - 80 * DAY)
    led.apply_snapshot(
        InventorySnapshot(stacks={KUVA: 5}, platinum=125), "seed", ts=NOW - 70 * DAY
    )
    assert led.wallet_state()["pending"] == []  # p1 confirmed by the snapshot
    p2 = led.add_plat(10, "trade", "Y", 1, 10, ts=NOW - 50 * DAY)  # old pending, stays
    led.add_event(
        "stack", KUVA, -2, "snapshot", source="seed", ts=NOW - 60 * DAY, resolved=0
    )
    deficit_id = int(
        db.query_one("SELECT id FROM ledger_events WHERE resolved=0 ORDER BY id LIMIT 1")["id"]
    )
    led.add_event("stack", KUVA, 1, "drop", source="seed", ts=NOW - 45 * DAY, resolved=1)
    p3 = led.add_plat(5, "trade", "Z", 1, 5, ts=NOW - 2 * DAY)  # fresh pending
    token = led.stack_reconcile_token()
    assert token["epoch"] == led._revision()
    rep_before = led.platinum_report(now=NOW)
    pending_before = [int(p["id"]) for p in led.wallet_state()["pending"]]
    assert pending_before == [p2, p3]
    assert rep_before["balance_now"] == 140
    assert led.unresolved_count() == 1
    state_before = led.state()
    assert led.balance_now() == 140

    result = led.prune_history(CUTOFF)
    assert result["changed"] is True
    assert result["plat_deleted"] == 1  # p1 only (old, confirmed, no dedupe)
    assert result["kept_pending_plat"] == 1  # p2 (old but in wallet_v1.pending)
    assert result["events_deleted"] >= 1
    assert result["balance_deleted"] == 1
    assert result["kept_balance_anchor"] == 1
    assert led._revision() == token["epoch"] + 1

    rep_after = led.platinum_report(now=NOW)
    for period in ("today", "week", "month"):
        for key in (
            "earned", "spent", "net", "count", "balance_start", "balance_end",
            "balance_delta", "balance_earned", "balance_spent", "unexplained",
        ):
            assert rep_after[period][key] == rep_before[period][key], (period, key)
    assert rep_after["balance_now"] == 140 == rep_before["balance_now"]
    assert [int(p["id"]) for p in rep_after["wallet"]["pending"]] == [p2, p3]
    assert led.balance_now() == 140
    assert led.unresolved_count() == 1
    assert [int(r["id"]) for r in led.unresolved(50)] == [deficit_id]
    assert led.state() == state_before
    assert led.to_snapshot().platinum == 140
    assert {int(r["id"]) for r in db.query("SELECT id FROM ledger_plat")} == {p2, p3}

    # an old token is invalidated by the epoch bump (it cannot write after prune)
    with pytest.raises(StackReconcileConflict):
        led.reconcile_stack(
            token["rows"], {}, token["event_hi"], revision=token["revision"],
            epoch=token["epoch"],
        )
    # unresolved deficits of any age are still explainable after prune
    explained = led.consume_deficits(KUVA, 2, reason="sale", detail="after prune")
    assert explained == 2
    assert led.unresolved_count() == 0
    assert led.state() == state_before  # explanation only: state is not changed again
    assert db.query_one(
        "SELECT resolved FROM ledger_events WHERE id = ?", (deficit_id,)
    )["resolved"] == 1
    # the old deficit is now resolved: it became eligible for a later prune
    rev_before_second = led._revision()
    again = led.prune_history(CUTOFF)
    assert again["changed"] is True and again["events_deleted"] == 1
    assert again["revision"] == rev_before_second + 1
    assert db.query_one("SELECT id FROM ledger_events WHERE id = ?", (deficit_id,)) is None
    assert led._revision() == again["revision"]


# --------------------------------------------------------------------------- stage 15: wf_* evidence
def _wf_schema(db):
    store = WfOrderStore(db)
    store.ensure_schema()
    return store


def _wf_obs(
    db,
    state,
    *,
    account="acc",
    order_id="ord",
    confirmed_at=None,
    last_checked=None,
    order_json="{}",
):
    db.execute(
        "INSERT INTO wf_sale_observations "
        "(account, order_id, item_id, state, first_detected, last_checked, "
        "confirmed_at, order_json) VALUES (?, ?, '/item', ?, ?, ?, ?, ?)",
        (
            account,
            order_id,
            state,
            CUTOFF - 1000,
            CUTOFF - 1000 if last_checked is None else last_checked,
            confirmed_at,
            order_json,
        ),
    )
    return _last_id(db)


def _wf_seen(
    db,
    *,
    account="acc",
    order_id="ord",
    baseline_qty=0,
    state="gone",
    source="poll",
    last_seen=None,
):
    db.execute(
        "INSERT INTO wf_orders_seen (account, order_id, item_id, baseline_qty, quantity, "
        "first_seen, last_seen, state, source) VALUES (?, ?, '/item', ?, 0, ?, ?, ?, ?)",
        (
            account,
            order_id,
            baseline_qty,
            CUTOFF - 1000,
            CUTOFF - 100 if last_seen is None else last_seen,
            state,
            source,
        ),
    )


def _wf_order(oid="o1", qty=2, platinum=7, **extra):
    order = {
        "id": oid,
        "itemId": "item-1",
        "type": "sell",
        "platinum": platinum,
        "quantity": qty,
        "visible": True,
        "perTrade": 1,
    }
    order.update(extra)
    return order


def _wf_key_counts(stats):
    return {k: v for k, v in stats.items() if k.startswith("wf_")}


def _wf_tables(db):
    return {
        r["name"]
        for r in db.query("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'wf_%'")
    }


def test_wf_missing_tables_in_legacy_db_are_zero_and_never_created_by_preview_or_prune(db):
    led = _led(db)
    _event(db, CUTOFF - 10)
    assert not _wf_tables(db)
    stats = led.history_retention_stats(CUTOFF)
    assert stats["events_deleted"] == 1  # ledger retention still works
    assert stats["changed"] is True
    for key, value in _wf_key_counts(stats).items():
        assert value == 0, key
    assert stats["wf_sale_applied_kept"] == 0 and stats["wf_order_accounts_kept"] == 0
    assert not _wf_tables(db)  # preview never creates schema
    result = led.prune_history(CUTOFF)
    assert result["events_deleted"] == 1 and result["changed"] is True
    assert result["wf_observations_deleted"] == 0 and result["wf_orders_seen_deleted"] == 0
    assert not _wf_tables(db)  # prune never creates schema either
    last = led.meta_get(RETENTION_META_KEY)
    assert last["wf_observations_deleted"] == 0 and last["wf_sale_applied_kept"] == 0


def test_wf_partial_legacy_db_counts_existing_tables_without_recreating_others(db):
    led = _led(db)
    _wf_schema(db)
    db.execute("DROP TABLE wf_sale_observations")
    db.execute("DROP TABLE wf_orders_seen")
    db.execute(
        "INSERT INTO wf_sale_applied (sale_key, account, order_id, qty, applied_at) "
        "VALUES ('k1', 'acc', 'ord', 1, ?)",
        (CUTOFF - 100,),
    )
    db.execute(
        "INSERT INTO wf_order_accounts (account, seeded_at, last_reconcile) "
        "VALUES ('acc', ?, ?)",
        (CUTOFF - 500, CUTOFF - 100),
    )
    stats = led.history_retention_stats(CUTOFF)
    assert stats["wf_sale_applied_kept"] == 1
    assert stats["wf_order_accounts_kept"] == 1
    assert stats["wf_observations_deleted"] == 0 and stats["wf_orders_seen_deleted"] == 0
    assert stats["changed"] is False
    result = led.prune_history(CUTOFF)
    assert result["changed"] is False and result["revision"] == 0
    assert result["wf_sale_applied_kept"] == 1 and result["wf_order_accounts_kept"] == 1
    assert _wf_tables(db) == {"wf_sale_applied", "wf_order_accounts"}
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_sale_applied")["n"] == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_order_accounts")["n"] == 1


def test_wf_table_with_unexpected_columns_is_never_deleted_or_created(db):
    led = _led(db)
    db.execute("CREATE TABLE wf_orders_seen (k TEXT PRIMARY KEY, v TEXT)")
    db.execute("INSERT INTO wf_orders_seen (k, v) VALUES ('a', 'b')")
    stats = led.history_retention_stats(CUTOFF)
    assert stats["wf_orders_seen_deleted"] == 0
    assert stats["wf_orders_seen_kept_invalid"] == 1
    assert stats["changed"] is False
    result = led.prune_history(CUTOFF)
    assert result["changed"] is False
    assert _rows(db, "wf_orders_seen") == [{"k": "a", "v": "b"}]
    assert _wf_tables(db) == {"wf_orders_seen"}


def test_prune_wf_observations_only_old_valid_terminal_rows(db):
    led = _led(db)
    _wf_schema(db)
    deleted = {
        "applied_old": _wf_obs(db, "applied", order_id="a-old", confirmed_at=CUTOFF - 100),
        "rejected_old": _wf_obs(db, "rejected", order_id="r-old", confirmed_at=CUTOFF - 1),
        "obsolete_old": _wf_obs(db, "obsolete", order_id="o-old", last_checked=CUTOFF - 1),
        "obsolete_tiny_ts": _wf_obs(
            db, "obsolete", order_id="o-tiny", last_checked=1.0
        ),
    }
    newer = {
        "applied_boundary": _wf_obs(db, "applied", order_id="a-eq", confirmed_at=CUTOFF),
        "rejected_boundary": _wf_obs(db, "rejected", order_id="r-eq", confirmed_at=CUTOFF),
        "obsolete_boundary": _wf_obs(db, "obsolete", order_id="o-eq", last_checked=CUTOFF),
        # applied/rejected are judged by confirmed_at, never by last_checked
        "applied_newer_old_checked": _wf_obs(
            db, "applied", order_id="a-new", confirmed_at=CUTOFF + 50,
            last_checked=CUTOFF - 500,
        ),
        "obsolete_newer": _wf_obs(
            db, "obsolete", order_id="o-new", last_checked=CUTOFF + 50
        ),
    }
    pending = {
        "pending_old": _wf_obs(
            db, "pending", order_id="p-old", last_checked=CUTOFF - 500
        ),
        "pending_broken_json": _wf_obs(
            db, "pending", order_id="p-broken", last_checked=CUTOFF - 500,
            order_json="{broken",
        ),
        "pending_new": _wf_obs(
            db, "pending", order_id="p-new", last_checked=CUTOFF + 100
        ),
    }
    invalid = {
        "applied_no_time": _wf_obs(db, "applied", order_id="a-none", confirmed_at=None),
        "rejected_text_time": _wf_obs(
            db, "rejected", order_id="r-text", confirmed_at="not-a-time"
        ),
        "applied_inf_time": _wf_obs(
            db, "applied", order_id="a-inf", confirmed_at=float("inf")
        ),
        "applied_nan_time": _wf_obs(
            db, "applied", order_id="a-nan", confirmed_at=float("nan")
        ),
        "obsolete_zero_time": _wf_obs(
            db, "obsolete", order_id="o-zero", last_checked=0
        ),
        "obsolete_negative_time": _wf_obs(
            db, "obsolete", order_id="o-neg", last_checked=-5
        ),
        "unknown_state": _wf_obs(
            db, "mystery", order_id="m-old", confirmed_at=CUTOFF - 100,
            last_checked=CUTOFF - 100,
        ),
        "applied_broken_json": _wf_obs(
            db, "applied", order_id="a-broken", confirmed_at=CUTOFF - 100,
            order_json="not-json",
        ),
        "obsolete_json_array": _wf_obs(
            db, "obsolete", order_id="o-array", last_checked=CUTOFF - 100,
            order_json="[]",
        ),
        "applied_json_null": _wf_obs(
            db, "applied", order_id="a-null", confirmed_at=CUTOFF - 100,
            order_json="null",
        ),
        "rejected_broken_json": _wf_obs(
            db, "rejected", order_id="r-broken", confirmed_at=CUTOFF - 100,
            order_json="{",
        ),
    }
    total = len(deleted) + len(newer) + len(pending) + len(invalid)
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_sale_observations")["n"] == total
    expected = {
        "wf_observations_deleted": len(deleted),
        "wf_observations_deleted_applied": 1,
        "wf_observations_deleted_rejected": 1,
        "wf_observations_deleted_obsolete": 2,
        "wf_observations_kept_pending": len(pending),
        "wf_observations_kept_newer": len(newer),
        "wf_observations_kept_invalid": len(invalid),
    }

    stats = led.history_retention_stats(CUTOFF)
    for key, value in expected.items():
        assert stats[key] == value, key
    assert stats["changed"] is True and stats["dry_run"] is True and stats["revision"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_sale_observations")["n"] == total
    assert RETENTION_META_KEY not in led._meta()

    result = led.prune_history(CUTOFF)
    for key, value in expected.items():
        assert result[key] == value, key
    assert result["changed"] is True and result["dry_run"] is False
    assert result["revision"] == 1 and result["revision_before"] == 0
    assert result["events_deleted"] == 0 and result["plat_deleted"] == 0
    assert result["balance_deleted"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_sale_observations")["n"] == (
        len(newer) + len(pending) + len(invalid)
    )
    remaining = {r["id"] for r in db.query("SELECT id FROM wf_sale_observations")}
    assert remaining == set(newer.values()) | set(pending.values()) | set(invalid.values())
    assert not (remaining & set(deleted.values()))
    last = led.meta_get(RETENTION_META_KEY)
    for key, value in expected.items():
        assert last[key] == value, key
    assert last["changed"] is True and last["before_ts"] == CUTOFF
    assert last["revision"] == 1 and last["dry_run"] is False and last["at"] == NOW

    # dry-run after the prune: nothing more qualifies, pending/newer/invalid counts stay
    again = led.history_retention_stats(CUTOFF)
    assert again["changed"] is False and again["wf_observations_deleted"] == 0
    assert again["wf_observations_kept_pending"] == len(pending)
    assert again["wf_observations_kept_newer"] == len(newer)
    assert again["wf_observations_kept_invalid"] == len(invalid)


def test_prune_wf_orders_seen_only_empty_old_non_tombstone_without_pending(db, tmp_path):
    led = _led(db)
    _wf_schema(db)
    pending_id = _wf_obs(
        db, "pending", account="acc", order_id="held", last_checked=CUTOFF - 500
    )
    other_pending_id = _wf_obs(
        db, "pending", account="acc", order_id="p-only", last_checked=CUTOFF - 500
    )
    # an obsolete observation for the same pair does NOT protect the gone row
    _wf_obs(
        db, "obsolete", account="acc", order_id="obs-only", last_checked=CUTOFF - 100
    )
    deleted_sources = ("poll", "seed", "pending_reseed", "own_update", "rejected")
    for source in deleted_sources:
        _wf_seen(db, order_id=f"del-{source}", source=source)
    _wf_seen(db, order_id="obs-only", source="poll")  # only an obsolete obs: deletable
    _wf_seen(db, order_id="other", source="poll")  # pending is for a DIFFERENT order id
    _wf_seen(db, account="acc2", order_id="held", source="poll")  # different account
    protected = (
        ("active-zero", dict(state="active", baseline_qty=0, source="poll")),
        ("active-positive", dict(state="active", baseline_qty=1, source="poll")),
        ("gone-positive", dict(state="gone", baseline_qty=2, source="poll")),
        ("tomb-delete", dict(state="gone", baseline_qty=0, source="own_delete")),
        ("tomb-sold", dict(state="gone", baseline_qty=0, source="own_sold")),
        ("tomb-confirmed", dict(state="gone", baseline_qty=0, source="confirmed_sale")),
        ("gone-positive-rejected", dict(state="gone", baseline_qty=1, source="rejected")),
    )
    for order_id, fields in protected:
        _wf_seen(db, order_id=order_id, **fields)
    _wf_seen(db, order_id="held", source="poll")  # protected by pending (acc, held)
    _wf_seen(db, order_id="fresh-boundary", source="poll", last_seen=CUTOFF)
    _wf_seen(db, order_id="fresh", source="poll", last_seen=CUTOFF + 50)
    malformed = (
        ("unknown-source", dict(source="mystery")),
        ("bad-last-zero", dict(last_seen=0)),
        ("bad-last-negative", dict(last_seen=-5)),
        ("bad-last-text", dict(last_seen="not-a-time")),
        ("bad-base-text", dict(baseline_qty="corrupt")),
        ("bad-base-negative", dict(baseline_qty=-1)),
        ("bad-base-float", dict(baseline_qty=0.5)),
        ("bad-state", dict(state="frozen")),
    )
    for order_id, fields in malformed:
        _wf_seen(db, order_id=order_id, **fields)
    total_seen = 5 + 1 + 1 + 1 + len(protected) + 1 + 2 + len(malformed)
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_orders_seen")["n"] == total_seen
    expected = {
        "wf_observations_deleted": 1,  # only the obsolete obs for obs-only, old & valid
        "wf_observations_deleted_obsolete": 1,
        "wf_observations_kept_pending": 2,
        "wf_orders_seen_deleted": 8,
        "wf_orders_seen_kept_protected": len(protected),
        "wf_orders_seen_kept_pending": 1,
        "wf_orders_seen_kept_newer": 2,
        "wf_orders_seen_kept_invalid": len(malformed),
    }
    stats = led.history_retention_stats(CUTOFF)
    for key, value in expected.items():
        assert stats[key] == value, key
    assert (
        stats["wf_orders_seen_deleted"]
        + stats["wf_orders_seen_kept_protected"]
        + stats["wf_orders_seen_kept_pending"]
        + stats["wf_orders_seen_kept_newer"]
        + stats["wf_orders_seen_kept_invalid"]
        == total_seen
    )
    assert stats["changed"] is True
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_orders_seen")["n"] == total_seen
    assert led._revision() == 0

    dest = tmp_path / "backups" / "wf-seen.sqlite"
    result = led.prune_history(CUTOFF, backup=dest)
    for key, value in expected.items():
        assert result[key] == value, key
    assert result["changed"] is True
    assert result["events_deleted"] == 0 and result["plat_deleted"] == 0
    assert result["balance_deleted"] == 0
    assert result["revision"] == 1 and result["revision_before"] == 0
    assert result["backup"] == str(dest) and dest.is_file()
    assert led._revision() == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_orders_seen")["n"] == (
        total_seen - 8
    )
    remaining_ids = {r["order_id"] for r in db.query("SELECT order_id FROM wf_orders_seen")}
    for source in deleted_sources:
        assert f"del-{source}" not in remaining_ids
    assert not {"obs-only", "other"} & remaining_ids
    assert not [
        r for r in db.query("SELECT account, order_id FROM wf_orders_seen")
        if (r["account"], r["order_id"]) == ("acc2", "held")
    ]
    assert {
        "active-zero", "active-positive", "gone-positive", "tomb-delete", "tomb-sold",
        "tomb-confirmed", "gone-positive-rejected", "held", "fresh-boundary", "fresh",
    } <= remaining_ids
    for order_id, _fields in malformed:
        assert order_id in remaining_ids
    obs_ids_left = {r["id"] for r in db.query("SELECT id FROM wf_sale_observations")}
    assert obs_ids_left == {pending_id, other_pending_id}
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 0
    last = led.meta_get(RETENTION_META_KEY)
    for key, value in expected.items():
        assert last[key] == value, key
    assert last["backup"] == str(dest) and last["revision"] == 1
    assert last["changed"] is True and last["dry_run"] is False
    # the backup is the pre-prune snapshot
    con = sqlite3.connect(str(dest))
    try:
        assert con.execute("SELECT COUNT(*) FROM wf_orders_seen").fetchone()[0] == total_seen
        assert con.execute("SELECT COUNT(*) FROM wf_sale_observations").fetchone()[0] == 3
    finally:
        con.close()

    again = led.history_retention_stats(CUTOFF)
    assert again["changed"] is False
    assert again["wf_orders_seen_deleted"] == 0 and again["wf_observations_deleted"] == 0
    noop = led.prune_history(CUTOFF)
    assert noop["changed"] is False and noop["revision"] == 1
    assert noop["revision_before"] == 1 and led._revision() == 1
    assert led.meta_get(RETENTION_META_KEY)["changed"] is False


def test_wf_only_prune_requires_backup_bumps_epoch_and_records_meta(db, tmp_path, monkeypatch):
    led = _led(db)
    _wf_schema(db)
    obs_id = _wf_obs(db, "applied", order_id="o-old", confirmed_at=CUTOFF - 100)
    _wf_seen(db, order_id="o-old")
    db.execute(
        "INSERT INTO wf_sale_applied (sale_key, account, order_id, obs_id, qty, platinum, "
        "total, applied_at) VALUES ('wf-sale:acc:o-old:1', 'acc', 'o-old', ?, 1, 7, 7, ?)",
        (obs_id, CUTOFF - 100),
    )
    db.execute(
        "INSERT INTO wf_order_accounts (account, seeded_at, last_reconcile) VALUES ('acc', ?, ?)",
        (CUTOFF - 500, CUTOFF - 100),
    )
    before = {
        "obs": _rows(db, "wf_sale_observations"),
        "seen": _rows(db, "wf_orders_seen"),
        "applied": _rows(db, "wf_sale_applied"),
        "accounts": _rows(db, "wf_order_accounts"),
        "meta": led._meta(),
        "revision": led._revision(),
    }
    stats = led.history_retention_stats(CUTOFF)
    assert stats["changed"] is True
    assert stats["wf_observations_deleted"] == 1
    assert stats["wf_orders_seen_deleted"] == 1
    assert stats["wf_sale_applied_kept"] == 1 and stats["wf_order_accounts_kept"] == 1
    assert stats["events_deleted"] == 0 and stats["plat_deleted"] == 0
    assert stats["balance_deleted"] == 0 and stats["dry_run"] is True
    assert stats["revision"] == 0
    assert _rows(db, "wf_sale_observations") == before["obs"]
    assert _rows(db, "wf_orders_seen") == before["seen"]
    assert RETENTION_META_KEY not in led._meta()

    # a failing backup means: no deletes, no epoch bump, no meta record
    def boom(dest):
        raise RuntimeError("wf backup failed")

    monkeypatch.setattr(db, "backup", boom)
    target = tmp_path / "never.sqlite"
    with pytest.raises(RuntimeError, match="wf backup failed"):
        led.prune_history(CUTOFF, backup=target)
    assert not target.exists()
    assert {
        "obs": _rows(db, "wf_sale_observations"),
        "seen": _rows(db, "wf_orders_seen"),
        "applied": _rows(db, "wf_sale_applied"),
        "accounts": _rows(db, "wf_order_accounts"),
        "meta": led._meta(),
        "revision": led._revision(),
    } == before
    monkeypatch.undo()

    dest = tmp_path / "backups" / "wf-only.sqlite"
    result = led.prune_history(CUTOFF, backup=dest)
    comparable = {
        k: v for k, v in stats.items()
        if k not in ("dry_run", "revision")
    }
    for key, value in comparable.items():
        assert result[key] == value, key
    assert result["changed"] is True and result["dry_run"] is False
    assert result["revision"] == 1 and result["revision_before"] == 0
    assert result["backup"] == str(dest) and result["at"] == NOW
    assert result["before_ts"] == CUTOFF
    assert led._revision() == 1
    assert db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_sale_observations")["n"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_orders_seen")["n"] == 0
    # permanent evidence survived
    assert _rows(db, "wf_sale_applied") == before["applied"]
    assert _rows(db, "wf_order_accounts") == before["accounts"]
    last = led.meta_get(RETENTION_META_KEY)
    for key in (
        "before_ts", "at", "backup", "changed", "revision", "revision_before", "dry_run",
        "wf_observations_deleted", "wf_orders_seen_deleted", "wf_sale_applied_kept",
        "wf_order_accounts_kept", "events_deleted", "plat_deleted", "balance_deleted",
        "kept_unresolved", "kept_pending_plat", "kept_dedupe_events", "kept_balance_anchor",
    ):
        assert last[key] == result[key], key
    assert last["changed"] is True and last["revision"] == 1
    # a wf-only prune does not touch ledger tables other than meta/revision
    assert led._meta() == {RETENTION_META_KEY: last}
    # the backup is the pre-prune snapshot
    con = sqlite3.connect(str(dest))
    try:
        assert con.execute("SELECT COUNT(*) FROM wf_sale_observations").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM wf_orders_seen").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM wf_sale_applied").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM wf_order_accounts").fetchone()[0] == 1
    finally:
        con.close()

    # no-op second run keeps the epoch, still records the fresh no-op meta
    again = led.prune_history(CUTOFF)
    assert again["changed"] is False and again["revision"] == 1
    assert again["revision_before"] == 1 and again["wf_observations_deleted"] == 0
    assert again["wf_orders_seen_deleted"] == 0
    assert again["wf_sale_applied_kept"] == 1 and again["wf_order_accounts_kept"] == 1
    assert led._revision() == 1
    assert led.meta_get(RETENTION_META_KEY)["changed"] is False
    assert led.meta_get(RETENTION_META_KEY)["revision"] == 1


@pytest.mark.parametrize(
    "fail_on",
    ["DELETE FROM wf_sale_observations", "DELETE FROM wf_orders_seen"],
)
def test_wf_delete_failure_rolls_back_ledger_wf_epoch_and_meta(
    db, tmp_path, monkeypatch, fail_on
):
    led = _led(db)
    _wf_schema(db)
    _event(db, CUTOFF - 10)
    _event(db, CUTOFF - 5, resolved=0)
    _plat(db, CUTOFF - 10)
    _balance(db, CUTOFF - 10, 1)
    _balance(db, CUTOFF - 5, 2)
    _wf_obs(db, "applied", order_id="a-old", confirmed_at=CUTOFF - 100)
    _wf_seen(db, order_id="s-old")
    db.execute(
        "INSERT INTO wf_sale_applied (sale_key, account, order_id, qty, applied_at) "
        "VALUES ('k', 'acc', 'a-old', 1, ?)",
        (CUTOFF - 100,),
    )
    led._bump_revision()  # starting epoch = 1
    led.meta_set("marker", {"keep": True})
    before = {
        "events": _rows(db, "ledger_events"),
        "plat": _rows(db, "ledger_plat"),
        "balance": _rows(db, "ledger_balance"),
        "obs": _rows(db, "wf_sale_observations"),
        "seen": _rows(db, "wf_orders_seen"),
        "applied": _rows(db, "wf_sale_applied"),
        "meta": led._meta(),
        "revision": led._revision(),
    }
    dest = tmp_path / "backups" / "wf-rollback.sqlite"
    original = ledger_module._LedgerConnection.execute

    def broken(self, sql, params=()):
        if fail_on in sql:
            raise sqlite3.OperationalError("simulated wf delete failure")
        return original(self, sql, params)

    monkeypatch.setattr(ledger_module._LedgerConnection, "execute", broken)
    with pytest.raises(sqlite3.OperationalError, match="simulated wf delete failure"):
        led.prune_history(CUTOFF, backup=dest)
    # backup stays on disk (written before the failed TX) and holds the old rows
    assert dest.is_file()
    con = sqlite3.connect(str(dest))
    try:
        assert con.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == 2
        assert con.execute("SELECT COUNT(*) FROM wf_sale_observations").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM wf_orders_seen").fetchone()[0] == 1
    finally:
        con.close()
    # ledger deletes, wf deletes, epoch bump and meta record all rolled back together
    assert {
        "events": _rows(db, "ledger_events"),
        "plat": _rows(db, "ledger_plat"),
        "balance": _rows(db, "ledger_balance"),
        "obs": _rows(db, "wf_sale_observations"),
        "seen": _rows(db, "wf_orders_seen"),
        "applied": _rows(db, "wf_sale_applied"),
        "meta": led._meta(),
        "revision": led._revision(),
    } == before
    assert led._revision() == 1
    assert RETENTION_META_KEY not in led._meta()


def test_wf_only_prune_in_memory_fallback_uses_the_same_policy(catalog_path):
    database = Database(":memory:", catalog_path=catalog_path, auto_ensure=False)
    try:
        led = InventoryLedger(database, clock=lambda: NOW)
        _wf_schema(database)
        _wf_obs(database, "applied", order_id="a-old", confirmed_at=CUTOFF - 100)
        _wf_obs(database, "pending", order_id="p-old", last_checked=CUTOFF - 100)
        _wf_seen(database, order_id="s-old")
        db_stats = led.history_retention_stats(CUTOFF)
        assert db_stats["changed"] is True
        assert db_stats["wf_observations_deleted"] == 1
        assert db_stats["wf_orders_seen_deleted"] == 1
        assert db_stats["wf_observations_kept_pending"] == 1
        result = led.prune_history(CUTOFF)
        assert result["changed"] is True and result["revision"] == 1
        assert result["wf_observations_deleted"] == 1
        assert result["wf_orders_seen_deleted"] == 1
        assert database.query_one("SELECT COUNT(*) AS n FROM wf_sale_observations")["n"] == 1
        assert database.query_one("SELECT COUNT(*) AS n FROM wf_orders_seen")["n"] == 0
        assert led._revision() == 1
        assert database.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 0
    finally:
        database.close()


def test_wf_store_sale_flow_and_retention_keep_journal_and_idempotency(db):
    store = _wf_schema(db)
    led = _led(db)
    acct = "acc"
    t0 = CUTOFF - 3000

    # ---- seed three orders
    assert store.reconcile(acct, [_wf_order("o-confirm", 3), _wf_order("o-reject", 2),
                                  _wf_order("o-obsolete", 2)], now=t0)["seeded"] is True
    # ---- partial reduction -> pending; confirm PART, leave a pending remainder
    store.reconcile(acct, [_wf_order("o-confirm", 1), _wf_order("o-obsolete", 1)], now=t0 + 10)
    pend = store.get_pending_for_order(acct, "o-confirm")
    assert pend is not None and pend["delta_qty"] == 2
    obs = dict(pend)
    key = f"wf-sale:{acct}:o-confirm:{obs['id']}"
    assert store.claim_pending(obs["id"], acct, 1, key, t0 + 20) is True
    assert store.claim_pending(obs["id"], acct, 1, key, t0 + 20) is False  # dup claim
    store.record_applied(key, acct, "o-confirm", obs["id"], 1, 7, 7, t0 + 20)
    store.reduce_baseline(obs, 1, t0 + 20)
    rem_id = store.insert_remainder(obs, 1, 1, t0 + 21)
    assert rem_id and rem_id != obs["id"]
    rem = store.get_pending(rem_id, acct)
    assert rem is not None and rem["delta_qty"] == 1
    assert store.get_pending_for_order(acct, "o-confirm")["id"] == rem_id
    # ---- reject the disappeared order o-reject (baseline := observed 0, gone)
    rej_obs_id = store.get_pending_for_order(acct, "o-reject")["id"]
    assert store.reject(rej_obs_id, acct, t0 + 30) is True
    assert store.reject(rej_obs_id, acct, t0 + 30) is False
    rej_seen = db.query_one(
        "SELECT * FROM wf_orders_seen WHERE account=? AND order_id=?", (acct, "o-reject")
    )
    assert rej_seen["state"] == "gone" and rej_seen["baseline_qty"] == 0
    assert rej_seen["source"] == "rejected"
    # ---- o-obsolete: the order returns to its old quantity -> pending obsolete
    store.reconcile(acct, [_wf_order("o-confirm", 1), _wf_order("o-obsolete", 2)], now=t0 + 40)
    assert store.get_pending_for_order(acct, "o-obsolete") is None
    obs_state = db.query_one("SELECT state FROM wf_sale_observations WHERE order_id='o-obsolete'")
    assert obs_state["state"] == "obsolete"
    # prune the gone row for o-confirm? it is active with a positive baseline: protected
    assert db.query_one(
        "SELECT baseline_qty, state FROM wf_orders_seen WHERE account=? AND order_id=?",
        (acct, "o-confirm"),
    )["baseline_qty"] == 2

    before = led.history_retention_stats(CUTOFF)
    assert before["wf_observations_deleted"] == 3  # applied + rejected + obsolete
    assert before["wf_observations_deleted_applied"] == 1
    assert before["wf_observations_deleted_rejected"] == 1
    assert before["wf_observations_deleted_obsolete"] == 1
    assert before["wf_observations_kept_pending"] == 1  # remainder only
    assert before["wf_orders_seen_deleted"] == 1  # the empty rejected gone row
    assert before["wf_orders_seen_kept_protected"] == 2  # active positive baselines
    assert before["wf_sale_applied_kept"] == 1
    assert before["wf_order_accounts_kept"] == 1
    assert before["changed"] is True and before["events_deleted"] == 0
    result = led.prune_history(CUTOFF)
    for key_name, value in before.items():
        if key_name in ("dry_run", "revision"):
            continue
        assert result[key_name] == value, key_name
    assert result["changed"] is True and result["revision"] == 1
    assert result["events_deleted"] == 0
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_sale_observations")["n"] == 1
    assert db.query("SELECT id FROM wf_sale_observations")[0]["id"] == rem_id
    seen_ids = {r["order_id"] for r in db.query("SELECT order_id FROM wf_orders_seen")}
    assert seen_ids == {"o-confirm", "o-obsolete"}
    assert store.has_applied(key) is True
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_sale_applied")["n"] == 1
    assert [r["account"] for r in db.query("SELECT account FROM wf_order_accounts")] == [acct]
    # the applied observation is gone, but the sale journal is the idempotency source
    assert db.query_one("SELECT id FROM wf_sale_observations WHERE id=?", (obs["id"],)) is None
    assert store.reject(obs["id"], acct, t0 + 50) is False
    assert store.claim_pending(obs["id"], acct, 1, key, t0 + 50) is False

    # ---- the surviving remainder can still be confirmed after retention
    key2 = f"wf-sale:{acct}:o-confirm:{rem_id}"
    assert store.claim_pending(rem_id, acct, 1, key2, NOW - 10) is True
    assert store.claim_pending(rem_id, acct, 1, key2, NOW - 10) is False  # dup claim
    store.record_applied(key2, acct, "o-confirm", rem_id, 1, 7, 7, NOW - 10)
    store.reduce_baseline(rem, 1, NOW - 10)
    assert store.has_applied(key2) is True
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_sale_applied")["n"] == 2
    assert store.pending_count(acct) == 0
    seen = db.query_one(
        "SELECT * FROM wf_orders_seen WHERE account=? AND order_id=?", (acct, "o-confirm")
    )
    assert seen["baseline_qty"] == 1 and seen["state"] == "active"

    # ---- pending detection still works after retention: confirm the last unit
    store.reconcile(acct, [_wf_order("o-confirm", 1), _wf_order("o-obsolete", 2)], now=NOW)
    assert store.pending_count(acct) == 0
    store.reconcile(acct, [], now=NOW + 1)  # both disappeared
    pend3 = store.get_pending_for_order(acct, "o-confirm")
    assert pend3 is not None and pend3["delta_qty"] == 1
    key3 = f"wf-sale:{acct}:o-confirm:{pend3['id']}"
    assert store.claim_pending(pend3["id"], acct, 1, key3, NOW + 2) is True
    store.record_applied(key3, acct, "o-confirm", pend3["id"], 1, 7, 7, NOW + 2)
    store.reduce_baseline(dict(pend3), 1, NOW + 2)
    final_seen = db.query_one(
        "SELECT * FROM wf_orders_seen WHERE account=? AND order_id=?", (acct, "o-confirm")
    )
    assert final_seen["baseline_qty"] == 0 and final_seen["state"] == "gone"
    assert final_seen["source"] == "confirmed_sale"  # tombstone: never resurrected
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_sale_applied")["n"] == 3
    # obsolete obs of o-obsolete for the new disappearance is pending now
    assert store.get_pending_for_order(acct, "o-obsolete") is not None

    # ---- a tombstone is protected even when old and empty; the retired entries stay
    db.execute(
        "UPDATE wf_orders_seen SET last_seen=? WHERE account=? AND state='gone'",
        (CUTOFF - 100, acct),
    )
    db.execute(
        "UPDATE wf_sale_observations SET confirmed_at=?, last_checked=? WHERE state='applied'",
        (CUTOFF - 100, CUTOFF - 100),
    )
    db.execute(
        "UPDATE wf_sale_observations SET last_checked=?, first_detected=? WHERE state='pending'",
        (CUTOFF - 100, CUTOFF - 100),
    )
    tail = led.history_retention_stats(CUTOFF)
    assert tail["wf_observations_deleted"] == 2  # two applied obs of o-confirm
    assert tail["wf_observations_kept_pending"] == 1  # o-obsolete pending of any age
    assert tail["wf_orders_seen_deleted"] == 0
    assert tail["wf_orders_seen_kept_protected"] == 2  # tombstone + positive active
    assert tail["wf_sale_applied_kept"] == 3
    assert tail["wf_order_accounts_kept"] == 1
    led.prune_history(CUTOFF)
    assert store.has_applied(key) is True and store.has_applied(key2) is True
    assert store.has_applied(key3) is True
    assert db.query_one("SELECT COUNT(*) AS n FROM wf_sale_applied")["n"] == 3
    assert store.get_pending_for_order(acct, "o-obsolete") is not None
    assert db.query_one(
        "SELECT state FROM wf_orders_seen WHERE account=? AND order_id=?",
        (acct, "o-confirm"),
    )["state"] == "gone"
