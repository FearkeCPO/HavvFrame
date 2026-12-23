"""LedgerX integrity regressions: atomic mutations, serialized events, guarded snapshots.

Covers the confirmed audit findings: a snapshot/add_event/other mutator must either
apply completely (state + journal + platinum together) or leave the book untouched;
a duplicate dedupe key or a clamped delta must never produce a false event; a stale or
partial snapshot must not roll the book back; a broken journal/migration must raise
instead of looking like success.
"""
from __future__ import annotations

import sqlite3
import threading

import pytest

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import (
    IncompleteSnapshotError,
    InventoryLedger,
    LedgerError,
    StaleSnapshotError,
)
from havvframe.inventory.normalizer import normalize_payload

KUVA = "/Lotus/Types/Items/MiscItems/Kuva"
RELIC = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"


def _make_db(tmp_path, catalog_path):
    return Database(tmp_path / "ledger-integrity.sqlite", catalog_path=catalog_path)


def _snap(kuva=5, relic=3, platinum=25):
    s = InventorySnapshot()
    s.stacks = {KUVA: kuva, RELIC: relic}
    s.platinum = platinum
    return s


def _fail_execute(db, monkeypatch, prefix):
    real = db.execute

    def broken(sql, params=()):
        if sql.lstrip().startswith(prefix):
            raise sqlite3.OperationalError("simulated I/O error")
        return real(sql, params)

    monkeypatch.setattr(db, "execute", broken)


def _fail_executemany(db, monkeypatch, prefix):
    real = db.executemany

    def broken(sql, rows):
        if sql.lstrip().startswith(prefix):
            raise sqlite3.OperationalError("simulated I/O error")
        return real(sql, rows)

    monkeypatch.setattr(db, "executemany", broken)


def _fail_query_one(db, monkeypatch, needle):
    real = db.query_one

    def broken(sql, params=()):
        if needle in sql:
            raise sqlite3.OperationalError("simulated I/O error")
        return real(sql, params)

    monkeypatch.setattr(db, "query_one", broken)


def _fail_query(db, monkeypatch, needle):
    real = db.query

    def broken(sql, params=()):
        if needle in sql:
            raise sqlite3.OperationalError("simulated I/O error")
        return real(sql, params)

    monkeypatch.setattr(db, "query", broken)


