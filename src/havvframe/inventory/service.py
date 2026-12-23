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
``inventory_pending`` / ``inventory_pending_counts`` / ``inventory_upgrades`` tables
and the inventory keys of ``inventory_meta`` are rewritten atomically;
``price_cache`` and ``price_history`` are never touched.  Reading back
(:meth:`load_snapshot`) rebuilds the same
:class:`InventorySnapshot` from the database, so the app can show marks instantly at
startup before a fresh payload arrives.

Thread-safety: all public methods are guarded by an ``RLock`` because the watcher
thread calls :meth:`apply_raw_payload` while the UI thread calls
:meth:`marks_for_item` / :meth:`summary`.  Returned snapshots are cached and shared -
treat them as read-only.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from typing import Any, Callable, Mapping

from ..core.catalog import Catalog
from ..core.db import INVENTORY_TABLES, Database
from ..core.models import EquipmentInstance, InventorySnapshot, ItemMarks, PendingOrder
from .marks import aggregate_marks, compute_marks
from .normalizer import (
    InventoryFormatError,
    aggregate_upgrade_levels,
    aggregate_upgrades,
    count_unmapped,
    is_relic_ref,
    iter_equipment_rows,
    iter_pending_rows,
    missing_inventory_sections,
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


def _instance_xp(value: Any) -> int:
    """Archived per-instance XP: a non-negative int64, otherwise 0."""
    try:
        xp = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return xp if 0 <= xp <= 2**63 - 1 else 0


def _has_inventory_data(snapshot: InventorySnapshot) -> bool:
    """Inventory sections with at least one known row (not currencies)."""
    return bool(
        snapshot.stacks
        or snapshot.equipment
        or snapshot.mastery
        or snapshot.pending
        or snapshot.upgrades
        or snapshot.relic_counts
    )


def _has_data(snapshot: InventorySnapshot) -> bool:
    """Anything worth showing: an inventory row or a known (live) platinum balance."""
    return bool(_has_inventory_data(snapshot) or snapshot.platinum is not None)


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
        #: 0.6.0: alternate live read model (LedgerX).  When set, load_snapshot /
        #: summary / marks_for_item read through it instead of the ``inventory_*``
        #: archive, so switching the source never rewrites the AlecaFrame archive.
        self._live_view: Callable[[], InventorySnapshot] | None = None

    # ------------------------------------------------------------------ writing
    def apply_raw_payload(
        self,
        payload: Any,
        source: str = "unknown",
        *,
        allow_empty: bool = False,
        complete: bool | None = None,
    ) -> InventorySnapshot:
        """Normalize ``payload`` and replace the stored inventory with it.

        ``payload`` may be a raw inventory dict, an AlecaFrame ``InventoryJson``
        envelope (``InventoryJson`` as JSON string or dict), or JSON text / UTF-8
        bytes of either.  Raises :class:`InventoryFormatError` (without touching the
        database) when the payload is structurally invalid or contains no recognized
        inventory sections; pass ``allow_empty=True`` to deliberately store an empty
        snapshot.  Writes are atomic; on any error the previous state is kept and the
        cached snapshot is left unchanged.

        A payload is *partial* when it lacks any canonical inventory section (see
        :func:`missing_inventory_sections`) and is rejected instead of silently
        wiping the sections it does not mention.  Pass ``complete=True`` to assert
        that a small payload is a full snapshot anyway; an empty inventory must be a
        complete payload (all canonical keys present) or an explicit ``allow_empty``.

        Returns the newly stored :class:`InventorySnapshot` (``source`` = ``source``).
        """
        with self._lock:
            snapshot, raw = normalize_payload(
                payload, source, catalog=self.catalog, complete=complete
            )
            if complete is None and allow_empty and not _has_inventory_data(snapshot):
                # allow_empty is an explicit statement that the inventory really is empty.
                snapshot.complete = True
            if not snapshot.complete:
                missing = missing_inventory_sections(raw)
                shown = ", ".join(missing[:5]) + ("..." if len(missing) > 5 else "")
                raise InventoryFormatError(
                    "inventory payload is incomplete (missing sections: "
                    f"{shown}); a partial snapshot cannot replace stored inventory"
                )
            if (
                not _has_inventory_data(snapshot)
                and not allow_empty
                and missing_inventory_sections(raw)
            ):
                # An explicit complete=True does not turn a payload with no recognized
                # sections into an empty replace; only the canonical full shape (all
                # section keys present, even when empty) or allow_empty may do that.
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
                # Foundry multiplicity: the raw PendingRecipes list may contain several
                # rows for one blueprint; inventory_pending keeps one row per recipe ref
                # (legacy PK), so the counts live in their own table.
                self.db.executemany(
                    "INSERT OR REPLACE INTO inventory_pending_counts "
                    "(recipe_game_ref, item_count, updated_at) VALUES (?, ?, ?)",
                    [
                        (ref, int(count), now)
                        for ref, count in snapshot.pending_counts.items()
                        if int(count) > 0
                    ],
                )
                # Per-order foundry rows (job id/ItemId/completion): the legacy
                # inventory_pending table keeps one row per blueprint and loses the
                # multiplicity, so the full per-order list lives here.
                self.db.executemany(
                    "INSERT OR REPLACE INTO inventory_pending_orders "
                    "(job_id, recipe_game_ref, item_id, item_id_known, completion_ms, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (
                            row.job_id,
                            row.blueprint_ref,
                            row.item_id or "",
                            1 if row.item_id_known else 0,
                            int(row.completion_ms),
                            now,
                        )
                        for row in (snapshot.pending_orders or ())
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

            # A live view (LedgerX) is the source of truth while it is installed: do
            # not let a direct archive write become the next load_snapshot() answer.
            self._snapshot = None if self._live_view is not None else snapshot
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
            if self._live_view is not None:
                if self._snapshot is None or refresh:
                    self._snapshot = self._live_view()
                    self._aggregate = None
                return self._snapshot
            if self._snapshot is not None and not refresh:
                return self._snapshot
            snapshot = self._read_snapshot()
            self._snapshot = snapshot
            self._aggregate = None
            return snapshot

    def set_live_view(self, provider: Callable[[], InventorySnapshot] | None) -> None:
        """0.6.0: читать снимок из живого read-model (LedgerX) вместо ``inventory_*``.

        ``provider`` returns a fresh :class:`InventorySnapshot`; ``None`` restores the
        normal AlecaFrame/import archive path.  Only in-memory routing changes — the
        archive tables are never written.  ``refresh=True`` (or
        :meth:`replace_snapshot`) invalidates the cached view after a LedgerX mutation.
        """
        with self._lock:
            self._live_view = provider
            self._snapshot = None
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
        try:
            pending_counts = {
                str(row["recipe_game_ref"]): int(row["n"] or 0)
                for row in self.db.query(
                    "SELECT recipe_game_ref, SUM(item_count) AS n FROM inventory_pending_counts "
                    "GROUP BY recipe_game_ref"
                )
                if int(row["n"] or 0) > 0
            }
        except Exception:  # noqa: BLE001 - an old DB may predate the multiplicity table
            pending_counts = {}
        if pending and not pending_counts:
            # DB written before the multiplicity table existed (or an old pending-only
            # snapshot): raw pending rows still reserve one copy each.  Duplicates that
            # the old one-row-per-ref table already collapsed cannot be recovered here;
            # the next apply_raw_payload stores the full counts again.
            pending_counts = {ref: 1 for ref in pending}
        upgrades = {
            str(row["game_ref"]): int(row["n"] or 0)
            for row in self.db.query(
                "SELECT game_ref, SUM(item_count) AS n FROM inventory_upgrades GROUP BY game_ref"
            )
        }
        # 0.9.x: exact rank breakdown from the archive table (UpgradeFingerprint lvl).
        # An old DB without the table, or a ref without level rows, stays unknown;
        # never fall back to rank 0 for an aggregate-only archive.
        levels_by_ref: dict[str, dict[int, int]] = {}
        try:
            for row in self.db.query(
                "SELECT game_ref, level, SUM(item_count) AS n FROM inventory_upgrade_levels "
                "GROUP BY game_ref, level"
            ):
                ref = str(row["game_ref"] or "")
                if not ref:
                    continue
                try:
                    lvl = int(row["level"])
                    cnt = int(row["n"] or 0)
                except (TypeError, ValueError):
                    continue
                if cnt <= 0:
                    continue
                by_level = levels_by_ref.setdefault(ref, {})
                by_level[lvl] = by_level.get(lvl, 0) + cnt
        except Exception:  # noqa: BLE001 - an old DB may predate the level table
            levels_by_ref = {}
        upgrade_levels = {
            ref: dist
            for ref, dist in levels_by_ref.items()
            if int(upgrades.get(ref, 0) or 0) > 0
            and sum(dist.values()) == int(upgrades.get(ref, 0) or 0)
        }

        relic_uids: set[str] = set()
        try:
            relic_uids = self.catalog.relic_uids()
        except Exception:
            relic_uids = set()
        relic_counts = {
            ref: count for ref, count in stacks.items() if ref in relic_uids or is_relic_ref(ref)
        }

        # Per-order foundry rows from the archive table (the legacy inventory_pending
        # table loses multiplicity and cannot reproduce per-order completion times).
        try:
            pending_orders = tuple(
                PendingOrder(
                    blueprint_ref=str(row["recipe_game_ref"]),
                    job_id=str(row["job_id"]),
                    completion_ms=_to_int(row["completion_ms"]) or 0,
                    item_id=str(row["item_id"] or ""),
                    item_id_known=bool(row["item_id_known"]),
                )
                for row in self.db.query(
                    "SELECT recipe_game_ref, job_id, item_id, item_id_known, completion_ms "
                    "FROM inventory_pending_orders ORDER BY recipe_game_ref, job_id"
                )
            )
        except sqlite3.OperationalError as exc:
            # Only an old DB without the per-order table is tolerated; real DB
            # failures (locked/corrupt/I/O) must propagate instead of becoming [].
            if "no such table" not in str(exc).lower():
                raise
            pending_orders = ()
        # Per-instance equipment rows: the archive already stores one row per
        # (game_ref, instance_id) with its section and XP.
        equipment_instances = tuple(
            EquipmentInstance(
                game_ref=str(row["game_ref"]),
                instance_id=str(row["instance_id"]),
                section=str(row["section"] or ""),
                xp=_instance_xp(row["xp"]),
            )
            for row in self.db.query(
                "SELECT game_ref, instance_id, section, xp FROM inventory_equipment "
                "ORDER BY game_ref, instance_id"
            )
        )

        snapshot = InventorySnapshot(
            last_sync=meta.get("last_sync") or None,
            source="db",
            fetched_at=_to_int(meta.get("fetched_at")),
            stacks=stacks,
            equipment=equipment,
            mastery=mastery,
            pending=pending,
            pending_counts=pending_counts,
            upgrades=upgrades,
            upgrade_levels=upgrade_levels,
            relic_counts=relic_counts,
            credits=_to_int(meta.get("credits")),
            platinum=_to_int(meta.get("platinum")),
            ducats=_to_int(meta.get("ducats")),
            endo=_to_int(meta.get("endo")),
            mastery_xp=_to_int(meta.get("mastery_xp")),
            avatar_id=meta.get("avatar_id") or None,
            player_level=_to_int(meta.get("player_level")),
            unmapped=0,
            pending_orders=pending_orders,
            equipment_instances=equipment_instances,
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
            if not _has_inventory_data(snapshot):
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
            has_inventory = _has_inventory_data(snapshot)
            if self._aggregate is None:
                self._aggregate = (
                    aggregate_marks(snapshot, self.catalog)
                    if has_inventory
                    else dict(_EMPTY_AGGREGATE)
                )
            return {
                "loaded": loaded,
                "source": snapshot.source,
                "last_sync": snapshot.last_sync,
                "fetched_at": snapshot.fetched_at,
                "credits": snapshot.credits,
                "platinum": snapshot.platinum,
                # 0.9.x: live-wallet metadata (platinum only; the other scalars
                # below stay the last snapshot and are stamped by scalars_as_of).
                "platinum_as_of": snapshot.platinum_as_of,
                "platinum_source": snapshot.platinum_source,
                "platinum_confidence": snapshot.platinum_confidence,
                "wallet_conflict": bool(snapshot.wallet_conflict),
                "scalars_as_of": snapshot.scalars_as_of,
                "scalars_v1": {
                    str(k): dict(v) for k, v in (snapshot.scalars_v1 or {}).items()
                },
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
