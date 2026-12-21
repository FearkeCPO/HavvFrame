"""SQLite storage for HavvFrame (catalog copy + runtime tables).

The application ships a pre-built catalog asset (``assets/havvframe_catalog.sqlite``:
items, sets, relic tables, recipe products and the runtime tables).  On first launch
the asset is copied to the user data directory (``%LOCALAPPDATA%\\HavvFrame\\
havvframe.sqlite`` by default) and all later writes go to that private copy; the asset
itself is never modified.

All access goes through one shared ``sqlite3`` connection guarded by an ``RLock`` so
the same :class:`Database` can be used from the UI thread, the proxy addon thread and
the AlecaFrame watcher thread.  The connection runs in autocommit mode
(``isolation_level=None``); use :meth:`Database.transaction` when several statements
must be atomic.  ``execute``/``executemany`` commit immediately when no explicit
transaction is open and join the open transaction otherwise.

The runtime tables have foreign keys declared in the catalog schema, but
``PRAGMA foreign_keys`` is intentionally left OFF: ``price_cache`` may legitimately
reference synthetic / non-catalog item ids and the inventory tables are rewritten by
the inventory service.  Referential integrity is maintained by the callers.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence

from . import paths

log = logging.getLogger(__name__)

Params = "Mapping[str, Any] | Sequence[Any]"

# Tables owned by the runtime side (catalog tables come from the shipped asset).
INVENTORY_TABLES: tuple[str, ...] = (
    "inventory_upgrades",
    "inventory_upgrade_levels",
    "inventory_pending",
    "inventory_mastery",
    "inventory_equipment",
    "inventory_stacks",
)

# ``CREATE TABLE IF NOT EXISTS`` statements: used when the catalog asset has to be
# created from scratch or when an older catalog copy lacks a runtime table.  They
# never ALTER or DROP anything, so a lazy migration of e.g. ``price_cache`` done by the
# market client is not fought by this module.
RUNTIME_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS price_cache (
      item_id          TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
      platform         TEXT NOT NULL DEFAULT 'pc',
      crossplay        INTEGER NOT NULL DEFAULT 0,
      min_price        INTEGER,
      per_trade        INTEGER,
      min_price_unit   REAL,
      quantity         INTEGER,
      seller           TEXT,
      seller_status    TEXT,
      seller_platform  TEXT,
      order_updated_at TEXT,
      fetched_at       INTEGER NOT NULL,
      source           TEXT NOT NULL DEFAULT 'top',
      stale            INTEGER NOT NULL DEFAULT 0,
      error            TEXT,
      raw_json         TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_price_cache_fetched ON price_cache(fetched_at)",
    """
    CREATE TABLE IF NOT EXISTS price_history (
      id             INTEGER PRIMARY KEY AUTOINCREMENT,
      item_id        TEXT NOT NULL,
      fetched_at     INTEGER NOT NULL,
      min_price      INTEGER,
      per_trade      INTEGER,
      min_price_unit REAL,
      seller_status  TEXT,
      source         TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_price_history_item ON price_history(item_id, fetched_at)",
    """
    CREATE TABLE IF NOT EXISTS inventory_stacks (
      game_ref   TEXT PRIMARY KEY,
      item_count INTEGER NOT NULL DEFAULT 0,
      sections   TEXT,
      updated_at INTEGER
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS inventory_equipment (
      game_ref    TEXT NOT NULL,
      instance_id TEXT NOT NULL DEFAULT '',
      section     TEXT NOT NULL,
      xp          INTEGER NOT NULL DEFAULT 0,
      updated_at  INTEGER,
      PRIMARY KEY (game_ref, instance_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS inventory_mastery (
      game_ref   TEXT PRIMARY KEY,
      xp         INTEGER NOT NULL DEFAULT 0,
      updated_at INTEGER
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS inventory_pending (
      recipe_game_ref TEXT PRIMARY KEY,
      instance_id     TEXT,
      completion_ms   INTEGER,
      updated_at      INTEGER
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS inventory_upgrades (
      game_ref   TEXT NOT NULL,
      source     TEXT NOT NULL,
      item_count INTEGER NOT NULL DEFAULT 1,
      updated_at INTEGER,
      PRIMARY KEY (game_ref, source)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS inventory_upgrade_levels (
      game_ref   TEXT NOT NULL,
      source     TEXT NOT NULL,
      level      INTEGER NOT NULL DEFAULT 0,
      item_count INTEGER NOT NULL DEFAULT 1,
      updated_at INTEGER,
      PRIMARY KEY (game_ref, source, level)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS inventory_meta (
      key   TEXT PRIMARY KEY,
      value TEXT
    )
    """,
)

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DatabaseError(RuntimeError):
    """Raised when the database file cannot be prepared or opened."""


