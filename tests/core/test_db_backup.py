"""Stage 7: Database user_version, online backup and full integrity_check."""
from __future__ import annotations

import hashlib
import shutil
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from havvframe.core.db import (
    RUNTIME_SCHEMA_STATEMENTS,
    SCHEMA_VERSION,
    Database,
    DatabaseError,
)
from havvframe.inventory.ledger import InventoryLedger

from .conftest import CATALOG_PATH


def _fresh(tmp_path, name="ops.sqlite"):
    return Database(tmp_path / name, catalog_path=CATALOG_PATH)


def _wal_path(db):
    return Path(str(db.path) + "-wal")


# --------------------------------------------------------------------------- user_version
def test_new_database_sets_user_version_and_reinit_is_idempotent(tmp_path):
    db = _fresh(tmp_path)
    try:
        assert SCHEMA_VERSION >= 1
        assert db.query_one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
        assert db.ensure_catalog() is True
        assert db.query_one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
        assert db.ensure_catalog() is True
        # version is in the SQLite header, not in ledger_meta
        InventoryLedger(db)
        assert db.query_one(
            "SELECT value FROM ledger_meta WHERE key LIKE '%user_version%'"
        ) is None
    finally:
        db.close()
    again = _fresh(tmp_path)
    try:
        assert again.query_one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
    finally:
        again.close()


def test_old_database_is_migrated_and_version_is_set_in_the_same_transaction(tmp_path):
    import havvframe.core.db as db_module

    path = tmp_path / "old.sqlite"
    shutil.copyfile(CATALOG_PATH, path)
    con = sqlite3.connect(path)
    con.execute("DROP TABLE price_history")  # simulate an older runtime schema
    con.execute("INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('marker', 'keep')")
    con.execute("PRAGMA user_version = 0")
    con.commit()
    con.close()

    db = Database(path, catalog_path=CATALOG_PATH, auto_ensure=False)
    try:
        assert db.query_one("PRAGMA user_version")["user_version"] == 0
        # a failing runtime DDL rolls the migration + user_version back together
        broken = tuple(RUNTIME_SCHEMA_STATEMENTS) + ("CREATE TABLE ??? broken",)
        original = db_module.RUNTIME_SCHEMA_STATEMENTS
        db_module.RUNTIME_SCHEMA_STATEMENTS = broken
        try:
            with pytest.raises(sqlite3.OperationalError):
                db.ensure_catalog()
        finally:
            db_module.RUNTIME_SCHEMA_STATEMENTS = original
        assert db.query_one("PRAGMA user_version")["user_version"] == 0
        assert db.has_table("price_history") is False
        assert db.query_one("SELECT value FROM inventory_meta WHERE key='marker'")["value"] == "keep"

        assert db.ensure_catalog() is True
        assert db.query_one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
        assert db.has_table("price_history") is True
        assert db.query_one("SELECT value FROM inventory_meta WHERE key='marker'")["value"] == "keep"
    finally:
        db.close()


def _dir_snapshot(folder):
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.iterdir())
        if p.is_file()
    }


def test_future_schema_version_is_refused_without_modifying_the_database(tmp_path):
    """The Checker probe: a future DB in DELETE mode must stay byte-identical."""
    path = tmp_path / "future.sqlite"
    db = _fresh(tmp_path, name="future.sqlite")
    db.execute("INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('marker', 'keep')")
    db.execute("PRAGMA journal_mode = DELETE")  # rollback-journal mode, like the probe
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 5}")
    db.close()
    before = _dir_snapshot(tmp_path)
    assert set(before) == {"future.sqlite"}

    again = Database(path, catalog_path=CATALOG_PATH, auto_ensure=False)
    try:
        with pytest.raises(DatabaseError, match="newer"):
            again.ensure_catalog()
        assert _dir_snapshot(tmp_path) == before  # no -wal/-shm, file byte-identical
        # read-only inspection through the same Database also does not switch WAL
        assert again.query_one("PRAGMA journal_mode")["journal_mode"] == "delete"
        assert again.query_one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION + 5
        assert again.query_one("SELECT value FROM inventory_meta WHERE key='marker'")["value"] == "keep"
        assert _dir_snapshot(tmp_path) == before
    finally:
        again.close()
    assert _dir_snapshot(tmp_path) == before

    # auto_ensure=True refuses too, and still leaves the file byte-identical
    with pytest.raises(DatabaseError, match="newer"):
        Database(path, catalog_path=CATALOG_PATH)
    assert _dir_snapshot(tmp_path) == before


