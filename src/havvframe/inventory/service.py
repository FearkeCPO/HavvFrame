"""Inventory service: normalize a payload, persist it, answer marks/summary queries.

``InventoryService`` is the single entry point for inventory data.  AlecaFrame's
local cache (``%LOCALAPPDATA%\\AlecaFrame\\lastData.dat``) is the primary source in
the product: :class:`havvframe.inventory.alecaframe.AlecaFrameWatcher` decrypts it and
calls :meth:`InventoryService.apply_raw_payload` with the raw inventory dict.  The same
method also accepts a JSON import (plain raw inventory JSON, an ``InventoryJson``
envelope, a file's text/bytes) or any other source; the source label is recorded in
``inventory_meta.source`` for diagnostics.

Persistence is a full-snapshot replace inside one SQLite transaction: the
``inventory_stacks`` / ``inventory_equipment`` / ``inventory_mastery`` /
``inventory_pending`` / ``inventory_upgrades`` tables and the inventory keys of
``inventory_meta`` are rewritten atomically; ``price_cache`` and ``price_history`` are
never touched.  Reading back (:meth:`load_snapshot`) rebuilds the same
:class:`InventorySnapshot` from the database, so the app can show marks instantly at
startup before a fresh payload arrives.

Thread-safety: all public methods are guarded by an ``RLock`` because the watcher
thread calls :meth:`apply_raw_payload` while the UI thread calls
:meth:`marks_for_item` / :meth:`summary`.  Returned snapshots are cached and shared -
treat them as read-only.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Mapping

from ..core.catalog import Catalog
from ..core.db import INVENTORY_TABLES, Database
from ..core.models import InventorySnapshot, ItemMarks
from .marks import aggregate_marks, compute_marks
from .normalizer import (
    InventoryFormatError,
    aggregate_upgrade_levels,
    aggregate_upgrades,
    count_unmapped,
    is_relic_ref,
    iter_equipment_rows,
    iter_pending_rows,
    normalize_payload,
    stack_sections,
)

__all__ = ["InventoryService", "META_KEYS"]

#: Keys owned by the inventory service in ``inventory_meta``.
META_KEYS: tuple[str, ...] = (
    "last_sync",
    "fetched_at",
    "source",
    "credits",
    "platinum",
    "ducats",
    "endo",
    "mastery_xp",
    "avatar_id",
    "player_level",
    "unmapped",
)

_EMPTY_AGGREGATE: dict[str, int] = {
    "owned": 0,
    "in_foundry": 0,
    "set_complete": 0,
    "set_incomplete": 0,
    "set_almost": 0,
    "no_set": 0,
    "mastered": 0,
}


def _to_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _has_data(snapshot: InventorySnapshot) -> bool:
    return bool(
        snapshot.stacks
        or snapshot.equipment
        or snapshot.mastery
        or snapshot.pending
        or snapshot.upgrades
        or snapshot.relic_counts
    )


class InventoryService:
    """Persist inventory snapshots and compute marks against the catalog.

    Parameters
    ----------
    db:
        :class:`havvframe.core.db.Database` (the user's private copy).
    catalog:
        :class:`havvframe.core.catalog.Catalog`; created from ``db`` when omitted.
    """

    def __init__(self, db: Database, catalog: Catalog | None = None) -> None:
        self.db = db
        self.catalog = catalog if catalog is not None else Catalog(db)
        self._lock = threading.RLock()
        self._snapshot: InventorySnapshot | None = None
        self._aggregate: dict[str, int] | None = None

    # ------------------------------------------------------------------ writing
    def apply_raw_payload(
        self,
        payload: Any,
        source: str = "unknown",
        *,
        allow_empty: bool = False,
    ) -> InventorySnapshot:
        """Normalize ``payload`` and replace the stored inventory with it.

        ``payload`` may be a raw inventory dict, an AlecaFrame ``InventoryJson``
        envelope (``InventoryJson`` as JSON string or dict), or JSON text / UTF-8
        bytes of either.  Raises :class:`InventoryFormatError` (without touching the
        database) when the payload is structurally invalid or contains no recognized
        inventory sections; pass ``allow_empty=True`` to deliberately store an empty
        snapshot.  Writes are atomic; on any error the previous state is kept and the
        cached snapshot is left unchanged.

        Returns the newly stored :class:`InventorySnapshot` (``source`` = ``source``).
        """
        with self._lock:
            snapshot, raw = normalize_payload(payload, source, catalog=self.catalog)
            if not _has_data(snapshot) and not allow_empty:
                raise InventoryFormatError(
                    "inventory payload has no recognized sections (Suits/MiscItems/Recipes/...)"
                )
            now = snapshot.fetched_at if snapshot.fetched_at is not None else int(time.time())

            with self.db.transaction():
                for table in INVENTORY_TABLES:
                    self.db.execute(f"DELETE FROM {table}")

                sections = stack_sections(raw)
                self.db.executemany(
                    "INSERT OR REPLACE INTO inventory_stacks "
                    "(game_ref, item_count, sections, updated_at) VALUES (?, ?, ?, ?)",
                    [
                        (ref, int(count), ",".join(sections.get(ref, [])), now)
                        for ref, count in snapshot.stacks.items()
                    ],
                )
                self.db.executemany(
                    "INSERT OR REPLACE INTO inventory_equipment "
                    "(game_ref, instance_id, section, xp, updated_at) VALUES (?, ?, ?, ?, ?)",
                    [
                        (row.game_ref, row.instance_id, row.section, int(row.xp), now)
                        for row in iter_equipment_rows(raw)
                    ],
                )
                self.db.executemany(
                    "INSERT OR REPLACE INTO inventory_mastery (game_ref, xp, updated_at) VALUES (?, ?, ?)",
                    [(ref, int(xp), now) for ref, xp in snapshot.mastery.items()],
                )
                self.db.executemany(
                    "INSERT OR REPLACE INTO inventory_pending "
                    "(recipe_game_ref, instance_id, completion_ms, updated_at) VALUES (?, ?, ?, ?)",
                    [
                        (row.recipe_game_ref, row.instance_id, row.completion_ms, now)
                        for row in iter_pending_rows(raw)
                    ],
                )
                self.db.executemany(
                    "INSERT OR REPLACE INTO inventory_upgrades "
                    "(game_ref, source, item_count, updated_at) VALUES (?, ?, ?, ?)",
                    [
                        (ref, src, int(count), now)
                        for (ref, src), count in aggregate_upgrades(raw).items()
                    ],
                )
                # 0.3.14: per-level copy counts (UpgradeFingerprint lvl) — arcane rank
                # badge + «По уровню прокачки».  Same snapshot replace as above.
                self.db.executemany(
                    "INSERT OR REPLACE INTO inventory_upgrade_levels "
                    "(game_ref, source, level, item_count, updated_at) VALUES (?, ?, ?, ?, ?)",
                    [
                        (ref, src, int(level), int(count), now)
                        for (ref, src, level), count in aggregate_upgrade_levels(raw).items()
                    ],
                )

                placeholders = ",".join("?" for _ in META_KEYS)
                self.db.execute(
                    f"DELETE FROM inventory_meta WHERE key IN ({placeholders})", tuple(META_KEYS)
                )
                meta_rows: list[tuple[str, str]] = [
                    ("fetched_at", str(now)),
                    ("source", snapshot.source),
                    ("unmapped", str(int(snapshot.unmapped))),
                ]
                if snapshot.last_sync:
                    meta_rows.append(("last_sync", str(snapshot.last_sync)))
                for key in ("credits", "platinum", "ducats", "endo", "mastery_xp", "player_level"):
                    value = getattr(snapshot, key)
                    if value is not None:
                        meta_rows.append((key, str(int(value))))
                if snapshot.avatar_id:
                    meta_rows.append(("avatar_id", str(snapshot.avatar_id)))
                self.db.executemany(
                    "INSERT OR REPLACE INTO inventory_meta (key, value) VALUES (?, ?)", meta_rows
                )

            self._snapshot = snapshot
            self._aggregate = None
            return snapshot

    # ------------------------------------------------------------------ reading
    def load_snapshot(self, *, refresh: bool = False) -> InventorySnapshot:
        """Return the current snapshot, reading it from the database if needed.

        The first call (or ``refresh=True``) rebuilds the snapshot from the
        ``inventory_*`` tables; later calls return the cached object, which is
        replaced by :meth:`apply_raw_payload`.  A snapshot loaded from the database
        has ``source="db"``.  An empty database yields an empty snapshot.
        """
        with self._lock:
            if self._snapshot is not None and not refresh:
                return self._snapshot
            snapshot = self._read_snapshot()
            self._snapshot = snapshot
            self._aggregate = None
            return snapshot

    def replace_snapshot(self, snapshot: InventorySnapshot) -> None:
        """0.6.0: подменить снимок в памяти (режим LedgerX), таблицы БД не трогаем."""
        with self._lock:
            self._snapshot = snapshot
            self._aggregate = None

    def replace_snapshot(self, snapshot: InventorySnapshot) -> None:
        """0.6.0: подменить снимок в памяти (режим LedgerX), таблицы БД не трогаем."""
        with self._lock:
            self._snapshot = snapshot
            self._aggregate = None

    def _read_snapshot(self) -> InventorySnapshot:
        meta: dict[str, str] = {}
        for row in self.db.query("SELECT key, value FROM inventory_meta"):
            if row.get("key") is not None:
                meta[str(row["key"])] = "" if row.get("value") is None else str(row["value"])

        stacks = {
            str(row["game_ref"]): int(row["item_count"] or 0)
            for row in self.db.query("SELECT game_ref, item_count FROM inventory_stacks")
        }
        equipment = {
            str(row["game_ref"]): int(row["n"] or 0)
            for row in self.db.query(
                "SELECT game_ref, COUNT(*) AS n FROM inventory_equipment GROUP BY game_ref"
            )
        }
        mastery = {
            str(row["game_ref"]): int(row["xp"] or 0)
            for row in self.db.query("SELECT game_ref, xp FROM inventory_mastery")
        }
        pending = {
            str(row["recipe_game_ref"]): int(row["completion_ms"] or 0)
            for row in self.db.query("SELECT recipe_game_ref, completion_ms FROM inventory_pending")
        }
        upgrades = {
            str(row["game_ref"]): int(row["n"] or 0)
            for row in self.db.query(
                "SELECT game_ref, SUM(item_count) AS n FROM inventory_upgrades GROUP BY game_ref"
            )
        }

        relic_uids: set[str] = set()
        try:
            relic_uids = self.catalog.relic_uids()
        except Exception:
            relic_uids = set()
        relic_counts = {
            ref: count for ref, count in stacks.items() if ref in relic_uids or is_relic_ref(ref)
        }

        snapshot = InventorySnapshot(
            last_sync=meta.get("last_sync") or None,
            source="db",
            fetched_at=_to_int(meta.get("fetched_at")),
            stacks=stacks,
            equipment=equipment,
            mastery=mastery,
            pending=pending,
            upgrades=upgrades,
            relic_counts=relic_counts,
            credits=_to_int(meta.get("credits")),
            platinum=_to_int(meta.get("platinum")),
            ducats=_to_int(meta.get("ducats")),
            endo=_to_int(meta.get("endo")),
            mastery_xp=_to_int(meta.get("mastery_xp")),
            avatar_id=meta.get("avatar_id") or None,
            player_level=_to_int(meta.get("player_level")),
            unmapped=0,
        )
        try:
            snapshot.unmapped = count_unmapped(snapshot, self.catalog)
        except Exception:
            snapshot.unmapped = _to_int(meta.get("unmapped")) or 0
        return snapshot

    # ------------------------------------------------------------------ marks
    def _resolve_item(self, item_or_id: Any) -> dict[str, Any] | None:
        if isinstance(item_or_id, Mapping):
            return dict(item_or_id)
        if not isinstance(item_or_id, str) or not item_or_id.strip():
            return None
        for getter in ("get_item", "get_item_by_slug", "find_item_by_game_ref"):
            func = getattr(self.catalog, getter, None)
            if func is None:
                continue
            try:
                item = func(item_or_id)
            except Exception:
                item = None
            if item:
                return dict(item)
        return None

    def marks_for_item(self, item_or_id: Any) -> ItemMarks:
        """Inventory marks for a catalog item dict, item id, slug or game ref.

        Unknown identifiers yield an empty ``ItemMarks``.  Uses the cached snapshot
        (loading it from the database on first use).
        """
        with self._lock:
            snapshot = self.load_snapshot()
            if not _has_data(snapshot):
                # No inventory has been captured/imported yet: show no hints rather than
                # claiming that every set is missing all of its parts.
                return ItemMarks()
            if isinstance(item_or_id, str):
                item = self._resolve_item(item_or_id)
                if item is None:
                    return ItemMarks()
            else:
                item = item_or_id
            return compute_marks(item, snapshot, self.catalog)

    def summary(self) -> dict[str, Any]:
        """Small JSON-serializable status dict for the UI / logs (no PII).

        Keys: ``loaded``, ``source``, ``last_sync``, ``fetched_at``, ``credits``,
        ``platinum``, ``ducats``; inventory counts ``stacks`` (refs), ``equipment``
        (instances), ``mastery`` (refs), ``pending`` (refs), ``upgrades``
        (instances), ``relic_kinds``, ``relic_count``, ``unmapped``; and ``rewards``
        - :func:`aggregate_marks` over the 618 reward items (``owned``,
        ``in_foundry``, ``set_complete``, ``set_incomplete``, ``set_almost``,
        ``no_set``, ``mastered``).
        """
        with self._lock:
            snapshot = self.load_snapshot()
            loaded = _has_data(snapshot)
            if self._aggregate is None:
                self._aggregate = aggregate_marks(snapshot, self.catalog) if loaded else dict(_EMPTY_AGGREGATE)
            return {
                "loaded": loaded,
                "source": snapshot.source,
                "last_sync": snapshot.last_sync,
                "fetched_at": snapshot.fetched_at,
                "credits": snapshot.credits,
                "platinum": snapshot.platinum,
                "ducats": snapshot.ducats,
                "endo": snapshot.endo,
                "mastery_xp": snapshot.mastery_xp,
                "avatar_id": snapshot.avatar_id,
                "player_level": snapshot.player_level,
                "stacks": len(snapshot.stacks),
                "equipment": sum(int(v) for v in snapshot.equipment.values()),
                "mastery": len(snapshot.mastery),
                "pending": len(snapshot.pending),
                "upgrades": sum(int(v) for v in snapshot.upgrades.values()),
                "relic_kinds": len(snapshot.relic_counts),
                "relic_count": sum(int(v) for v in snapshot.relic_counts.values()),
                "unmapped": int(snapshot.unmapped),
                "rewards": dict(self._aggregate),
            }