class Database:
    """Thread-safe wrapper around the per-user SQLite database.

    Parameters
    ----------
    path:
        Target database file.  Defaults to :func:`havvframe.core.paths.database_path`
        (``%LOCALAPPDATA%\\HavvFrame\\havvframe.sqlite``, overridable with
        ``HAVVFRAME_DATA_DIR``).
    catalog_path:
        Shipped catalog asset copied on first launch.  Defaults to
        :func:`havvframe.core.paths.catalog_asset_path`.
    auto_ensure:
        When true (default) :meth:`ensure_catalog` runs in ``__init__``: the catalog is
        copied if the database file does not exist yet and the runtime tables are
        created if missing.
    """

    def __init__(
        self,
        path: Path | str | None = None,
        catalog_path: Path | str | None = None,
        *,
        auto_ensure: bool = True,
    ) -> None:
        self.path: Path = Path(path) if path is not None else paths.database_path()
        self.catalog_path: Path = (
            Path(catalog_path) if catalog_path is not None else paths.catalog_asset_path()
        )
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._tx_depth = 0
        self._closed = False
        if auto_ensure:
            self.ensure_catalog()

    # ------------------------------------------------------------------ context
    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the connection (rolls back an unfinished explicit transaction)."""
        with self._lock:
            conn = self._conn
            self._conn = None
            self._closed = True
            self._tx_depth = 0
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    def __del__(self) -> None:  # pragma: no cover - best effort cleanup
        try:
            self.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ setup
    def ensure_catalog(self) -> bool:
        """Prepare the database file and runtime tables; return catalog availability.

        * Copies ``catalog_path`` to :attr:`path` when the target does not exist yet
          (or is empty).  The copy is written to a temp file next to the target and
          atomically renamed, so an interrupted first launch cannot leave a
          half-written database behind.
        * Opens the connection and applies PRAGMAs (WAL, busy timeout).
        * Creates the runtime tables/indexes with ``IF NOT EXISTS``.
        * Returns ``True`` when the catalog tables (``items``) are present.
        """
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._copy_catalog_if_needed()
            conn = self._connect()
            for statement in RUNTIME_SCHEMA_STATEMENTS:
                conn.execute(statement)
            self._migrate_item_sub_icons()
            return self._has_table_unlocked("items")

    def _migrate_item_sub_icons(self) -> None:
        """0.4.5: add ``items.sub_icon`` to an older local DB and fill it from the asset.

        The shipped catalog is only copied when the local DB is missing, so existing
        installs keep the old ``items`` table (no ``sub_icon`` column).  WFM's component
        sub-icons (нейрооптика → prime_helmet, система → prime_systems, …) live in the
        catalog asset: attach it read-only and copy the column once.
        """
        conn = self._conn
        if conn is None:
            return
        try:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(items)")}
        except sqlite3.Error:
            return
        if not cols:
            return  # no catalog in this DB at all
        added = False
        if "sub_icon" not in cols:
            try:
                conn.execute("ALTER TABLE items ADD COLUMN sub_icon TEXT")
                added = True
            except sqlite3.Error:
                log.info("items.sub_icon: ALTER TABLE failed", exc_info=True)
                return
        source = self.catalog_path
        if not source.is_file():
            return
        try:
            if source.resolve() == self.path.resolve():
                return
        except OSError:
            pass
        try:
            if not added:
                has_any = conn.execute(
                    "SELECT COUNT(*) FROM items WHERE sub_icon IS NOT NULL"
                ).fetchone()[0]
                if has_any:
                    return
        except sqlite3.Error:
            return
        attached = False
        try:
            conn.execute("ATTACH DATABASE ? AS catalog_src", (str(source),))
            attached = True
            src_cols = {
                str(r[1]) for r in conn.execute("PRAGMA catalog_src.table_info(items)")
            }
            if "sub_icon" in src_cols:
                conn.execute(
                    "UPDATE items SET sub_icon = (SELECT s.sub_icon FROM catalog_src.items s "
                    "WHERE s.id = items.id) WHERE sub_icon IS NULL"
                )
                log.info("items.sub_icon migrated from the catalog asset")
        except sqlite3.Error:
            log.info("items.sub_icon migration failed", exc_info=True)
        finally:
            if attached:
                try:
                    conn.execute("DETACH DATABASE catalog_src")
                except sqlite3.Error:
                    pass

    def _copy_catalog_if_needed(self) -> None:
        target = self.path
        source = self.catalog_path
        try:
            needs_copy = (not target.exists()) or target.stat().st_size == 0
        except OSError:
            needs_copy = True
        if not needs_copy or not source.is_file():
            return
        try:
            if target.exists() and source.resolve() == target.resolve():
                return
        except OSError:
            pass
        tmp = target.with_name(f"{target.name}.tmp-{os.getpid()}-{threading.get_ident()}")
        try:
            shutil.copyfile(source, tmp)
            os.replace(tmp, target)
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise DatabaseError(
                f"could not copy catalog asset {source.name!r} to {target.name!r}: {exc}"
            ) from exc

    def _connect(self) -> sqlite3.Connection:
        conn = self._conn
        if conn is not None:
            return conn
        self._closed = False
        try:
            conn = sqlite3.connect(
                str(self.path),
                timeout=5.0,
                check_same_thread=False,
                isolation_level=None,  # explicit transactions only
            )
        except sqlite3.Error as exc:
            raise DatabaseError(f"could not open database {self.path.name!r}: {exc}") from exc
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            try:
                conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.Error:
                # e.g. a read-only filesystem: keep the default journal mode.
                pass
            conn.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.Error as exc:
            conn.close()
            raise DatabaseError(f"could not configure database {self.path.name!r}: {exc}") from exc
        self._conn = conn
        self._tx_depth = 0
        return conn

    def _require_conn(self) -> sqlite3.Connection:
        conn = self._conn
        if conn is None:
            if self._closed:
                raise DatabaseError("database is closed")
            conn = self._connect()
        return conn

    # ------------------------------------------------------------------ queries
    def query(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        """Run a SELECT and return all rows as plain dicts (column name -> value)."""
        with self._lock:
            conn = self._require_conn()
            cursor = conn.execute(sql, params)
            try:
                rows = cursor.fetchall()
            finally:
                cursor.close()
            return [dict(row) for row in rows]

    def query_one(self, sql: str, params: Any = ()) -> dict[str, Any] | None:
        """Run a SELECT and return the first row as a dict, or ``None``."""
        with self._lock:
            conn = self._require_conn()
            cursor = conn.execute(sql, params)
            try:
                row = cursor.fetchone()
            finally:
                cursor.close()
            return dict(row) if row is not None else None

    def execute(self, sql: str, params: Any = ()) -> int:
        """Run one statement and return ``cursor.rowcount``.

        Commits immediately when no explicit :meth:`transaction` is open; inside a
        transaction the statement becomes part of it.  ``params`` may be a positional
        sequence or a mapping for ``:name`` placeholders.
        """
        with self._lock:
            conn = self._require_conn()
            cursor = conn.execute(sql, params)
            try:
                return int(cursor.rowcount)
            finally:
                cursor.close()

    def executemany(self, sql: str, seq_of_params: Sequence[Any] | Iterator[Any]) -> int:
        """Run one statement for every parameter set; return total ``rowcount``."""
        rows = list(seq_of_params)
        if not rows:
            return 0
        with self._lock:
            conn = self._require_conn()
            cursor = conn.executemany(sql, rows)
            try:
                return int(cursor.rowcount)
            finally:
                cursor.close()

    @contextmanager
    def transaction(self) -> Iterator["Database"]:
        """Run a block atomically.

        The outer block uses ``BEGIN IMMEDIATE`` (takes the write lock up front) and
        commits on success / rolls back on any exception.  Nested blocks become
        ``SAVEPOINT``s.  The internal lock is held for the whole block, so other
        threads calling the same :class:`Database` wait until it finishes: do not wait
        for another thread that needs the database inside the block.
        """
        with self._lock:
            conn = self._require_conn()
            depth = self._tx_depth
            if depth > 0:
                savepoint = f"hf_sp_{depth}"
                conn.execute(f"SAVEPOINT {savepoint}")
                self._tx_depth = depth + 1
                try:
                    yield self
                except BaseException:
                    try:
                        conn.execute(f"ROLLBACK TO {savepoint}")
                        conn.execute(f"RELEASE {savepoint}")
                    finally:
                        self._tx_depth = depth
                    raise
                else:
                    conn.execute(f"RELEASE {savepoint}")
                    self._tx_depth = depth
                return
            conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            try:
                yield self
            except BaseException:
                self._tx_depth = 0
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            else:
                self._tx_depth = 0
                try:
                    conn.execute("COMMIT")
                except sqlite3.Error:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise

    # ------------------------------------------------------------------ helpers
    def _has_table_unlocked(self, name: str) -> bool:
        if not _IDENT_RE.match(name or ""):
            raise ValueError(f"invalid table name: {name!r}")
        conn = self._require_conn()
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ? LIMIT 1",
            (name,),
        ).fetchone()
        return row is not None

    def has_table(self, name: str) -> bool:
        """Return whether a table or view with this name exists."""
        with self._lock:
            return self._has_table_unlocked(name)

    @property
    def has_catalog(self) -> bool:
        """True when the catalog tables (``items``) are available in this database."""
        return self.has_table("items")

    @property
    def connection(self) -> sqlite3.Connection:
        """The underlying connection (autocommit mode, ``row_factory=sqlite3.Row``).

        Prefer :meth:`query`/:meth:`execute`; direct use bypasses the internal lock.
        """
        with self._lock:
            return self._require_conn()