def test_future_wal_database_is_refused_without_new_files(tmp_path):
    """A cleanly closed WAL-mode future DB must also be refused without mutation."""
    path = tmp_path / "future_wal.sqlite"
    db = _fresh(tmp_path, name="future_wal.sqlite")
    db.execute("INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('marker', 'keep')")
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 2}")
    db.close()  # last connection checkpoints the WAL and removes -wal/-shm
    before = _dir_snapshot(tmp_path)
    assert set(before) == {"future_wal.sqlite"}
    with pytest.raises(DatabaseError, match="newer"):
        Database(path, catalog_path=CATALOG_PATH)
    assert _dir_snapshot(tmp_path) == before


def test_future_wal_database_with_live_wal_is_refused_without_mutation(tmp_path):
    """user_version committed only to the WAL is still detected; no new files appear."""
    path = tmp_path / "live_wal_future.sqlite"
    writer = sqlite3.connect(path)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE marker (value TEXT)")
        writer.execute("INSERT INTO marker VALUES ('keep')")
        writer.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 3}")
        writer.commit()
        wal = Path(str(path) + "-wal")
        assert wal.is_file() and wal.stat().st_size > 0
        before_names = {p.name for p in tmp_path.iterdir()}
        before_main = hashlib.sha256(path.read_bytes()).hexdigest()
        with pytest.raises(DatabaseError, match="newer"):
            Database(path, catalog_path=CATALOG_PATH)
        assert {p.name for p in tmp_path.iterdir()} == before_names
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before_main
    finally:
        writer.close()


def test_clear_does_not_reset_user_version(tmp_path):
    db = _fresh(tmp_path)
    try:
        InventoryLedger(db)
        assert db.query_one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
        InventoryLedger(db).clear()
        assert db.query_one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
    finally:
        db.close()


# --------------------------------------------------------------------------- backup
def test_online_backup_includes_uncheckpointed_wal_and_source_keeps_working(tmp_path):
    db = _fresh(tmp_path)
    try:
        db.execute(
            "INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('marker', 'in-wal')"
        )
        wal = _wal_path(db)
        assert wal.is_file() and wal.stat().st_size > 0  # WAL has not been checkpointed
        # the main file alone does not contain the fresh row (proof it lives in the WAL)
        main_only = tmp_path / "main-only.sqlite"
        shutil.copyfile(db.path, main_only)
        c = sqlite3.connect(main_only)
        try:
            assert c.execute(
                "SELECT COUNT(*) FROM inventory_meta WHERE key='marker'"
            ).fetchone()[0] == 0
        finally:
            c.close()

        dest = tmp_path / "backups" / "copy.sqlite"
        result = db.backup(dest)
        assert result == dest and dest.is_file()

        copy = sqlite3.connect(dest)
        try:
            assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert copy.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            assert copy.execute(
                "SELECT value FROM inventory_meta WHERE key='marker'"
            ).fetchone()[0] == "in-wal"
            assert copy.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 4009
        finally:
            copy.close()

        # the source connection stays open, usable and unchanged
        assert db.query_one("SELECT value FROM inventory_meta WHERE key='marker'")["value"] == "in-wal"
        db.execute("INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('after', 'ok')")
        assert db.query_one("SELECT value FROM inventory_meta WHERE key='after'")["value"] == "ok"
        assert db.query_one("PRAGMA integrity_check")["integrity_check"] == "ok"
        assert db.query_one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
    finally:
        db.close()