def _run_threads(count, target):
    threads = [threading.Thread(target=target, daemon=True) for _ in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
        assert not t.is_alive(), "worker thread did not finish"


def _deltas(led: InventoryLedger) -> list[int]:
    return [int(e["delta"]) for e in led.events(limit=100)]


# --------------------------------------------------------------------------- apply_snapshot atomicity
def test_apply_snapshot_state_delete_failure_rolls_back_events_and_retry_is_clean(
    tmp_path, catalog_path, monkeypatch
):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1
        with monkeypatch.context() as m:
            _fail_execute(db, m, "DELETE FROM ledger_state")
            with pytest.raises(sqlite3.OperationalError):
                led.apply_snapshot(_snap(kuva=2), "alecaframe", ts=200.0)
        # the whole write is gone: state, meta, balance and the −3 event
        assert led.state()["stack"] == {KUVA: 5, RELIC: 3}
        assert led.stats()["last_snapshot_ts"] == 100.0
        assert led.stats()["events"] == 0
        assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1
        # retry: no orphan/duplicate event, state/meta/balance move together once
        r = led.apply_snapshot(_snap(kuva=2), "alecaframe", ts=200.0)
        assert r["changed"] == 1 and r["removed"] == 3
        assert led.state()["stack"] == {KUVA: 2, RELIC: 3}
        ev = led.events(limit=100)
        assert len(ev) == 1 and ev[0]["delta"] == -3 and ev[0]["ref"] == KUVA
        assert led.stats()["last_snapshot_ts"] == 200.0
        assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 2
    finally:
        db.close()


def test_apply_snapshot_event_insert_failure_rolls_back_everything(
    tmp_path, catalog_path, monkeypatch
):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        with monkeypatch.context() as m:
            _fail_execute(db, m, "INSERT INTO ledger_events")
            with pytest.raises(sqlite3.OperationalError):
                led.apply_snapshot(_snap(kuva=2), "alecaframe", ts=200.0)
        assert led.state()["stack"] == {KUVA: 5, RELIC: 3}
        assert led.stats()["last_snapshot_ts"] == 100.0
        assert led.stats()["events"] == 0
        assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1
        r = led.apply_snapshot(_snap(kuva=2), "alecaframe", ts=200.0)
        assert r["changed"] == 1
        assert [e["delta"] for e in led.events(limit=100)] == [-3]
        assert led.state()["stack"][KUVA] == 2
    finally:
        db.close()


def test_apply_snapshot_state_insert_failure_rolls_back_events_and_balance(
    tmp_path, catalog_path, monkeypatch
):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        with monkeypatch.context() as m:
            _fail_executemany(db, m, "INSERT OR REPLACE INTO ledger_state")
            with pytest.raises(sqlite3.OperationalError):
                led.apply_snapshot(_snap(kuva=2, platinum=30), "alecaframe", ts=200.0)
        assert led.state()["stack"] == {KUVA: 5, RELIC: 3}
        assert led.stats()["last_snapshot_ts"] == 100.0
        assert led.stats()["events"] == 0
        assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1
        # a failed write can be retried once without duplicating a journal row
        led.apply_snapshot(_snap(kuva=2, platinum=30), "alecaframe", ts=200.0)
        assert [e["delta"] for e in led.events(limit=100)] == [-3]
        assert db.query_one("SELECT balance FROM ledger_balance ORDER BY id DESC LIMIT 1")["balance"] == 30
    finally:
        db.close()


# --------------------------------------------------------------------------- add_event dedupe / clamp / errors
def test_add_event_same_dedupe_from_two_threads_applies_once(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        barrier = threading.Barrier(2)
        results: list[bool] = []
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                barrier.wait(5)
                results.append(led.add_event("stack", KUVA, 1, "reward", dedupe="same-dedupe"))
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        _run_threads(2, worker)
        assert not errors
        assert sorted(results) == [False, True]
        assert led.state()["stack"][KUVA] == 6
        assert led.stats()["events"] == 1
        assert [e["delta"] for e in led.events(limit=10)] == [1]
    finally:
        db.close()


def test_add_event_different_dedupes_from_two_threads_both_apply(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        barrier = threading.Barrier(2)
        results: list[bool] = []
        errors: list[BaseException] = []

        def worker(index: int) -> None:
            try:
                barrier.wait(5)
                results.append(
                    led.add_event("stack", KUVA, 1, "reward", dedupe=f"different-{index}")
                )
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
            assert not t.is_alive()
        assert not errors
        assert results == [True, True]
        assert led.state()["stack"][KUVA] == 7
        assert led.stats()["events"] == 2
        assert sum(e["delta"] for e in led.events(limit=10)) == 2
    finally:
        db.close()


def test_add_event_serializes_many_concurrent_increments(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        errors: list[BaseException] = []

        def worker(index: int) -> None:
            try:
                for n in range(10):
                    assert led.add_event(
                        "stack", KUVA, 1, "reward", dedupe=f"t{index}-{n}"
                    ) is True
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
            assert not t.is_alive()
        assert not errors
        assert led.state()["stack"][KUVA] == 45
        events = led.events(limit=200)
        assert len(events) == 40 and sum(e["delta"] for e in events) == 40
        assert led.stats()["events"] == 40
    finally:
        db.close()


def test_add_event_clamp_records_actual_delta_and_skips_false_events(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(kuva=5, relic=3), "alecaframe", ts=100.0)
        # qty 5 − 100 → state 0, so the journal delta is the real change −5.
        assert led.add_event("stack", KUVA, -100, "manual", detail="ручная правка") is True
        assert KUVA not in led.state()["stack"]
        ev = led.events(limit=10)[0]
        assert ev["delta"] == -5
        assert "запрошено: -100" in ev["detail"] and "ручная правка" in ev["detail"]
        # nothing left to remove: not applied, no zero/false journal row
        assert led.add_event("stack", KUVA, -1, "manual") is False
        assert led.add_event("stack", KUVA, 0, "reward") is False
        assert led.stats()["events"] == 1
        # a positive event on an absent ref still applies normally
        assert led.add_event("stack", KUVA, 3, "reward") is True
        assert led.state()["stack"][KUVA] == 3
        assert led.events(limit=10)[0]["delta"] == 3
    finally:
        db.close()


def test_add_event_real_db_errors_propagate_and_roll_back(tmp_path, catalog_path, monkeypatch):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)

        with monkeypatch.context() as m:
            _fail_execute(db, m, "INSERT INTO ledger_events")
            with pytest.raises(sqlite3.OperationalError):
                led.add_event("stack", KUVA, 1, "reward", dedupe="db-error")
        assert led.state()["stack"][KUVA] == 5
        assert led.stats()["events"] == 0

        with monkeypatch.context() as m:
            _fail_query_one(db, m, "SELECT qty FROM ledger_state")
            with pytest.raises(sqlite3.OperationalError):
                led.add_event("stack", KUVA, 1, "reward", dedupe="read-error")
        assert led.state()["stack"][KUVA] == 5
        assert led.stats()["events"] == 0

        # after the faults the same (not yet stored) dedupe key applies exactly once
        assert led.add_event("stack", KUVA, 1, "reward", dedupe="db-error") is True
        assert led.add_event("stack", KUVA, 1, "reward", dedupe="db-error") is False
        assert led.state()["stack"][KUVA] == 6
        assert [e["delta"] for e in led.events(limit=10)] == [1]
    finally:
        db.close()


def test_emit_distinguishes_dedupe_duplicate_from_real_integrity_error(
    tmp_path, catalog_path, monkeypatch
):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        assert led._emit(1.0, "stack", KUVA, 1, "reward", "ee_log", dedupe="dup") is True
        assert led._emit(1.0, "stack", KUVA, 1, "reward", "ee_log", dedupe="dup") is False

        def broken(sql, params=()):
            if sql.lstrip().startswith("INSERT INTO ledger_events"):
                raise sqlite3.IntegrityError("CHECK constraint failed: ledger_events")
            return real(sql, params)

        real = db.execute
        with monkeypatch.context() as m:
            m.setattr(db, "execute", broken)
            with pytest.raises(sqlite3.IntegrityError):
                led._emit(1.0, "stack", KUVA, 1, "reward", "ee_log", dedupe="fresh")
        assert led.stats()["events"] == 1
    finally:
        db.close()


# --------------------------------------------------------------------------- unresolved / migration
def test_unresolved_count_and_stats_do_not_hide_journal_errors(
    tmp_path, catalog_path, monkeypatch
):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        assert led.add_event("stack", KUVA, -1, "snapshot", "alecaframe", resolved=0) is True
        assert led.unresolved_count() == 1
        with monkeypatch.context() as m:
            _fail_query_one(db, m, "resolved = 0")
            with pytest.raises(sqlite3.OperationalError):
                led.unresolved_count()
            with pytest.raises(sqlite3.OperationalError):
                led.stats()
    finally:
        db.close()


def _create_legacy_events_table(db):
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


def test_old_events_table_without_resolved_is_migrated_idempotently(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        _create_legacy_events_table(db)
        assert "resolved" not in [r["name"] for r in db.query("PRAGMA table_info(ledger_events)")]
        led = InventoryLedger(db)
        cols = [r["name"] for r in db.query("PRAGMA table_info(ledger_events)")]
        assert cols.count("resolved") == 1
        assert led.unresolved_count() == 1
        assert len(led.unresolved()) == 1
        # second construction is a no-op (no duplicate column, no data loss)
        again = InventoryLedger(db)
        assert [r["name"] for r in db.query("PRAGMA table_info(ledger_events)")].count("resolved") == 1
        assert again.unresolved_count() == 1
        assert len(again.events(limit=10)) == 1
    finally:
        db.close()


def test_migration_error_is_not_swallowed(tmp_path, catalog_path, monkeypatch):
    db = _make_db(tmp_path, catalog_path)
    try:
        _create_legacy_events_table(db)
        real = db.execute

        def broken(sql, params=()):
            if sql.lstrip().upper().startswith("ALTER TABLE LEDGER_EVENTS"):
                raise sqlite3.OperationalError("simulated migration failure")
            return real(sql, params)

        with monkeypatch.context() as m:
            m.setattr(db, "execute", broken)
            with pytest.raises(sqlite3.OperationalError):
                InventoryLedger(db)
        # the failed migration is retried on the next construction and then succeeds
        led = InventoryLedger(db)
        assert led.unresolved_count() == 1
        assert "resolved" in [r["name"] for r in db.query("PRAGMA table_info(ledger_events)")]
    finally:
        db.close()


def test_fresh_schema_does_not_run_alter(tmp_path, catalog_path, monkeypatch):
    db = _make_db(tmp_path, catalog_path)
    try:
        seen: list[str] = []
        real = db.execute

        def record(sql, params=()):
            seen.append(sql)
            return real(sql, params)

        monkeypatch.setattr(db, "execute", record)
        InventoryLedger(db)
        assert not any(s.lstrip().upper().startswith("ALTER") for s in seen)
    finally:
        db.close()


# --------------------------------------------------------------------------- stale / incomplete snapshots
def test_stale_snapshot_is_rejected_without_rollback_or_false_events(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=200.0)
        with pytest.raises(StaleSnapshotError):
            led.apply_snapshot(_snap(kuva=2), "alecaframe", ts=150.0)
        assert led.state()["stack"] == {KUVA: 5, RELIC: 3}
        assert led.stats()["last_snapshot_ts"] == 200.0
        assert led.stats()["events"] == 0
        # the same timestamp (same clock tick / repeated delivery) still applies ...
        r = led.apply_snapshot(_snap(kuva=4), "alecaframe", ts=200.0)
        assert r["changed"] == 1 and led.state()["stack"][KUVA] == 4
        # ... and so does a newer snapshot
        r2 = led.apply_snapshot(_snap(kuva=6), "alecaframe", ts=300.0)
        assert r2["changed"] == 1 and r2["added"] == 2
        assert led.state()["stack"][KUVA] == 6
        assert _deltas(led) == [2, -1]
    finally:
        db.close()


def test_older_fetched_at_is_stale_even_with_a_newer_clock_ts(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        s1 = _snap()
        s1.fetched_at = 2000
        led.apply_snapshot(s1, "alecaframe", ts=100.0)
        s2 = _snap(kuva=2)
        s2.fetched_at = 1000
        with pytest.raises(StaleSnapshotError):
            led.apply_snapshot(s2, "acquisition", ts=200.0)
        assert led.state()["stack"] == {KUVA: 5, RELIC: 3}
        assert led.stats()["last_snapshot_ts"] == 100.0
        assert led.stats()["events"] == 0
        s3 = _snap(kuva=2)
        s3.fetched_at = 3000
        led.apply_snapshot(s3, "alecaframe", ts=200.0)
        assert led.state()["stack"][KUVA] == 2
    finally:
        db.close()


def test_snapshot_without_fetched_at_does_not_erase_the_watermark(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        first = _snap()
        first.fetched_at = 2000
        led.apply_snapshot(first, "alecaframe", ts=100.0)

        # a later snapshot without fetched_at applies, but keeps the known watermark
        second = _snap(kuva=4)
        second.fetched_at = None
        led.apply_snapshot(second, "alecaframe", ts=200.0)
        assert led.state()["stack"][KUVA] == 4
        assert led.meta_get("fetched_at") == 2000

        # so a snapshot fetched before 2000 is still stale despite its newer ts
        stale = _snap(kuva=2)
        stale.fetched_at = 1000
        with pytest.raises(StaleSnapshotError):
            led.apply_snapshot(stale, "alecaframe", ts=300.0)
        assert led.state()["stack"][KUVA] == 4
        assert led.stats()["last_snapshot_ts"] == 200.0
        assert led.stats()["events"] == 1

        # equal and newer fetched_at watermarks still apply and move forward
        equal = _snap(kuva=3)
        equal.fetched_at = 2000
        led.apply_snapshot(equal, "alecaframe", ts=300.0)
        assert led.state()["stack"][KUVA] == 3
        assert led.meta_get("fetched_at") == 2000
        newer = _snap(kuva=2)
        newer.fetched_at = 2500
        led.apply_snapshot(newer, "alecaframe", ts=400.0)
        assert led.state()["stack"][KUVA] == 2
        assert led.meta_get("fetched_at") == 2500
    finally:
        db.close()


def test_concurrent_snapshots_with_same_ts_serialize_without_lost_events(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(kuva=5, relic=3), "alecaframe", ts=100.0)
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def worker(kuva: int) -> None:
            try:
                barrier.wait(5)
                led.apply_snapshot(_snap(kuva=kuva, relic=3), "alecaframe", ts=200.0)
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(k,), daemon=True) for k in (6, 7)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
            assert not t.is_alive()
        assert not errors
        final = led.state()["stack"][KUVA]
        assert final in (6, 7)
        # whichever order the two writers ran in, every applied diff is journaled:
        # Σ(deltas) == final − 5 (no lost update, no phantom diff).
        assert len(led.events(limit=100)) == 2
        assert sum(_deltas(led)) == final - 5
    finally:
        db.close()


def test_concurrent_snapshots_with_different_ts_never_end_on_the_older_one(
    tmp_path, catalog_path
):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(kuva=5, relic=3), "alecaframe", ts=100.0)
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def worker(kuva: int, ts: float) -> None:
            try:
                barrier.wait(5)
                led.apply_snapshot(_snap(kuva=kuva, relic=3), "alecaframe", ts=ts)
            except StaleSnapshotError:
                pass  # the older writer may legitimately arrive too late
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(6, 200.0), daemon=True),
            threading.Thread(target=worker, args=(7, 300.0), daemon=True),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
            assert not t.is_alive()
        assert not errors
        assert led.state()["stack"][KUVA] == 7
        assert led.stats()["last_snapshot_ts"] == 300.0
        assert sum(_deltas(led)) == 2
    finally:
        db.close()


def test_partial_snapshot_cannot_replace_non_empty_ledger(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        partial = InventorySnapshot(stacks={KUVA: 2})
        partial.complete = False
        with pytest.raises(IncompleteSnapshotError):
            led.apply_snapshot(partial, "import", ts=200.0)
        assert led.state()["stack"] == {KUVA: 5, RELIC: 3}
        assert led.stats()["last_snapshot_ts"] == 100.0
        assert led.stats()["events"] == 0
        # a normalized partial payload is flagged automatically (not only hand-made flags)
        snap, _raw = normalize_payload(
            {"MiscItems": [{"ItemType": KUVA, "ItemCount": 1}]}, "import"
        )
        assert snap.complete is False
        with pytest.raises(IncompleteSnapshotError):
            led.apply_snapshot(snap, "import", ts=300.0)
        assert led.state()["stack"] == {KUVA: 5, RELIC: 3}
    finally:
        db.close()


def test_partial_snapshot_is_rejected_even_on_an_empty_ledger(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        partial = InventorySnapshot(stacks={KUVA: 2})
        partial.complete = False
        with pytest.raises(IncompleteSnapshotError):
            led.apply_snapshot(partial, "import", ts=100.0)
        assert led.state()["stack"] == {}
        assert led.stats()["events"] == 0
        assert led.stats()["has_state"] is False
    finally:
        db.close()


def test_complete_empty_snapshot_is_still_a_full_replace(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        r = led.apply_snapshot(InventorySnapshot(), "import", ts=200.0)
        assert r["changed"] == 2 and r["removed"] == 8
        assert led.state()["stack"] == {}
        assert led.stats()["has_state"] is False
        assert len(led.events(limit=100)) == 2
    finally:
        db.close()


def test_real_snapshot_pipeline_partial_payload_is_rejected_by_ledger(
    tmp_path, catalog_path, real_payload
):
    from havvframe.core.catalog import Catalog

    db = _make_db(tmp_path, catalog_path)
    try:
        cat = Catalog(db)
        led = InventoryLedger(db, clock=lambda: 100.0)
        full, _raw = normalize_payload(real_payload, "alecaframe", catalog=cat, now=100)
        assert full.complete is True
        led.apply_snapshot(full, "alecaframe", ts=100.0)
        before = led.state()
        partial, _raw = normalize_payload(
            {"MiscItems": [{"ItemType": KUVA, "ItemCount": 1}]}, "import", catalog=cat, now=200
        )
        assert partial.complete is False
        with pytest.raises(IncompleteSnapshotError):
            led.apply_snapshot(partial, "import", ts=200.0)
        assert led.state() == before
        assert led.stats()["events"] == 0
    finally:
        db.close()


# --------------------------------------------------------------------------- other public mutators
def test_clear_is_a_single_transaction(tmp_path, catalog_path, monkeypatch):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        assert led.add_event("stack", KUVA, 1, "reward") is True
        with monkeypatch.context() as m:
            _fail_execute(db, m, "DELETE FROM ledger_events")
            with pytest.raises(sqlite3.OperationalError):
                led.clear()
        # the earlier DELETE FROM ledger_state was rolled back too
        assert led.state()["stack"][KUVA] == 6
        assert led.stats()["events"] == 1
        assert led.meta_get("ts") == 100.0
        led.clear()
        assert led.state()["stack"] == {}
        assert led.events(limit=10) == []
        assert led.meta_get("ts") is None
    finally:
        db.close()


def test_add_plat_returns_own_row_id_atomically_and_errors_propagate(
    tmp_path, catalog_path, monkeypatch
):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        assert led.add_plat(10, ts=100.0) == 1
        assert led.add_plat(20, ts=101.0) == 2
        with monkeypatch.context() as m:
            _fail_query_one(db, m, "last_insert_rowid")
            with pytest.raises(sqlite3.OperationalError):
                led.add_plat(30, ts=102.0)
        # the id lookup failed inside the transaction → the INSERT is rolled back too
        assert [r["delta"] for r in led.plat_tx()] == [20, 10]
        with monkeypatch.context() as m:
            _fail_query(db, m, "FROM ledger_plat")
            with pytest.raises(sqlite3.OperationalError):
                led.plat_tx()
        assert len(led.plat_tx()) == 2
    finally:
        db.close()


def test_resolve_event_and_positive_backlog_propagate_and_roll_back(
    tmp_path, catalog_path, monkeypatch
):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        assert led.add_event("stack", KUVA, 1, "snapshot", "alecaframe", resolved=0) is True
        event_id = led.unresolved()[0]["id"]
        with monkeypatch.context() as m:
            _fail_execute(db, m, "UPDATE ledger_events")
            with pytest.raises(sqlite3.OperationalError):
                led.resolve_event(event_id, "craft")
        assert led.unresolved_count() == 1
        row = led.unresolved()[0]
        assert row["id"] == event_id and row["reason"] == "snapshot"
        with monkeypatch.context() as m:
            _fail_execute(db, m, "UPDATE ledger_events")
            with pytest.raises(sqlite3.OperationalError):
                led.resolve_positive_backlog()
        assert led.unresolved_count() == 1
        assert led.resolve_positive_backlog() == 1
        assert led.unresolved_count() == 0
        assert {e["id"]: e["reason"] for e in led.events(limit=10)}[event_id] == "drop"
        assert led.resolve_event(999999, "x") is False
    finally:
        db.close()


def test_consume_deficits_is_one_transaction_and_errors_propagate(
    tmp_path, catalog_path, monkeypatch
):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(kuva=5, relic=3), "alecaframe", ts=100.0)
        assert led.add_event("stack", KUVA, -4, "snapshot", "alecaframe", resolved=0) is True
        assert led.add_event("stack", KUVA, -1, "snapshot", "alecaframe", resolved=0) is True
        assert KUVA not in led.state()["stack"]
        assert sorted(e["delta"] for e in led.unresolved()) == [-4, -1]

        with monkeypatch.context() as m:
            _fail_execute(db, m, "INSERT INTO ledger_events")
            with pytest.raises(sqlite3.OperationalError):
                led.consume_deficits(KUVA, 3)
        # neither the partially explained deficit nor any earlier one changed
        assert sorted(e["delta"] for e in led.unresolved()) == [-4, -1]
        assert led.unresolved_count() == 2
        assert led.stats()["events"] == 2

        assert led.consume_deficits(KUVA, 3) == 3
        assert sorted(e["delta"] for e in led.unresolved()) == [-1, -1]
        assert led.unresolved_count() == 2
        assert len(led.events(limit=10)) == 3
        assert led.consume_deficits(KUVA, 5) == 2
        assert led.unresolved_count() == 0
        assert len(led.events(limit=10)) == 3

        with monkeypatch.context() as m:
            _fail_query(db, m, "FROM ledger_events")
            with pytest.raises(sqlite3.OperationalError):
                led.consume_deficits(KUVA, 1)
    finally:
        db.close()


def test_set_qty_is_atomic_and_propagates_db_errors(tmp_path, catalog_path, monkeypatch):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=100.0)
        with monkeypatch.context() as m:
            _fail_execute(db, m, "INSERT INTO ledger_events")
            with pytest.raises(sqlite3.OperationalError):
                led.set_qty(KUVA, 10)
        assert led.state()["stack"][KUVA] == 5
        assert led.stats()["events"] == 0
        assert led.set_qty(KUVA, 10) is True
        assert led.state()["stack"][KUVA] == 10
        assert [e["delta"] for e in led.events(limit=10)] == [5]
    finally:
        db.close()


def test_seed_balance_from_meta_is_atomic_and_propagates(tmp_path, catalog_path, monkeypatch):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(platinum=25), "alecaframe", ts=100.0)
        db.execute("DELETE FROM ledger_balance")
        with monkeypatch.context() as m:
            _fail_execute(db, m, "INSERT INTO ledger_balance")
            with pytest.raises(sqlite3.OperationalError):
                led.seed_balance_from_meta()
        assert db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 0
        assert led.seed_balance_from_meta() is True
        assert led.seed_balance_from_meta() is False
        assert db.query_one("SELECT ts, balance, source FROM ledger_balance") == {
            "ts": 100.0, "balance": 25, "source": "meta",
        }
    finally:
        db.close()


def test_platinum_report_propagates_database_errors(tmp_path, catalog_path, monkeypatch):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        with monkeypatch.context() as m:
            _fail_query(db, m, "FROM ledger_plat")
            with pytest.raises(sqlite3.OperationalError):
                led.platinum_report()
        with monkeypatch.context() as m:
            _fail_query(db, m, "FROM ledger_balance")
            with pytest.raises(sqlite3.OperationalError):
                led.platinum_report()
    finally:
        db.close()


def test_meta_set_and_get_propagate_database_errors(tmp_path, catalog_path, monkeypatch):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        with monkeypatch.context() as m:
            _fail_execute(db, m, "INSERT OR REPLACE INTO ledger_meta")
            with pytest.raises(sqlite3.OperationalError):
                led.meta_set("k", {"v": 1})
        assert led.meta_get("k") is None
        led.meta_set("k", {"v": 1})
        assert led.meta_get("k") == {"v": 1}
        with monkeypatch.context() as m:
            _fail_query(db, m, "FROM ledger_meta")
            with pytest.raises(sqlite3.OperationalError):
                led.meta_get("k")
    finally:
        db.close()


def test_ledger_error_is_runtime_error_domain_type():
    # Domain exceptions must stay distinguishable from sqlite errors for callers.
    assert issubclass(StaleSnapshotError, LedgerError)
    assert issubclass(IncompleteSnapshotError, LedgerError)
    assert issubclass(LedgerError, RuntimeError)
