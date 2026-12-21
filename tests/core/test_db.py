"""Tests for havvframe.core.db.Database: first-launch copy, WAL, queries, transactions."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from havvframe.core.db import INVENTORY_TABLES, Database, DatabaseError
from havvframe.core.catalog import Catalog, CatalogError

from .conftest import CATALOG_PATH


def _fresh(tmp_path: Path, catalog_path: Path = CATALOG_PATH) -> Database:
    return Database(tmp_path / "havvframe.sqlite", catalog_path=catalog_path)


# --------------------------------------------------------------------------- setup
def test_first_launch_copies_catalog_and_enables_wal(tmp_path: Path):
    db = _fresh(tmp_path)
    try:
        assert db.path.is_file()
        assert db.has_catalog is True
        assert db.query_one("SELECT COUNT(*) AS n FROM items")["n"] == 4009
        assert db.query_one("SELECT COUNT(*) AS n FROM items WHERE is_reward = 1")["n"] == 618
        assert db.query_one("SELECT COUNT(*) AS n FROM relics")["n"] == 3361
        assert db.query_one("SELECT COUNT(*) AS n FROM items WHERE sub_icon IS NOT NULL")["n"] == 813
        mode = db.query_one("PRAGMA journal_mode")["journal_mode"]
        assert str(mode).lower() == "wal"
        # runtime tables exist even though the asset already ships them
        for table in ("price_cache", "price_history", "inventory_meta", *INVENTORY_TABLES):
            assert db.has_table(table), table
        # the asset must never be modified
        asset_stat = CATALOG_PATH.stat()
        assert asset_stat.st_size == 10_788_864  # 0.4.5: + items.sub_icon
    finally:
        db.close()


def test_existing_database_is_not_overwritten_on_next_start(tmp_path: Path):
    path = tmp_path / "havvframe.sqlite"
    db1 = Database(path, catalog_path=CATALOG_PATH)
    assert db1.has_catalog
    db1.execute("INSERT OR REPLACE INTO inventory_meta (key, value) VALUES (?, ?)", ("marker", "keep-me"))
    db1.close()

    db2 = Database(path, catalog_path=CATALOG_PATH)
    try:
        assert db2.query_one("SELECT value FROM inventory_meta WHERE key = ?", ("marker",))["value"] == "keep-me"
        assert db2.query_one("SELECT COUNT(*) AS n FROM items")["n"] == 4009
        assert db2.ensure_catalog() is True
        assert db2.query_one("SELECT value FROM inventory_meta WHERE key = ?", ("marker",))["value"] == "keep-me"
    finally:
        db2.close()


def test_default_path_uses_havvframe_data_dir_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "custom-data"
    monkeypatch.setenv("HAVVFRAME_DATA_DIR", str(data_dir))
    db = Database()
    try:
        assert db.path == data_dir / "havvframe.sqlite"
        assert db.catalog_path == CATALOG_PATH
        assert db.path.is_file()
        assert db.has_catalog
    finally:
        db.close()


def test_runtime_schema_can_be_created_without_catalog_asset(tmp_path: Path):
    db = Database(tmp_path / "empty.sqlite", catalog_path=tmp_path / "missing_catalog.sqlite")
    try:
        assert db.has_catalog is False
        assert db.ensure_catalog() is False
        for table in ("price_cache", "price_history", "inventory_meta", *INVENTORY_TABLES):
            assert db.has_table(table), table
        # the runtime tables are usable even without catalog data
        db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("k", "v"))
        assert db.query_one("SELECT value FROM inventory_meta WHERE key = ?", ("k",))["value"] == "v"
        with pytest.raises(CatalogError):
            Catalog(db).all_rewards()
    finally:
        db.close()


# --------------------------------------------------------------------------- queries
def test_query_execute_semantics(tmp_path: Path):
    db = _fresh(tmp_path)
    try:
        assert db.query("SELECT key, value FROM inventory_meta") == []
        assert db.query_one("SELECT value FROM inventory_meta WHERE key = ?", ("nope",)) is None

        assert db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("a", "1")) == 1
        assert db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("b", "2")) == 1
        # execute auto-commits outside an explicit transaction
        assert db.query_one("SELECT value FROM inventory_meta WHERE key = ?", ("a",)) == {"value": "1"}
        rows = db.query("SELECT key, value FROM inventory_meta ORDER BY key")
        assert rows == [{"key": "a", "value": "1"}, {"key": "b", "value": "2"}]
        assert all(type(row) is dict for row in rows)

        # named parameters
        assert db.query_one("SELECT value FROM inventory_meta WHERE key = :key", {"key": "b"})["value"] == "2"
        # rowcount for UPDATE / DELETE
        assert db.execute("UPDATE inventory_meta SET value = ? WHERE key = ?", ("10", "a")) == 1
        assert db.execute("UPDATE inventory_meta SET value = ? WHERE key = ?", ("x", "missing")) == 0
        assert db.execute("DELETE FROM inventory_meta WHERE key = ?", ("b",)) == 1
        assert db.query_one("SELECT COUNT(*) AS n FROM inventory_meta")["n"] == 1
        # a second Database on the same file sees committed writes
        other = Database(db.path, catalog_path=CATALOG_PATH, auto_ensure=False)
        try:
            assert other.query_one("SELECT value FROM inventory_meta WHERE key = ?", ("a",))["value"] == "10"
        finally:
            other.close()
    finally:
        db.close()


def test_executemany_returns_rowcount_and_handles_empty_input(tmp_path: Path):
    db = _fresh(tmp_path)
    try:
        assert db.executemany("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", []) == 0
        params = [(f"k{i}", str(i)) for i in range(5)]
        assert db.executemany("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", params) == 5
        assert db.query_one("SELECT COUNT(*) AS n FROM inventory_meta")["n"] == 5
        assert db.executemany(
            "INSERT OR REPLACE INTO inventory_meta (key, value) VALUES (?, ?)", [("k0", "override"), ("k1", "1")]
        ) == 2
        assert db.query_one("SELECT value FROM inventory_meta WHERE key = ?", ("k0",))["value"] == "override"
    finally:
        db.close()


# --------------------------------------------------------------------------- transactions
def test_transaction_commits_and_rolls_back(tmp_path: Path):
    db = _fresh(tmp_path)
    try:
        with db.transaction():
            db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("committed", "1"))
            assert db.query_one("SELECT value FROM inventory_meta WHERE key = ?", ("committed",))["value"] == "1"

        with pytest.raises(RuntimeError, match="boom"):
            with db.transaction():
                db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("rolled-back", "1"))
                db.execute("UPDATE inventory_meta SET value = ? WHERE key = ?", ("changed", "committed"))
                raise RuntimeError("boom")

        assert db.query_one("SELECT * FROM inventory_meta WHERE key = ?", ("rolled-back",)) is None
        assert db.query_one("SELECT value FROM inventory_meta WHERE key = ?", ("committed",))["value"] == "1"

        # a SQL error inside the block also rolls the whole transaction back
        db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("dup", "1"))
        with pytest.raises(sqlite3.IntegrityError):
            with db.transaction():
                db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("before-error", "1"))
                db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("dup", "2"))
        assert db.query_one("SELECT * FROM inventory_meta WHERE key = ?", ("before-error",)) is None
    finally:
        db.close()


def test_nested_transactions_use_savepoints(tmp_path: Path):
    db = _fresh(tmp_path)
    try:
        with db.transaction():
            db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("outer-1", "1"))
            with db.transaction():
                db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("inner-ok", "1"))
            with pytest.raises(ValueError):
                with db.transaction():
                    db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("inner-bad", "1"))
                    raise ValueError("inner failure")
            # inner failure rolled back only its savepoint; the outer transaction is alive
            assert db.query_one("SELECT * FROM inventory_meta WHERE key = ?", ("inner-bad",)) is None
            assert db.query_one("SELECT * FROM inventory_meta WHERE key = ?", ("inner-ok",)) is not None
            assert db.query_one("SELECT * FROM inventory_meta WHERE key = ?", ("outer-1",)) is not None
            db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("outer-2", "2"))
        rows = db.query("SELECT key FROM inventory_meta ORDER BY key")
        assert [r["key"] for r in rows] == ["inner-ok", "outer-1", "outer-2"]
    finally:
        db.close()


# --------------------------------------------------------------------------- lifecycle
def test_context_manager_and_close(tmp_path: Path):
    with Database(tmp_path / "ctx.sqlite", catalog_path=CATALOG_PATH) as db:
        assert db.has_catalog
        assert db.query_one("SELECT COUNT(*) AS n FROM items")["n"] == 4009
    with pytest.raises(DatabaseError):
        db.query("SELECT 1")
    db.close()  # idempotent

    db2 = Database(tmp_path / "ctx.sqlite", catalog_path=CATALOG_PATH)
    db2.close()
    with pytest.raises(DatabaseError):
        db2.execute("DELETE FROM inventory_meta")


def test_has_table_rejects_invalid_names_and_does_not_mutate_on_ensure(tmp_path: Path):
    db = _fresh(tmp_path)
    try:
        assert db.has_table("items") is True
        assert db.has_table("definitely_missing") is False
        with pytest.raises(ValueError):
            db.has_table("items; DROP TABLE items")
        with db.transaction():
            db.execute("INSERT INTO inventory_meta (key, value) VALUES (?, ?)", ("before", "1"))
        assert db.ensure_catalog() is True
        assert db.ensure_catalog() is True
        assert db.query_one("SELECT value FROM inventory_meta WHERE key = ?", ("before",))["value"] == "1"
        assert db.query_one("SELECT COUNT(*) AS n FROM items")["n"] == 4009
        # runtime DDL never touches the runtime data or price_cache structure
        cols = {r["name"] for r in db.query("PRAGMA table_info(price_cache)")}
        assert {"item_id", "platform", "crossplay", "min_price", "fetched_at"} <= cols
    finally:
        db.close()


# --------------------------------------------------------------------------- 0.4.5: items.sub_icon migration
def test_old_db_without_sub_icon_column_is_migrated(tmp_path: Path):
    """An existing local DB (old schema, no ``items.sub_icon``) gets the column + values
    from the shipped catalog asset on the next start (the asset is never overwritten)."""
    import shutil

    path = tmp_path / "old_local.sqlite"
    shutil.copyfile(CATALOG_PATH, path)
    con = sqlite3.connect(path)
    con.execute("ALTER TABLE items DROP COLUMN sub_icon")  # simulate pre-0.4.5 schema
    con.commit()
    assert "sub_icon" not in [r[1] for r in con.execute("PRAGMA table_info(items)")]
    con.close()

    db = Database(path, catalog_path=CATALOG_PATH)
    try:
        cols = [r["name"] for r in db.query("PRAGMA table_info(items)")]
        assert "sub_icon" in cols
        assert db.query_one("SELECT COUNT(*) AS n FROM items WHERE sub_icon IS NOT NULL")["n"] == 813
        row = db.query_one(
            "SELECT sub_icon FROM items WHERE ru_name = ?", ("Наутилус Прайм: Панцирь",)
        )
        assert row["sub_icon"] == "sub_icons/weapon/prime_carapace_128x128.png"
        # other data is intact
        assert db.query_one("SELECT COUNT(*) AS n FROM items")["n"] == 4009
    finally:
        db.close()

    # idempotent on the next start (column present, already filled)
    db2 = Database(path, catalog_path=CATALOG_PATH)
    try:
        assert db2.query_one("SELECT COUNT(*) AS n FROM items WHERE sub_icon IS NOT NULL")["n"] == 813
    finally:
        db2.close()


def test_migration_fills_empty_sub_icon_column(tmp_path: Path):
    """If the column exists but is empty (e.g. half-migrated DB), it is filled from the asset."""
    import shutil

    path = tmp_path / "half.sqlite"
    shutil.copyfile(CATALOG_PATH, path)
    con = sqlite3.connect(path)
    con.execute("UPDATE items SET sub_icon = NULL")
    con.commit()
    con.close()
    db = Database(path, catalog_path=CATALOG_PATH)
    try:
        assert db.query_one("SELECT COUNT(*) AS n FROM items WHERE sub_icon IS NOT NULL")["n"] == 813
    finally:
        db.close()