def test_backup_replaces_existing_destination_and_leaves_no_temp(tmp_path):
    db = _fresh(tmp_path)
    try:
        dest = tmp_path / "b.sqlite"
        db.backup(dest)
        db.execute("INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('n', '2')")
        assert db.backup(dest) == dest
        copy = sqlite3.connect(dest)
        try:
            assert copy.execute(
                "SELECT value FROM inventory_meta WHERE key='n'"
            ).fetchone()[0] == "2"
        finally:
            copy.close()
        leftovers = [p.name for p in tmp_path.iterdir() if p.name.startswith(".b.sqlite.")]
        assert leftovers == []
    finally:
        db.close()


def test_backup_rejects_bad_destinations_without_leaving_garbage(tmp_path):
    db = _fresh(tmp_path)
    try:
        with pytest.raises(DatabaseError, match="differ"):
            db.backup(db.path)
        assert db.query_one("PRAGMA integrity_check")["integrity_check"] == "ok"

        a_dir = tmp_path / "a_dir"
        a_dir.mkdir()
        before = {p.name for p in tmp_path.iterdir()}
        with pytest.raises(DatabaseError, match="directory"):
            db.backup(a_dir)
        assert {p.name for p in tmp_path.iterdir()} == before
        assert list(a_dir.iterdir()) == []

        a_file = tmp_path / "not_a_dir"
        a_file.write_text("x", encoding="utf-8")
        with pytest.raises(OSError):
            db.backup(a_file / "b.sqlite")
        assert a_file.read_text(encoding="utf-8") == "x"
        assert [p.name for p in tmp_path.iterdir() if ".tmp" in p.name] == []
    finally:
        db.close()


def test_failed_backup_keeps_previous_destination(tmp_path, monkeypatch):
    import havvframe.core.db as db_module

    db = _fresh(tmp_path)
    try:
        dest = tmp_path / "backup.sqlite"
        db.backup(dest)
        previous = dest.read_bytes()
        db.execute("INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('new', 'row')")
        monkeypatch.setattr(db_module, "_integrity_messages", lambda conn: ["corrupt page"])
        with pytest.raises(DatabaseError, match="integrity"):
            db.backup(dest)
        monkeypatch.undo()
        # older good backup is untouched and no temp is left behind
        assert dest.read_bytes() == previous
        assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".backup.sqlite.")] == []
        # the source is still fine
        assert db.query_one("SELECT value FROM inventory_meta WHERE key='new'")["value"] == "row"
    finally:
        db.close()


def test_backup_and_integrity_refuse_in_memory_or_missing_file(tmp_path):
    db = Database(":memory:", catalog_path=tmp_path / "missing.sqlite", auto_ensure=False)
    try:
        db.execute("CREATE TABLE t (x INTEGER)")
        with pytest.raises(DatabaseError):
            db.backup(tmp_path / "never.sqlite")
        with pytest.raises(DatabaseError):
            db.check_integrity()
        assert not (tmp_path / "never.sqlite").exists()
    finally:
        db.close()


# --------------------------------------------------------------------------- integrity_check
def test_integrity_check_is_ok_and_does_not_modify_the_database(tmp_path):
    db = _fresh(tmp_path)
    try:
        db.execute("INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('m', 'v')")
        result = db.check_integrity()
        assert result == {"ok": True, "messages": ["ok"]}
        # nothing was repaired/reset/cleared by the check
        assert db.query_one("SELECT value FROM inventory_meta WHERE key='m'")["value"] == "v"
        assert db.query_one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
        assert db.query_one("SELECT COUNT(*) AS n FROM items")["n"] == 4009
        assert db.query_one("PRAGMA integrity_check")["integrity_check"] == "ok"
    finally:
        db.close()


