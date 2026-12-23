"""Stage 13 app tests: manual LedgerX retention worker, backup-first, guards."""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.db import DatabaseError
from havvframe.core.models import InventorySnapshot
from havvframe.core.paths import app_data_dir
from havvframe.inventory import ledger as ledger_module
from havvframe.inventory.ledger import LedgerRetentionError


def _app():
    return HavvFrameApp(AppConfig(), create_overlay=False)


def _wait_until(qapp, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(predicate())


def _seed_old_history(app):
    """Old resolved event, old unresolved event, old plat and two old balances."""
    now = time.time()
    old = now - 100 * 86400.0
    app.ledger.clear()
    app.db.execute(
        "INSERT INTO ledger_events "
        "(ts, section, ref, delta, reason, source, detail, resolved, rank) "
        "VALUES (?, 'stack', '/r/old', 1, 'reward', 'test', '', 1, NULL)",
        (old,),
    )
    app.db.execute(
        "INSERT INTO ledger_events "
        "(ts, section, ref, delta, reason, source, detail, resolved, rank) "
        "VALUES (?, 'stack', '/r/old', -1, 'snapshot', 'test', '', 0, NULL)",
        (old - 10,),
    )
    app.db.execute(
        "INSERT INTO ledger_plat "
        "(ts, delta, category, item, qty, unit_price, source, note) "
        "VALUES (?, 12, 'trade', 'X', 1, 12, 'test', '')",
        (old,),
    )
    app.db.execute(
        "INSERT INTO ledger_balance (ts, balance, source) VALUES (?, 10, 'seed')",
        (old - 200,),
    )
    app.db.execute(
        "INSERT INTO ledger_balance (ts, balance, source) VALUES (?, 20, 'seed')",
        (old - 100,),
    )
    app.ledger._bump_revision()
    return old


def _rows(app):
    return {
        "events": app.db.query("SELECT * FROM ledger_events ORDER BY id"),
        "plat": app.db.query("SELECT * FROM ledger_plat ORDER BY id"),
        "balance": app.db.query("SELECT * FROM ledger_balance ORDER BY id"),
        "revision": app.ledger._revision(),
        "last": app.ledger.last_retention_status(),
    }


# --------------------------------------------------------------------------- app worker + backup
def test_app_prune_worker_backs_up_before_delete_and_guards_busy(temp_data_dir, qapp):
    app = _app()
    results: list[tuple[bool, dict]] = []
    app.ledger_retention_done.connect(lambda ok, payload: results.append((ok, payload)))
    sessions = (
        "_stack_reconcile_session",
        "_upgrade_reconcile_session",
        "_equip_reconcile_session",
        "_profile_reconcile_session",
        "_foundry_reconcile_session",
    )
    try:
        _seed_old_history(app)
        rev_before = app.ledger._revision()
        for name in sessions:
            setattr(app, name, "old-session")
        assert app.ledger_status()["last_retention"] is None

        assert app.start_ledger_history_prune(30) is True
        # while the worker/busy flag is active a second click/backup/check is refused
        assert app._db_ops_busy is True
        assert app.start_ledger_history_prune(30) is False
        assert app.start_database_backup() is False
        assert app.start_database_check() is False

        assert _wait_until(qapp, lambda: bool(results), timeout=10.0)
        ok, payload = results[0]
        assert ok is True and payload["ok"] is True
        assert payload["days"] == 30
        assert payload["changed"] is True
        assert payload["events_deleted"] == 1
        assert payload["plat_deleted"] == 1
        assert payload["balance_deleted"] == 1
        assert payload["kept_unresolved"] == 1
        backup = Path(payload["backup"])
        assert backup.is_file()
        assert backup.parent == app_data_dir() / "backups"
        assert backup.name.startswith("havvframe-pre-retention-")
        assert backup.suffix == ".sqlite"
        # the backup contains the PRE-prune rows
        con = sqlite3.connect(str(backup))
        try:
            assert con.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == 2
            assert con.execute("SELECT COUNT(*) FROM ledger_plat").fetchone()[0] == 1
            assert con.execute("SELECT COUNT(*) FROM ledger_balance").fetchone()[0] == 2
        finally:
            con.close()
        # the live DB is pruned, unresolved kept, epoch bumped once
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 1
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 0
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1
        assert app.ledger._revision() == rev_before + 1
        assert app._db_ops_busy is False
        assert all(getattr(app, name) is None for name in sessions)
        st = app.ledger_status()
        assert st["last_retention"]["backup"] == str(backup)
        assert st["last_retention"]["events_deleted"] == 1
        assert st["last_retention"]["revision"] == rev_before + 1
        # the app remains usable after the prune
        assert app.status()["inventory"] is not None
        assert app.ledger.unresolved_count() == 1
        # a no-op second run creates no epoch bump but does create its own backup
        assert app.start_ledger_history_prune(30) is True
        assert _wait_until(qapp, lambda: len(results) >= 2, timeout=10.0)
        ok2, payload2 = results[1]
        assert ok2 is True and payload2["changed"] is False
        assert payload2["events_deleted"] == 0 and payload2["plat_deleted"] == 0
        assert payload2["revision"] == rev_before + 1
        assert app.ledger._revision() == rev_before + 1
        assert Path(payload2["backup"]).is_file()
        assert Path(payload2["backup"]) != backup
    finally:
        app.shutdown()


def test_app_invalid_days_are_refused_without_backup_or_worker(temp_data_dir):
    app = _app()
    try:
        _seed_old_history(app)
        backups_dir = app_data_dir() / "backups"
        existed_before = backups_dir.exists()
        before = _rows(app)
        for bad in (0, -1, 1.5, True, "30", 3651, None):
            with pytest.raises(LedgerRetentionError):
                app.start_ledger_history_prune(bad)
            with pytest.raises(LedgerRetentionError):
                app.prune_ledger_history(bad)
            preview = app.ledger_history_retention_preview(bad)
            assert preview["ok"] is False and preview["error"]
        assert app._db_ops_busy is False
        assert backups_dir.exists() == existed_before
        if backups_dir.exists():
            assert list(backups_dir.glob("*")) == []
        assert _rows(app) == before
    finally:
        app.shutdown()


def test_app_backup_failure_blocks_prune_and_reports_error(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    results: list[tuple[bool, dict]] = []
    errors: list[str] = []
    app.ledger_retention_done.connect(lambda ok, payload: results.append((ok, payload)))
    app.error.connect(errors.append)
    try:
        _seed_old_history(app)
        before = _rows(app)

        def boom(dest):
            raise DatabaseError("disk full")

        monkeypatch.setattr(app.db, "backup", boom)
        # synchronous orchestration raises, and nothing was deleted/recorded
        with pytest.raises(DatabaseError, match="disk full"):
            app.prune_ledger_history(30)
        assert _rows(app) == before
        # the worker reports the failure on the main thread; data is untouched
        assert app.start_ledger_history_prune(30) is True
        assert _wait_until(qapp, lambda: bool(results), timeout=10.0)
        ok, payload = results[0]
        assert ok is False and payload["ok"] is False
        assert "disk full" in payload["error"]
        assert any("Не удалось очистить старую историю" in e for e in errors)
        assert app._db_ops_busy is False
        assert _rows(app) == before
        assert app.ledger.last_retention_status() is None
        backups_dir = app_data_dir() / "backups"
        assert not backups_dir.exists() or not list(backups_dir.glob("*.sqlite"))
        # the app can start another maintenance operation afterwards
        monkeypatch.undo()
        assert app.start_database_check() is True
    finally:
        app.shutdown()


def test_retention_worker_does_not_block_ui_reads(temp_data_dir, qapp, monkeypatch):
    app = _app()
    entered = threading.Event()
    gate = threading.Event()
    results: list[tuple[bool, dict]] = []
    app.ledger_retention_done.connect(lambda ok, payload: results.append((ok, payload)))
    try:
        _seed_old_history(app)
        real_backup = app.db.backup

        def slow_backup(dest):
            entered.set()
            assert gate.wait(10.0)
            return real_backup(dest)

        monkeypatch.setattr(app.db, "backup", slow_backup)
        assert app.start_ledger_history_prune(30) is True
        assert entered.wait(5.0)
        started = time.perf_counter()
        st = app.status()
        assert st["inventory"] is not None
        assert app.ledger.wallet_state()["amount"] is None
        assert app.ledger.unresolved_count() == 1
        elapsed = time.perf_counter() - started
        assert elapsed < 1.5, f"UI-style reads were blocked by retention for {elapsed:.2f}s"
        # nothing deleted while the backup is still running
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 2
        gate.set()
        assert _wait_until(qapp, lambda: bool(results), timeout=10.0)
        ok, payload = results[0]
        assert ok is True and payload["events_deleted"] == 1
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 1
    finally:
        gate.set()
        app.shutdown()


# --------------------------------------------------------------------------- stage 15: WFM evidence
def test_retention_prunes_old_wf_evidence_and_keeps_wf_sales_idempotent(temp_data_dir):
    """Real app flow: an old applied WFM observation is pruned, its sale stays idempotent."""
    app = _app()
    try:
        item = app.db.query_one(
            "SELECT id, ru_name, game_ref FROM items "
            "WHERE is_prime = 1 AND game_ref IS NOT NULL AND game_ref != '' "
            "AND category IN ('prime_blueprint', 'prime_part') LIMIT 1"
        )
        assert item is not None
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        snap.platinum = 100
        app.ledger.apply_snapshot(snap, "seed")
        acct = "acct-1"
        app._account_user = {"id": acct, "ingame_name": "Tenno"}
        order = {
            "id": "o1",
            "itemId": item["id"],
            "type": "sell",
            "platinum": 7,
            "quantity": 2,
            "visible": True,
        }
        app._handle_account_result("orders", [order])
        app._handle_account_result("orders", [])
        pend = app.market_pending_sales()
        assert len(pend) == 1 and pend[0]["order_id"] == "o1"
        obs_id = int(pend[0]["id"])
        assert app.market_confirm_wf_sale(obs_id) is True
        assert app.ledger.state()["stack"].get(ref) == 3
        assert app.ledger.platinum_report()["balance_now"] == 114
        key = f"wf-sale:{acct}:o1:{obs_id}"
        journal = app.db.query("SELECT * FROM wf_sale_applied")
        assert len(journal) == 1 and journal[0]["sale_key"] == key
        assert len(app.ledger.plat_tx()) == 1
        assert [e for e in app.ledger.events(limit=50) if e["reason"] == "sale"]
        tomb = app.db.query_one(
            "SELECT * FROM wf_orders_seen WHERE account=? AND order_id=?", (acct, "o1")
        )
        assert tomb["state"] == "gone" and tomb["baseline_qty"] == 0
        assert tomb["source"] == "confirmed_sale"

        # only the terminal observation is old enough to be pruned
        old = time.time() - 100 * 86400.0
        app.db.execute(
            "UPDATE wf_sale_observations SET confirmed_at=?, last_checked=?, first_detected=? "
            "WHERE id=?",
            (old, old, old, obs_id),
        )
        app.db.execute(
            "UPDATE wf_orders_seen SET last_seen=?, first_seen=? WHERE account=? AND order_id=?",
            (old, old, acct, "o1"),
        )
        rev_before = app.ledger._revision()
        preview = app.ledger_history_retention_preview(30)
        assert preview["ok"] is True and preview["changed"] is True
        assert preview["wf_observations_deleted"] == 1
        assert preview["wf_observations_deleted_applied"] == 1
        assert preview["wf_orders_seen_deleted"] == 0  # tombstone stays
        assert preview["wf_sale_applied_kept"] == 1
        assert preview["wf_order_accounts_kept"] == 1
        assert preview["events_deleted"] == 0 and preview["plat_deleted"] == 0
        assert preview["balance_deleted"] == 0

        result = app.prune_ledger_history(30)
        assert result["changed"] is True
        assert result["wf_observations_deleted"] == 1
        assert result["wf_orders_seen_deleted"] == 0
        assert result["wf_sale_applied_kept"] == 1
        assert result["wf_order_accounts_kept"] == 1
        assert result["events_deleted"] == 0
        assert result["plat_deleted"] == 0 and result["balance_deleted"] == 0
        assert Path(result["backup"]).is_file()
        assert app.ledger._revision() == rev_before + 1
        assert app.db.query_one(
            "SELECT id FROM wf_sale_observations WHERE id=?", (obs_id,)
        ) is None
        assert app.db.query_one("SELECT COUNT(*) AS n FROM wf_sale_applied")["n"] == 1
        assert app.db.query_one(
            "SELECT COUNT(*) AS n FROM wf_orders_seen WHERE account=? AND order_id=?",
            (acct, "o1"),
        )["n"] == 1
        meta = app.ledger.last_retention_status()
        assert meta["changed"] is True and meta["wf_observations_deleted"] == 1
        assert meta["revision"] == rev_before + 1 and meta["backup"] == result["backup"]

        # duplicate confirm of the now-deleted observation: no second credit
        assert app.market_confirm_wf_sale(obs_id) is False
        assert app.ledger.state()["stack"].get(ref) == 3
        assert app.ledger.platinum_report()["balance_now"] == 114
        assert len(app.ledger.plat_tx()) == 1
        # the journal still answers "already applied" for the same sale_key
        assert app._wf_store.has_applied(key) is True
        info = app._write_wf_sale(order, 2, rank=None, sale_key=key)
        assert info["duplicate"] is True and info["applied"] is False
        assert info["recorded"] is False
        assert app.ledger.state()["stack"].get(ref) == 3
        assert app.ledger.platinum_report()["balance_now"] == 114
        assert len(app.ledger.plat_tx()) == 1
        # ledger dedupe keys derived from sale_key survive independently
        assert app.ledger.add_plat(
            14, "prime_junk", "X", 2, 7, source="wfmarket", ts=time.time(),
            dedupe=f"{key}:plat",
        ) == 0
        assert len(app.ledger.plat_tx()) == 1
        assert app.ledger.add_event(
            "stack", ref, -2, "sale", "wfmarket", detail="dup",
            dedupe=f"{key}:ev:0:stack:{ref}:-",
        ) is False
        assert app.ledger.state()["stack"].get(ref) == 3

        # new orders are still detected, confirmed, and rejectable after retention
        order2 = dict(order, id="o2")
        app._handle_account_result("orders", [order2])
        app._handle_account_result("orders", [])
        pend2 = app.market_pending_sales()
        assert [p["order_id"] for p in pend2] == ["o2"]
        assert app.market_confirm_wf_sale(pend2[0]["id"]) is True
        assert app.ledger.state()["stack"].get(ref) == 1
        assert app.db.query_one("SELECT COUNT(*) AS n FROM wf_sale_applied")["n"] == 2
        assert app.market_pending_sales() == []
        order3 = dict(order, id="o3")
        app._handle_account_result("orders", [order3])
        app._handle_account_result("orders", [])
        pend3 = app.market_pending_sales()
        assert [p["order_id"] for p in pend3] == ["o3"]
        assert app.market_reject_wf_sale(pend3[0]["id"]) is True
        assert app.market_pending_sales() == []
        rejected = app.db.query_one(
            "SELECT * FROM wf_sale_observations WHERE order_id='o3' ORDER BY id DESC LIMIT 1"
        )
        assert rejected["state"] == "rejected"
    finally:
        app.shutdown()


def test_retention_preview_is_read_only(temp_data_dir):
    app = _app()
    try:
        _seed_old_history(app)
        before = _rows(app)
        preview = app.ledger_history_retention_preview(30)
        assert preview["ok"] is True
        assert preview["days"] == 30
        assert preview["dry_run"] is True
        assert preview["events_deleted"] == 1
        assert preview["plat_deleted"] == 1
        assert preview["balance_deleted"] == 1
        assert _rows(app) == before
        invalid = app.ledger_history_retention_preview(0)
        assert invalid["ok"] is False and invalid["error"]
        assert _rows(app) == before
    finally:
        app.shutdown()


def test_retention_preview_worker_does_not_block_shared_db(
    temp_data_dir, qapp, monkeypatch
):
    """Preview scan runs on a private READ-ONLY connection: reads/writes stay free."""
    app = _app()
    results: list[tuple[int, dict]] = []
    app.ledger_retention_preview_done.connect(
        lambda token, payload: results.append((token, payload))
    )
    entered = threading.Event()
    gate = threading.Event()
    original_query_one = ledger_module._LedgerConnection.query_one

    def slow_query_one(self, sql, params=()):
        if "COUNT(*) AS n FROM ledger_events" in sql:
            entered.set()
            assert gate.wait(10.0)
        return original_query_one(self, sql, params)

    monkeypatch.setattr(ledger_module._LedgerConnection, "query_one", slow_query_one)
    try:
        _seed_old_history(app)
        rev_before = app.ledger._revision()
        token = app.request_ledger_history_retention_preview(30)
        assert entered.wait(5.0)
        # the preview worker is blocked mid-scan; shared reads AND a write must pass
        started = time.perf_counter()
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 2
        assert app.ledger.unresolved_count() == 1
        assert app.status()["inventory"] is not None
        app.db.execute(
            "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
            ("_preview_probe", "written-during-preview"),
        )
        elapsed = time.perf_counter() - started
        assert elapsed < 1.5, f"preview blocked the shared DB for {elapsed:.2f}s"
        # the write succeeded → the preview did not hold a write lock; preview is pending
        assert app.ledger.meta_get("_preview_probe") == "written-during-preview"
        assert results == []
        gate.set()
        assert _wait_until(qapp, lambda: bool(results), timeout=10.0)
        got_token, payload = results[0]
        assert got_token == token
        assert payload["ok"] is True and payload["days"] == 30
        assert payload["dry_run"] is True
        assert payload["events_deleted"] == 1
        assert payload["plat_deleted"] == 1
        assert payload["balance_deleted"] == 1
        # the preview changed neither the epoch nor any ledger row
        assert app.ledger._revision() == rev_before
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 2
        assert app.ledger.last_retention_status() is None
    finally:
        gate.set()
        app.shutdown()


def test_retention_preview_latest_wins_drops_stale_result(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    results: list[tuple[int, dict]] = []
    app.ledger_retention_preview_done.connect(
        lambda token, payload: results.append((token, payload))
    )
    entered = [threading.Event(), threading.Event()]
    gates = [threading.Event(), threading.Event()]
    calls: list[int] = []

    def fake_preview(days):
        idx = len(calls)
        calls.append(days)
        entered[idx].set()
        gates[idx].wait(10.0)
        return {"ok": True, "days": days, "changed": True, "events_deleted": days}

    monkeypatch.setattr(app, "ledger_history_retention_preview", fake_preview)
    try:
        first = app.request_ledger_history_retention_preview(30)
        assert entered[0].wait(5.0)
        second = app.request_ledger_history_retention_preview(60)
        assert entered[1].wait(5.0)
        assert second > first
        gates[1].set()
        assert _wait_until(qapp, lambda: bool(results))
        assert results[0][0] == second
        assert results[0][1]["days"] == 60
        gates[0].set()
        # let the stale first worker finish and emit; its token is older → dropped
        assert _wait_until(qapp, lambda: False, timeout=0.3) is False
        assert calls == [30, 60]
        assert len(results) == 1
        assert results[0][1]["days"] == 60
    finally:
        gates[0].set()
        gates[1].set()
        app.shutdown()


def test_retention_preview_cancel_drops_in_flight_result(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    results: list[tuple[int, dict]] = []
    app.ledger_retention_preview_done.connect(
        lambda token, payload: results.append((token, payload))
    )
    entered = threading.Event()
    gate = threading.Event()

    def fake_preview(days):
        entered.set()
        gate.wait(10.0)
        return {"ok": True, "days": days, "changed": True, "events_deleted": 1}

    monkeypatch.setattr(app, "ledger_history_retention_preview", fake_preview)
    try:
        app.request_ledger_history_retention_preview(30)
        assert entered.wait(5.0)
        app.cancel_ledger_history_retention_preview()
        gate.set()
        assert _wait_until(qapp, lambda: False, timeout=0.3) is False
        assert results == []
    finally:
        gate.set()
        app.shutdown()


def test_retention_delete_does_not_block_shared_db_reads(
    temp_data_dir, qapp, monkeypatch
):
    """A paused DELETE transaction (private WAL writer) must not freeze status()/reads."""
    app = _app()
    events: list[tuple[bool, dict]] = []
    app.ledger_retention_done.connect(lambda ok, payload: events.append((ok, payload)))
    entered = threading.Event()
    gate = threading.Event()
    original_execute = ledger_module._LedgerConnection.execute

    def slow_execute(self, sql, params=()):
        if "DELETE FROM ledger_events" in sql:
            entered.set()
            assert gate.wait(10.0)
        return original_execute(self, sql, params)

    monkeypatch.setattr(ledger_module._LedgerConnection, "execute", slow_execute)
    try:
        _seed_old_history(app)
        rev_before = app.ledger._revision()
        assert app.start_ledger_history_prune(30) is True
        assert entered.wait(5.0)
        # the prune TX is open and paused inside DELETE (not committed yet)
        started = time.perf_counter()
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 2
        assert app.db.query("SELECT COUNT(*) AS n FROM ledger_plat")[0]["n"] == 1
        assert app.db.query("SELECT COUNT(*) AS n FROM ledger_balance")[0]["n"] == 2
        assert app.ledger.unresolved_count() == 1
        st = app.status()
        assert st["inventory"] is not None
        assert app.ledger.wallet_state() is not None
        elapsed = time.perf_counter() - started
        assert elapsed < 1.5, f"DELETE TX blocked shared reads for {elapsed:.2f}s"
        assert events == []  # the worker is still inside the transaction
        gate.set()
        assert _wait_until(qapp, lambda: bool(events), timeout=10.0)
        ok, payload = events[0]
        assert ok is True and payload["changed"] is True
        assert payload["events_deleted"] == 1
        assert payload["plat_deleted"] == 1
        assert payload["balance_deleted"] == 1
        assert app.ledger._revision() == rev_before + 1
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 1
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 0
    finally:
        gate.set()
        app.shutdown()