def test_integrity_check_reports_a_corrupt_database(tmp_path):
    src = tmp_path / "src.sqlite"
    db = Database(src, catalog_path=CATALOG_PATH)
    db.execute("INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('m', 'v')")
    db.close()
    bad_path = tmp_path / "bad.sqlite"
    shutil.copyfile(src, bad_path)
    with open(bad_path, "r+b") as fh:
        fh.seek(4096 * 40)
        fh.write(b"\xff\x00garbage" * 200)

    bad = Database(bad_path, catalog_path=CATALOG_PATH, auto_ensure=False)
    try:
        result = bad.check_integrity()
        assert result["ok"] is False
        assert result["messages"]
        assert any(
            "malformed" in m.lower() or "corrupt" in m.lower()
            for m in result["messages"]
        )
        # a backup of the corrupt DB must not leave a destination (or temp) behind
        dest = tmp_path / "bad-backup.sqlite"
        with pytest.raises((DatabaseError, sqlite3.Error)):
            bad.backup(dest)
        assert not dest.exists()
        assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".bad-backup.sqlite.")] == []
    finally:
        bad.close()


# --------------------------------------------------------------------------- concurrency (must-fix 2)
def test_backup_does_not_hold_the_shared_lock_during_copy(tmp_path, monkeypatch):
    """While the copy is paused, the shared connection (what UI status uses) is free."""
    import havvframe.core.db as db_module

    db = _fresh(tmp_path)
    try:
        db.execute("INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('before', '1')")
        gate = threading.Event()
        entered = threading.Event()
        real = db_module._sqlite_backup

        def slow(src, dst):
            entered.set()
            assert gate.wait(10.0)
            return real(src, dst)

        monkeypatch.setattr(db_module, "_sqlite_backup", slow)
        dest = tmp_path / "slow-backup.sqlite"
        result: dict = {}

        def run():
            try:
                result["path"] = db.backup(dest)
            except BaseException as exc:  # noqa: BLE001
                result["error"] = exc

        worker = threading.Thread(target=run)
        worker.start()
        try:
            assert entered.wait(5.0)
            started = time.perf_counter()
            # shared-connection reads and writes must not wait for the copy
            assert db.query_one("SELECT COUNT(*) AS n FROM items")["n"] == 4009
            db.execute(
                "INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('during', 'written')"
            )
            assert db.query_one(
                "SELECT value FROM inventory_meta WHERE key='during'"
            )["value"] == "written"
            elapsed = time.perf_counter() - started
            assert elapsed < 1.5, f"shared Database was blocked for {elapsed:.2f}s"
        finally:
            gate.set()
            worker.join(10.0)
        assert not worker.is_alive()
        assert "error" not in result, result.get("error")
        assert result["path"] == dest
        # the copy was made after the concurrent write committed → consistent & fresh
        copy = sqlite3.connect(dest)
        try:
            assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert copy.execute(
                "SELECT value FROM inventory_meta WHERE key='during'"
            ).fetchone()[0] == "written"
            assert copy.execute(
                "SELECT value FROM inventory_meta WHERE key='before'"
            ).fetchone()[0] == "1"
        finally:
            copy.close()
        assert db.query_one("SELECT value FROM inventory_meta WHERE key='before'")["value"] == "1"
    finally:
        db.close()


def test_integrity_check_does_not_hold_the_shared_lock_during_copy(tmp_path, monkeypatch):
    import havvframe.core.db as db_module

    db = _fresh(tmp_path)
    try:
        gate = threading.Event()
        entered = threading.Event()
        real = db_module._sqlite_backup

        def slow(src, dst):
            entered.set()
            assert gate.wait(10.0)
            return real(src, dst)

        monkeypatch.setattr(db_module, "_sqlite_backup", slow)
        result: dict = {}

        def run():
            result["value"] = db.check_integrity()

        worker = threading.Thread(target=run)
        worker.start()
        try:
            assert entered.wait(5.0)
            started = time.perf_counter()
            assert db.query_one("SELECT COUNT(*) AS n FROM items")["n"] == 4009
            elapsed = time.perf_counter() - started
            assert elapsed < 1.5, f"shared Database was blocked for {elapsed:.2f}s"
        finally:
            gate.set()
            worker.join(10.0)
        assert not worker.is_alive()
        assert result.get("value", {}).get("ok") is True
        assert db.query_one("PRAGMA integrity_check")["integrity_check"] == "ok"
    finally:
        db.close()
