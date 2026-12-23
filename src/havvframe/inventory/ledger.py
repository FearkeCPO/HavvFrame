"""0.6.0 LedgerX — собственный учёт инвентаря HavvFrame.

Ядро (коллектор) держит:
* **состояние** — последний известный снимок инвентаря (стаки, снаряжение, апгрейды,
  мастерство, кузница) + скалярные поля (кредиты/платина/эндо/MR...);
* **журнал событий** — каждое изменение количества с причиной и источником
  (``reward`` из EE.log, ``snapshot`` — сверка снимка, позже крафт/продажи/трейды);
* **снимки** — отметки, когда и от какого источника пришёл последний полный снимок.

Идея: если AlecaFrame сломается/исчезнет — приложение переключается на LedgerX и
продолжает работать на последнем снимке + событиях из EE.log.  Пока AlecaFrame жива,
LedgerX всё равно собирает данные в фоне (shadow ledger), чтобы переключение было
мгновенным.

Класс работает поверх того же :class:`havvframe.core.db.Database` (отдельные таблицы
``ledger_*``), поэтому ничего не ломает в существующих ``inventory_*`` таблицах.
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from ..core.models import EquipmentInstance, InventorySnapshot, PendingOrder

__all__ = [
    "InventoryLedger",
    "COUNT_SECTIONS",
    "ALL_SECTIONS",
    "flatten_snapshot",
    "LedgerError",
    "StaleSnapshotError",
    "IncompleteSnapshotError",
    "TypedOperationError",
    "TypedOperationValidationError",
    "TYPED_OPERATION_KINDS",
    "StackReconcileError",
    "StackReconcileConflict",
    "StackReconcileValidationError",
    "STACK_RECONCILE_META_KEY",
    "STACK_RECONCILE_MAX_QTY",
    "UpgradeReconcileError",
    "UpgradeReconcileConflict",
    "UpgradeReconcileValidationError",
    "UPGRADE_RECONCILE_META_KEY",
    "UPGRADE_RECONCILE_MAX_QTY",
    "EquipReconcileError",
    "EquipReconcileConflict",
    "EquipReconcileValidationError",
    "EQUIP_RECONCILE_META_KEY",
    "EQUIP_RECONCILE_MAX_QTY",
    "ProfileReconcileError",
    "ProfileReconcileConflict",
    "ProfileReconcileValidationError",
    "PROFILE_RECONCILE_META_KEY",
    "PROFILE_RECONCILE_SOURCE",
    "PROFILE_RECONCILE_SCOPE",
    "PROFILE_RECONCILE_FIELDS",
    "PROFILE_RECONCILE_MAX",
    "SCALARS_META_KEY",
    "FoundryReconcileError",
    "FoundryReconcileConflict",
    "FoundryReconcileValidationError",
    "FOUNDRY_RECONCILE_META_KEY",
    "FOUNDRY_RECONCILE_SOURCE",
    "FOUNDRY_RECONCILE_SCOPE",
    "FOUNDRY_RECONCILE_MAX_COUNT",
    "FOUNDRY_RECONCILE_MAX_COMPLETION_MS",
    "FoundryJobError",
    "FoundryJobValidationError",
    "FOUNDRY_JOB_SOURCE",
    "EquipmentInstanceError",
    "EquipmentInstanceValidationError",
    "LedgerRetentionError",
    "RETENTION_META_KEY",
    "RETENTION_MIN_AGE_SECONDS",
    "RETENTION_DEFAULT_DAYS",
    "RETENTION_MAX_DAYS",
    "retention_cutoff",
]

#: Секции-«количества» (участвуют в сверке diff и в статистике).
COUNT_SECTIONS: tuple[str, ...] = ("stack", "equip", "upgrade")
#: Все секции состояния (mastery = XP, pending = completion_ms, pending_count =
#: число строк PendingRecipes на реф — тоже значения, но не «количества» для сверки).
ALL_SECTIONS: tuple[str, ...] = (
    "stack", "equip", "upgrade", "mastery", "pending", "pending_count"
)

_SCALARS = ("credits", "platinum", "ducats", "endo", "mastery_xp", "player_level", "avatar_id")

#: ledger_meta key of the live platinum wallet.  The record keeps the last snapshot
#: anchor plus unconfirmed ledger_plat deltas (id/delta/ts/source) and the last
#: reconciliation conflict; live platinum = anchor.amount + sum(pending deltas).
WALLET_META_KEY = "wallet_v1"
WALLET_VERSION = 1

#: Stage 8: the manual stack reconciliation confirmation.  Only ``scope="stack"``:
#: mods, equipment, foundry and currencies are explicitly NOT covered by it.
STACK_RECONCILE_META_KEY = "stack_reconcile_v1"
STACK_RECONCILE_SOURCE = "manual_reconcile"
#: Upper bound accepted for a target quantity (QSpinBox's 32-bit int maximum).
#: A ref whose current stack is even larger may keep/reduce that existing value:
#: the effective per-ref ceiling is ``max(STACK_RECONCILE_MAX_QTY, expected[ref])``,
#: so an existing quantity is never silently clamped to a smaller limit.
STACK_RECONCILE_MAX_QTY = 2_147_483_647

#: Stage 9: the manual upgrade/ranks reconciliation confirmation.  Only
#: ``scope="upgrade_ranks"``: stacks, equipment, foundry and currencies are NOT
#: covered by it (the stack confirmation keeps its own key and never overlaps).
UPGRADE_RECONCILE_META_KEY = "upgrade_reconcile_v1"
UPGRADE_RECONCILE_SOURCE = "manual_reconcile"
#: Upper bound for one target rank bucket / total (same agreed 32-bit ceiling).
UPGRADE_RECONCILE_MAX_QTY = 2_147_483_647
#: Stage 10: the manual equipment (built-instance counts) reconciliation
#: confirmation.  Only ``scope="equip"``: stacks, upgrade ranks, foundry,
#: currencies, instance ids and XP are NOT covered by it.
EQUIP_RECONCILE_META_KEY = "equip_reconcile_v1"
EQUIP_RECONCILE_SOURCE = "manual_reconcile"
#: Upper bound accepted for one equipment target count (32-bit int maximum).
EQUIP_RECONCILE_MAX_QTY = 2_147_483_647
#: Monotonic book epoch (own table, never mixed into ``ledger_meta`` snapshots or
#: the stack confirmation).  Every successful state/rank/snapshot/event write bumps
#: it in the same transaction, so the upgrade token also sees event-less snapshot
#: changes (unknown→known same-total, a snapshot that rewrote identical values...).
_REVISION_TABLE = "ledger_revision"

#: Stage 11: manual reconciliation of the profile numeric fields.  Only these
#: five fields are in scope; ``mastery_xp`` (an estimate, not shown in game),
#: avatar, loadout, foundry and inventory are explicitly outside it.
PROFILE_RECONCILE_FIELDS: tuple[str, ...] = (
    "platinum", "credits", "ducats", "endo", "player_level"
)
#: The four non-platinum numeric scalars whose per-field provenance lives in
#: ``ledger_meta["scalars_v1"]`` (platinum provenance comes from the wallet).
PROFILE_RECONCILE_SCALARS: tuple[str, ...] = ("credits", "ducats", "endo", "player_level")
#: All non-platinum scalars that get a per-field provenance entry on a snapshot.
SNAPSHOT_SCALARS: tuple[str, ...] = ("credits", "ducats", "endo", "mastery_xp", "player_level")
SCALARS_META_KEY = "scalars_v1"
PROFILE_RECONCILE_META_KEY = "profile_reconcile_v1"
PROFILE_RECONCILE_SOURCE = "manual_reconcile"
PROFILE_RECONCILE_SCOPE = "profile_numeric"
#: SQLite signed 64-bit maximum: credits may legitimately exceed 2**31.
PROFILE_RECONCILE_MAX = 2**63 - 1
#: Sentinel: provenance is a REQUIRED part of the reconcile contract.  A caller
#: that omits it gets a domain validation error, never a provenance-less commit.
_PROVENANCE_REQUIRED = object()

#: Stage 12: manual reconciliation of the foundry pending section.  Only the
#: aggregated per-blueprint orders are in scope: LedgerX stores no job ids and no
#: ItemIds, so ingredients/results/equipment/ranks/currencies are NOT covered.
FOUNDRY_RECONCILE_META_KEY = "foundry_reconcile_v1"
FOUNDRY_RECONCILE_SOURCE = "manual_reconcile"
FOUNDRY_RECONCILE_SCOPE = "foundry_pending"
FOUNDRY_RECONCILE_MAX_COUNT = 2_147_483_647
FOUNDRY_RECONCILE_MAX_COMPLETION_MS = 2**63 - 1

#: Source recorded on the craft_claim event produced by a manual per-order claim.
FOUNDRY_JOB_SOURCE = "foundry_job"
#: SQLite signed 64-bit maximum accepted for XP and completion timestamps.
LEDGER_MAX_INT = 2**63 - 1

#: Kind of every row in ``ledger_operations`` (see :meth:`InventoryLedger.record_operation`).
TYPED_OPERATION_KINDS: tuple[str, ...] = (
    "purchase", "trade", "npc", "ducats", "fusion", "dissolve"
)
_TYPED_ITEM_SECTIONS = frozenset({"stack", "equip", "upgrade"})
_TYPED_SCALARS = ("credits", "ducats", "endo")

#: Stage 13: manual history retention.  It is strictly explicit (no timer, no
#: background job): the user chooses a period, a full DB backup is written first
#: and only then the safe history rows are deleted in one transaction with the
#: book epoch bump.  The last operation is recorded in ``ledger_meta`` only.
RETENTION_META_KEY = "last_retention_v1"
#: A cutoff closer than one day to "now" is refused (protects fresh data).
RETENTION_MIN_AGE_SECONDS = 86400.0
#: Default dialog period: a full quarter of report history stays available.
RETENTION_DEFAULT_DAYS = 90
#: Dialog/API upper bound (ten years); ``days`` must be a plain integer >= 1.
RETENTION_MAX_DAYS = 3650

#: Stage 15: WFM evidence retention.  Mirrors ``wf_order_store`` (kept local so
#: the inventory package does not import the network-facing market package):
#: tombstone sources settle an order forever and are never deleted; ordinary
#: non-tombstone sources may be dropped only for an EMPTY old gone row.
_WF_TOMBSTONE_SOURCES = frozenset({"own_delete", "own_sold", "confirmed_sale"})
_WF_NON_TOMBSTONE_SOURCES = frozenset(
    {"poll", "seed", "pending_reseed", "own_update", "rejected"}
)
_WF_OBSERVATION_COLUMNS = (
    "id", "account", "order_id", "state", "confirmed_at", "last_checked", "order_json",
)
_WF_SEEN_COLUMNS = ("account", "order_id", "baseline_qty", "state", "last_seen", "source")
_WF_PENDING_COLUMNS = ("account", "order_id", "state")


def _wallet_entry(raw: Any) -> Optional[dict[str, Any]]:
    """Strictly normalize one pending ledger_plat delta; None means an invalid entry."""
    if not isinstance(raw, Mapping):
        return None
    delta = raw.get("delta")
    if isinstance(delta, bool) or not isinstance(delta, int):
        return None
    entry: dict[str, Any] = {"delta": delta}
    if raw.get("id") is not None:
        value = raw.get("id")
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        entry["id"] = value
    if raw.get("ts") is not None:
        value = raw.get("ts")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        entry["ts"] = float(value)
    for key in ("source", "category", "item"):
        if raw.get(key) is not None:
            value = raw.get(key)
            if not isinstance(value, str):
                return None
            entry[key] = value
    return entry


def _wallet_raw_text(raw: Any) -> str:
    """Bounded text of an unreadable wallet record kept inside its conflict entry."""
    try:
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(raw)
    return text[:4000]


def _ledger_stored_int(value: Any) -> tuple[int, bool]:
    """Best-effort read of one stored integer: ``(value, broken)``.

    SQLite's dynamic typing lets a REAL land in an INTEGER column.  A non-finite
    REAL (``inf``/``-inf``/``nan``) raises ``OverflowError``/``ValueError`` on
    ``int()`` and would otherwise make a whole state/token read fail because of
    one damaged row.  Non-finite/non-numeric values are reported as ``(0, True)``
    so the caller can still show the row and let the user repair or delete it;
    finite values are returned unchanged (never clamped).
    """
    if value is None:
        return 0, False
    if isinstance(value, bool):
        return int(value), False
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return 0, True
        try:
            return int(value), False
        except (OverflowError, ValueError):
            return 0, True
    try:
        return int(value), False
    except (OverflowError, ValueError, TypeError):
        return 0, True


class _LedgerConnection:
    """Minimal sqlite3 adapter for a PRIVATE ledger connection.

    Used by manual history retention so the shared :class:`Database` connection
    and its RLock are not held while a large preview scan or DELETE transaction
    runs.  It provides the same ``query``/``query_one``/``execute`` surface the
    retention helpers need (``execute`` returns ``cursor.rowcount``).
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def query(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        cursor = self._conn.execute(sql, params)
        try:
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def query_one(self, sql: str, params: Any = ()) -> Optional[dict[str, Any]]:
        cursor = self._conn.execute(sql, params)
        try:
            row = cursor.fetchone()
            return dict(row) if row is not None else None
        finally:
            cursor.close()

    def execute(self, sql: str, params: Any = ()) -> int:
        cursor = self._conn.execute(sql, params)
        try:
            return int(cursor.rowcount)
        finally:
            cursor.close()

    def close(self) -> None:
        self._conn.close()


def _platinum_period_starts(ts_now: float) -> tuple[Any, float, float, float]:
    """Local (date, day_start, week_start, month_start) used by the report and goals."""
    import datetime as _dt

    loc = time.localtime(ts_now)
    d = _dt.date(loc.tm_year, loc.tm_mon, loc.tm_mday)
    try:
        day_start = time.mktime((d.year, d.month, d.day, 0, 0, 0, 0, 0, -1))
        wk = d - _dt.timedelta(days=d.weekday())
        week_start = time.mktime((wk.year, wk.month, wk.day, 0, 0, 0, 0, 0, -1))
        month_start = time.mktime((loc.tm_year, loc.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    except Exception:  # noqa: BLE001
        day_start = ts_now - (ts_now % 86400)
        week_start = day_start - 6 * 86400
        month_start = day_start
    return d, day_start, week_start, month_start


class LedgerError(RuntimeError):
    """LedgerX refused a write to keep state/events/platinum consistent.

    Messages are domain-level only (never payload contents) and safe to display.
    """


class StaleSnapshotError(LedgerError):
    """The snapshot is older than the last applied one; the book was left unchanged."""


class IncompleteSnapshotError(LedgerError):
    """A partial snapshot cannot replace a non-empty book; the book was left unchanged."""


class TypedOperationError(LedgerError):
    """A typed ledger operation was refused; the book was left unchanged."""


class TypedOperationValidationError(TypedOperationError):
    """Typed operation kind, lines, currencies or balances are invalid; nothing was written."""


class StackReconcileError(LedgerError):
    """A manual stack reconciliation was refused; the book was left unchanged."""


class StackReconcileConflict(StackReconcileError):
    """Stack rows, stack events or the confirm revision changed after the token was read."""


class StackReconcileValidationError(StackReconcileError):
    """A token/target quantity is not a valid non-negative integer."""


class UpgradeReconcileError(LedgerError):
    """A manual upgrade/ranks reconciliation was refused; the book is unchanged."""


class UpgradeReconcileConflict(UpgradeReconcileError):
    """Upgrade totals/ranks, any journal row or the book epoch changed after the token."""


class UpgradeReconcileValidationError(UpgradeReconcileError):
    """A token/target total, rank distribution or catalog rank cap is invalid."""


class EquipReconcileError(LedgerError):
    """A manual equipment reconciliation was refused; the book is unchanged."""


class EquipReconcileConflict(EquipReconcileError):
    """Equip rows, any journal row or the book epoch changed after the token."""


class EquipReconcileValidationError(EquipReconcileError):
    """A token/target equipment count is not a valid non-negative integer."""


class ProfileReconcileError(LedgerError):
    """A manual profile/currency reconciliation was refused; the book is unchanged."""


class ProfileReconcileConflict(ProfileReconcileError):
    """Profile values, the journal high-water mark or the book epoch changed."""


class ProfileReconcileValidationError(ProfileReconcileError):
    """A profile target/provenance value is not a valid allowed field value."""


class FoundryReconcileError(LedgerError):
    """A manual foundry/pending reconciliation was refused; the book is unchanged."""


class FoundryReconcileConflict(FoundryReconcileError):
    """Foundry rows, the journal high-water mark or the book epoch changed."""


class FoundryReconcileValidationError(FoundryReconcileError):
    """A token row or a target count/completion is not a valid value."""


class FoundryJobError(LedgerError):
    """A per-order foundry job operation was refused; the book is unchanged."""


class FoundryJobValidationError(FoundryJobError):
    """A job id/completion, recipe/product or foundry aggregate is invalid."""


class EquipmentInstanceError(LedgerError):
    """A per-instance equipment XP change was refused; the book is unchanged."""


class EquipmentInstanceValidationError(EquipmentInstanceError):
    """An instance key or XP value is invalid."""


class LedgerRetentionError(LedgerError):
    """A manual history retention cutoff/request was refused; the book is unchanged."""


def retention_cutoff(days: Any, now: Optional[float] = None) -> float:
    """Absolute epoch-seconds cutoff for ``days`` days of history retention.

    ``days`` must be a plain non-bool integer in ``1..RETENTION_MAX_DAYS``:
    zero, negative/fractional values and bools are rejected (never «delete all
    old enough / accidentally everything»).  The returned cutoff is
    ``now - days * 86400``, with ``now`` defaulting to the wall clock.
    """
    if isinstance(days, bool) or not isinstance(days, int):
        raise LedgerRetentionError("days: нужно целое число дней (1…%d)" % RETENTION_MAX_DAYS)
    if days < 1 or days > RETENTION_MAX_DAYS:
        raise LedgerRetentionError(
            "days: допустимо от 1 до %d дней" % RETENTION_MAX_DAYS
        )
    current = float(time.time() if now is None else now)
    return current - float(days) * 86400.0


def flatten_snapshot(snapshot: InventorySnapshot) -> dict[str, dict[str, int]]:
    """InventorySnapshot -> {section: {ref: value}} для ledger_state."""
    return {
        "stack": {str(k): int(v) for k, v in (snapshot.stacks or {}).items()},
        "equip": {str(k): int(v) for k, v in (snapshot.equipment or {}).items()},
        "upgrade": {str(k): int(v) for k, v in (snapshot.upgrades or {}).items()},
        "mastery": {str(k): int(v) for k, v in (snapshot.mastery or {}).items()},
        "pending": {str(k): int(v) for k, v in (snapshot.pending or {}).items()},
        "pending_count": {
            str(k): int(v) for k, v in (snapshot.pending_counts or {}).items()
        },
    }


def _snapshot_upgrade_levels(
    snapshot: InventorySnapshot, upgrade_totals: Mapping[str, int]
) -> dict[str, dict[int, int]]:
    """Exact rank distributions from the snapshot that agree with its aggregate.

    ``upgrade_levels is None`` (old snapshots), a missing ref, or a distribution
    whose sum differs from ``upgrades[ref]`` is unknown — never denormalized to
    rank 0.  RawUpgrades rows are already level 0 (normalizer's rule).
    """
    raw = getattr(snapshot, "upgrade_levels", None)
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, dict[int, int]] = {}
    for ref, dist in raw.items():
        ref = str(ref)
        total = int(upgrade_totals.get(ref, 0) or 0)
        if total <= 0 or not isinstance(dist, Mapping):
            continue
        clean: dict[int, int] = {}
        for rank, qty in dist.items():
            if isinstance(rank, bool) or isinstance(qty, bool):
                continue
            try:
                r = int(rank)
                q = int(qty)
            except (TypeError, ValueError):
                continue
            if r < 0 or q <= 0:
                continue
            clean[r] = clean.get(r, 0) + q
        if clean and sum(clean.values()) == total:
            out[ref] = clean
    return out


def _plan_upgrade_ranks(
    old_upgrade: Mapping[str, int],
    new_upgrade: Mapping[str, int],
    old_ranks: Mapping[str, Mapping[int, int]],
    new_levels: Mapping[str, Mapping[int, int]],
) -> tuple[dict[str, dict[int, int]], dict[str, list[tuple[int, int, str, int, str]]]]:
    """Resolve per-rank state/events for one snapshot diff.

    Returns ``(final_ranks, rank_events)``:

    * ``final_ranks`` — the exact distributions to persist after this snapshot
      (a ref not present is unknown).  Unknown→known with the same total only
      learns the breakdown (no events).  Known→unknown with the same total keeps
      the known breakdown.  A total change with an unknown side (or a distribution
      that disagrees with its aggregate) invalidates the breakdown.
    * ``rank_events`` — ``{ref: [(rank, delta, reason, resolved, detail), ...]}``
      emitted when BOTH sides have exact distributions:
        - same total, different distribution → ``rank_change``, resolved=1
          (a visible rebalance, e.g. upgrade 0→5, never an unexplained deficit);
        - total changed → per-rank ``drop`` (+) / ``snapshot`` unresolved (−),
          which sum to the aggregate delta (the aggregate event is then skipped).
    """
    final: dict[str, dict[int, int]] = {}
    events: dict[str, list[tuple[int, int, str, int, str]]] = {}
    for ref in sorted(set(old_upgrade) | set(new_upgrade)):
        old_total = int(old_upgrade.get(ref, 0) or 0)
        new_total = int(new_upgrade.get(ref, 0) or 0)
        old_dist = old_ranks.get(ref)
        if old_dist and sum(old_dist.values()) != old_total:
            old_dist = None
        new_dist = new_levels.get(ref) if new_total > 0 else None
        if new_dist and sum(new_dist.values()) != new_total:
            new_dist = None
        delta_total = new_total - old_total
        if old_dist and new_dist:
            if old_dist == new_dist:
                if new_total > 0:
                    final[ref] = dict(new_dist)
                continue
            if delta_total == 0:
                for rank in sorted(set(old_dist) | set(new_dist)):
                    dd = int(new_dist.get(rank, 0)) - int(old_dist.get(rank, 0))
                    if dd:
                        events.setdefault(ref, []).append(
                            (rank, dd, "rank_change", 1, "перераспределение рангов")
                        )
            else:
                for rank in sorted(set(old_dist) | set(new_dist)):
                    dd = int(new_dist.get(rank, 0)) - int(old_dist.get(rank, 0))
                    if dd > 0:
                        events.setdefault(ref, []).append(
                            (rank, dd, "drop", 1, "приход (лут/награда)")
                        )
                    elif dd < 0:
                        events.setdefault(ref, []).append(
                            (rank, dd, "snapshot", 0, "сверка снимка")
                        )
            final[ref] = dict(new_dist)
        elif new_dist is not None:
            # Unknown→known: learn silently when the total matched (no event because
            # the aggregate diff is 0); a total change stays a rank-less event.
            final[ref] = dict(new_dist)
        elif old_dist and delta_total == 0:
            final[ref] = dict(old_dist)
        # else: the new breakdown is unknown and the total changed (or both sides
        # are unknown) → leave the ref out: its rank rows are invalidated.
    return final, events


def _typed_int(value: Any, label: str) -> int:
    """Typed-operation currency: a plain (non-bool) signed int, never a float/str."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypedOperationValidationError(f"{label}: ожидается целое число")
    return int(value)


def _normalize_typed_lines(lines: Any, label: str) -> list[dict[str, Any]]:
    """Validate item lines of a typed operation and return normalized mappings.

    ``section`` is one of stack/equip/upgrade (mastery is read-only), ``ref`` is a
    non-empty string, ``qty`` a non-bool int > 0 and ``rank`` only exists for
    upgrade lines (non-bool int >= 0 or None).  Any other shape is a domain error.
    """
    if lines is None:
        return []
    if isinstance(lines, (str, bytes, Mapping)):
        raise TypedOperationValidationError(f"{label}: ожидается список строк операции")
    try:
        raw_items = list(lines)
    except TypeError as exc:
        raise TypedOperationValidationError(
            f"{label}: ожидается список строк операции"
        ) from exc
    out: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_items):
        where = f"{label}[{index}]"
        if not isinstance(raw, Mapping):
            raise TypedOperationValidationError(f"{where}: ожидается отображение")
        section = raw.get("section")
        if not isinstance(section, str) or section not in _TYPED_ITEM_SECTIONS:
            raise TypedOperationValidationError(
                f"{where}: section должен быть stack/equip/upgrade"
            )
        ref = raw.get("ref")
        if not isinstance(ref, str) or not ref:
            raise TypedOperationValidationError(f"{where}: ref должен быть непустой строкой")
        qty = raw.get("qty")
        if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
            raise TypedOperationValidationError(f"{where}: qty должен быть целым > 0")
        rank = raw.get("rank")
        if section == "upgrade":
            if rank is not None and (
                isinstance(rank, bool) or not isinstance(rank, int) or rank < 0
            ):
                raise TypedOperationValidationError(f"{where}: rank должен быть целым >= 0")
        elif rank is not None:
            raise TypedOperationValidationError(
                f"{where}: rank допустим только для upgrade"
            )
        out.append({"section": section, "ref": ref, "qty": int(qty), "rank": rank})
    return out


def _validate_typed_operation(
    kind: str,
    inputs: list[dict[str, Any]],
    outputs: list[dict[str, Any]],
    platinum: int,
    credits: int,
    ducats: int,
    endo: int,
) -> None:
    """Domain rules for one typed operation (independent of the current book)."""
    if kind == "purchase":
        if not outputs or inputs or platinum >= 0 or credits or ducats or endo:
            raise TypedOperationValidationError(
                "purchase: нужны outputs, пустые inputs, platinum < 0 "
                "и нулевые credits/ducats/endo"
            )
    elif kind == "trade":
        if not (inputs or outputs or platinum) or credits or ducats or endo:
            raise TypedOperationValidationError(
                "trade: нужен хотя бы один компонент (inputs/outputs/platinum) "
                "и нулевые credits/ducats/endo"
            )
    elif kind == "npc":
        if not (inputs or outputs or platinum or credits or ducats or endo):
            raise TypedOperationValidationError("npc: нужен хотя бы один ненулевой компонент")
    elif kind == "ducats":
        if not ducats or not (inputs or outputs) or platinum or credits or endo:
            raise TypedOperationValidationError(
                "ducats: нужны ducats != 0, inputs или outputs; "
                "platinum/credits/endo должны быть нулевыми"
            )
    elif kind == "fusion":
        if (
            not (inputs or outputs)
            or endo > 0
            or credits > 0
            or platinum
            or ducats
        ):
            raise TypedOperationValidationError(
                "fusion: нужны inputs или outputs; endo/credits <= 0; "
                "platinum/ducats должны быть нулевыми"
            )
    elif kind == "dissolve":
        if (
            not inputs
            or outputs
            or endo < 0
            or credits < 0
            or platinum
            or ducats
        ):
            raise TypedOperationValidationError(
                "dissolve: нужны inputs, пустые outputs; endo/credits >= 0; "
                "platinum/ducats должны быть нулевыми"
            )


def _decode_typed_payload(raw: Any) -> dict[str, Any]:
    """Decoded payload mapping; unreadable legacy junk is treated as empty."""
    if isinstance(raw, Mapping):
        return dict(raw)
    if not isinstance(raw, str):
        return {}
    try:
        decoded = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return dict(decoded) if isinstance(decoded, Mapping) else {}


# --------------------------------------------------------------------------- per-order / per-instance helpers
def _record_field(raw: Any, name: str, default: Any = None) -> Any:
    """Read a field from a snapshot dataclass OR a mapping (same validation either way)."""
    if isinstance(raw, Mapping):
        return raw.get(name, default)
    return getattr(raw, name, default)


def _stored_float_or_none(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _stored_int_or_none(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _pending_job_order_key(row: Mapping[str, Any]) -> tuple[float, str]:
    """Oldest-first deterministic pending-job order: ``(started_at, job_id)``."""
    started = _stored_float_or_none(row.get("started_at"))
    return (0.0 if started is None else started, str(row.get("job_id") or ""))


def _validate_foundry_job_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise FoundryJobValidationError(f"{label}: нужно целое число")
    if value < 0:
        raise FoundryJobValidationError(f"{label}: отрицательное значение недопустимо")
    if value > LEDGER_MAX_INT:
        raise FoundryJobValidationError(f"{label}: больше допустимого максимума {LEDGER_MAX_INT}")
    return int(value)


def _validate_pending_order_rows(rows: Any) -> list[dict[str, Any]]:
    """Strictly validate ``snapshot.pending_orders``; raise before any ledger write.

    Each row may be a :class:`PendingOrder` or a mapping with the same fields.  A
    non-empty blueprint/job id, an int64 completion >= 0, a bool ``item_id_known``
    and a string ``item_id`` are required.  Duplicate job ids inside one snapshot
    are rejected (the normalizer already guarantees uniqueness).  A known item id
    that was left empty defaults to the job id.
    """
    if isinstance(rows, (str, bytes, Mapping)):
        raise FoundryJobValidationError("pending_orders: ожидается последовательность заказов")
    try:
        raw_rows = list(rows)
    except TypeError as exc:
        raise FoundryJobValidationError(
            "pending_orders: ожидается последовательность заказов"
        ) from exc
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_rows):
        where = f"pending_orders[{index}]"
        blueprint = _record_field(raw, "blueprint_ref")
        if not isinstance(blueprint, str) or not blueprint.strip():
            raise FoundryJobValidationError(f"{where}.blueprint_ref: нужна непустая строка")
        job_id = _record_field(raw, "job_id")
        if not isinstance(job_id, str) or not job_id.strip():
            raise FoundryJobValidationError(f"{where}.job_id: нужна непустая строка")
        completion = _validate_foundry_job_int(
            _record_field(raw, "completion_ms", 0), f"{where}.completion_ms"
        )
        known = _record_field(raw, "item_id_known", True)
        if not isinstance(known, bool):
            raise FoundryJobValidationError(f"{where}.item_id_known: нужен bool")
        item_id = _record_field(raw, "item_id", "")
        if item_id is None:
            item_id = ""
        if not isinstance(item_id, str):
            raise FoundryJobValidationError(f"{where}.item_id: нужна строка")
        cleaned_bp = blueprint.strip()
        cleaned_job = job_id.strip()
        cleaned_item = item_id.strip()
        if cleaned_job in seen:
            raise FoundryJobValidationError(f"{where}.job_id: повторяется в снимке")
        seen.add(cleaned_job)
        if known and not cleaned_item:
            cleaned_item = cleaned_job
        out.append(
            {
                "blueprint_ref": cleaned_bp,
                "job_id": cleaned_job,
                "completion_ms": completion,
                "item_id": cleaned_item,
                "item_id_known": known,
            }
        )
    return out


def _validate_instance_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise EquipmentInstanceValidationError(f"{label}: нужно целое число")
    if value < 0:
        raise EquipmentInstanceValidationError(f"{label}: отрицательное значение недопустимо")
    if value > LEDGER_MAX_INT:
        raise EquipmentInstanceValidationError(
            f"{label}: больше допустимого максимума {LEDGER_MAX_INT}"
        )
    return int(value)


def _validate_equipment_instance_rows(rows: Any) -> list[dict[str, Any]]:
    """Validate ``snapshot.equipment_instances``; duplicate composite keys keep the last row.

    Each row may be an :class:`EquipmentInstance` or a mapping with the same
    fields.  ``game_ref``/``instance_id`` must be non-empty strings, ``section`` a
    string (possibly empty) and ``xp`` an int64 >= 0.  The returned list is in a
    deterministic order (first occurrence of each composite key) so SQL writes are
    stable; the last duplicate's values win.
    """
    if isinstance(rows, (str, bytes, Mapping)):
        raise EquipmentInstanceValidationError(
            "equipment_instances: ожидается последовательность экземпляров"
        )
    try:
        raw_rows = list(rows)
    except TypeError as exc:
        raise EquipmentInstanceValidationError(
            "equipment_instances: ожидается последовательность экземпляров"
        ) from exc
    order: list[tuple[str, str]] = []
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for index, raw in enumerate(raw_rows):
        where = f"equipment_instances[{index}]"
        game_ref = _record_field(raw, "game_ref")
        if not isinstance(game_ref, str) or not game_ref.strip():
            raise EquipmentInstanceValidationError(f"{where}.game_ref: нужна непустая строка")
        instance_id = _record_field(raw, "instance_id")
        if not isinstance(instance_id, str) or not instance_id.strip():
            raise EquipmentInstanceValidationError(
                f"{where}.instance_id: нужна непустая строка"
            )
        section = _record_field(raw, "section", "")
        if not isinstance(section, str):
            raise EquipmentInstanceValidationError(f"{where}.section: нужна строка")
        xp = _validate_instance_int(_record_field(raw, "xp", 0), f"{where}.xp")
        key = (game_ref.strip(), instance_id.strip())
        if key not in by_key:
            order.append(key)
        by_key[key] = {
            "game_ref": key[0],
            "instance_id": key[1],
            "section": section,
            "xp": xp,
        }
    return [by_key[key] for key in order]


def _recipe_for(recipes: Any, blueprint_ref: str) -> Optional[Mapping[str, Any]]:
    """Recipe entry for a blueprint ref (raw or normalized lookup key)."""
    if not isinstance(recipes, Mapping):
        return None
    info = recipes.get(blueprint_ref)
    if info is None:
        try:
            from ..core.catalog import normalize_game_ref

            normalized = normalize_game_ref(blueprint_ref)
        except Exception:  # noqa: BLE001
            normalized = blueprint_ref
        if normalized != blueprint_ref:
            info = recipes.get(normalized)
    return info if isinstance(info, Mapping) else None


def _ledger_event_ts(
    value: Any, clock: Callable[[], float], error: type[LedgerError], label: str = "ts"
) -> float:
    raw = clock() if value is None else value
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise error(f"{label}: нужен epoch в секундах")
    when = float(raw)
    if not math.isfinite(when):
        raise error(f"{label}: недопустимое время")
    return when


class InventoryLedger:
    """LedgerX — книга учёта инвентаря (SQLite-таблицы ``ledger_*`` в общей БД)."""

    def __init__(self, db: Any, clock: Optional[Callable[[], float]] = None) -> None:
        self.db = db
        self._clock = clock or time.time
        self._ensure_schema()

    # ------------------------------------------------------------------ schema
    def _ensure_schema(self) -> None:
        # DDL is transactional in SQLite: a failed migration leaves the old schema intact
        # and raises instead of being silently half-applied.
        with self.db.transaction():
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS ledger_state ("
                "section TEXT NOT NULL, ref TEXT NOT NULL, qty INTEGER NOT NULL DEFAULT 0, "
                "updated_at REAL, PRIMARY KEY (section, ref))"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS ledger_events ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, section TEXT, ref TEXT, "
                "delta INTEGER, reason TEXT, source TEXT, detail TEXT, dedupe TEXT, "
                "resolved INTEGER NOT NULL DEFAULT 0, rank INTEGER, op_id INTEGER)"
            )
            # 0.7.0 миграция: колонка resolved (сверка/ручные правки) для уже созданных таблиц.
            # Явная проверка + ALTER без «глушилки»: ошибка БД не должна выглядеть успехом.
            cols = [str(r["name"]) for r in self.db.query("PRAGMA table_info(ledger_events)")]
            if "resolved" not in cols:
                self.db.execute(
                    "ALTER TABLE ledger_events ADD COLUMN resolved INTEGER NOT NULL DEFAULT 0"
                )
            # 0.9.x: ранг события (NULL = агрегатное/неприменимо).  Та же явная миграция.
            if "rank" not in cols:
                self.db.execute("ALTER TABLE ledger_events ADD COLUMN rank INTEGER")
            # Typed ledger operations: the event/platinum row belongs to one operation.
            if "op_id" not in cols:
                self.db.execute("ALTER TABLE ledger_events ADD COLUMN op_id INTEGER")
            # 0.9.x: точные количества по рангам upgrade-предметов.  Агрегат остаётся
            # в ledger_state(section='upgrade'); строки есть только у известных
            # распределений (legacy state без строк = unknown, не rank 0).
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS ledger_upgrade_ranks ("
                "ref TEXT NOT NULL, rank INTEGER NOT NULL, qty INTEGER NOT NULL DEFAULT 0, "
                "updated_at REAL, PRIMARY KEY (ref, rank))"
            )
            self.db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ledger_events_dedupe "
                "ON ledger_events(dedupe) WHERE dedupe IS NOT NULL"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS ledger_meta (key TEXT PRIMARY KEY, value TEXT)"
            )
            # Stage 9: monotonic book epoch for the upgrade reconcile token.  It is a
            # separate table on purpose: ordinary ledger_meta keys/snapshots and the
            # stack confirmation stay byte-for-byte as before.  One singleton row.
            self.db.execute(
                f"CREATE TABLE IF NOT EXISTS {_REVISION_TABLE} ("
                "id INTEGER PRIMARY KEY CHECK (id = 1), revision INTEGER NOT NULL)"
            )
            # 0.6.4: платиновые операции (продажи WFM; позже — покупки/трейды) для дневного отчёта.
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS ledger_plat ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, delta INTEGER, category TEXT, "
                "item TEXT, qty INTEGER, unit_price INTEGER, source TEXT, note TEXT, dedupe TEXT, "
                "op_id INTEGER)"
            )
            # Stage 6: idempotency key for platinum credits (a repeated WFM sale with
            # the same dedupe key must never add a second ledger_plat row).
            plat_cols = [str(r["name"]) for r in self.db.query("PRAGMA table_info(ledger_plat)")]
            if "dedupe" not in plat_cols:
                self.db.execute("ALTER TABLE ledger_plat ADD COLUMN dedupe TEXT")
            if "op_id" not in plat_cols:
                self.db.execute("ALTER TABLE ledger_plat ADD COLUMN op_id INTEGER")
            self.db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ledger_plat_dedupe "
                "ON ledger_plat(dedupe) WHERE dedupe IS NOT NULL"
            )
            # Typed ledger operations: one audit row per operation.  ``payload`` is
            # canonical JSON (sorted keys, compact separators); ``dedupe`` is a
            # partial unique idempotency key (NULL = no key).
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS ledger_operations ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, kind TEXT NOT NULL, "
                "dedupe TEXT, payload TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', "
                "revision INTEGER NOT NULL DEFAULT 0)"
            )
            self.db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ledger_operations_dedupe "
                "ON ledger_operations(dedupe) WHERE dedupe IS NOT NULL"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS ledger_operations_ts "
                "ON ledger_operations(ts DESC, id DESC)"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS ledger_events_op_id "
                "ON ledger_events(op_id) WHERE op_id IS NOT NULL"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS ledger_plat_op_id "
                "ON ledger_plat(op_id) WHERE op_id IS NOT NULL"
            )
            # Per-order foundry jobs: job id/ItemId + informational completion +
            # claimed/closed bookkeeping.  status: pending | claimed (a real claim or
            # snapshot-completion evidence) | closed (removed by an aggregate-only
            # reconcile/legacy snapshot without claim evidence).  Idempotent CREATE: a
            # legacy DB gets the table on its next LedgerX init and keeps every
            # existing ledger_* row.
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS ledger_foundry_jobs ("
                "job_id TEXT PRIMARY KEY, blueprint_ref TEXT NOT NULL, item_id TEXT, "
                "item_id_known INTEGER NOT NULL DEFAULT 1, "
                "completion_ms INTEGER NOT NULL DEFAULT 0, "
                "status TEXT NOT NULL DEFAULT 'pending', started_at REAL, claimed_at REAL, "
                "claimed_event_id INTEGER, claim_dedupe TEXT, closed_at REAL, "
                "source TEXT NOT NULL DEFAULT '', updated_at REAL, "
                "CHECK (status IN ('pending', 'claimed', 'closed')))"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS ledger_foundry_jobs_blueprint "
                "ON ledger_foundry_jobs(blueprint_ref, status)"
            )
            # Per-instance equipment: (game ref, instance id) identity, section, XP and
            # first/last observation timestamps (the aggregate equip state is unchanged).
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS ledger_equipment_instances ("
                "game_ref TEXT NOT NULL, instance_id TEXT NOT NULL, "
                "section TEXT NOT NULL DEFAULT '', xp INTEGER NOT NULL DEFAULT 0, "
                "first_seen REAL, last_seen REAL, source TEXT NOT NULL DEFAULT '', "
                "updated_at REAL, PRIMARY KEY (game_ref, instance_id))"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS ledger_equipment_instances_game_ref "
                "ON ledger_equipment_instances(game_ref)"
            )
            # 0.6.7: история баланса платины (из снимков AlecaFrame) — для сверки «было → стало».
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS ledger_balance ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, balance INTEGER, source TEXT)"
            )
            # Stage 7: query-path indexes.  All are idempotent (IF NOT EXISTS) and
            # created here so existing DBs get them on the next LedgerX init.  The
            # partial indexes mirror the exact predicates used by unresolved()/
            # consume_deficits(); DDL errors are never swallowed (the transaction
            # rolls back and the error propagates).
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS ledger_events_ts "
                "ON ledger_events(ts DESC, id DESC)"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS ledger_events_unresolved "
                "ON ledger_events(ts DESC, id DESC) WHERE resolved = 0"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS ledger_events_deficits "
                "ON ledger_events(ref, rank, ts, id) WHERE resolved = 0 AND delta < 0"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS ledger_plat_ts "
                "ON ledger_plat(ts DESC, id DESC)"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS ledger_balance_ts "
                "ON ledger_balance(ts, id)"
            )

    # ------------------------------------------------------------------ helpers
    def _meta(self, reader: Optional[Any] = None) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for row in (reader or self.db).query("SELECT key, value FROM ledger_meta"):
            try:
                out[str(row["key"])] = json.loads(row["value"])
            except Exception:  # noqa: BLE001
                out[str(row["key"])] = row["value"]
        return out

    def _set_meta(self, **values: Any) -> None:
        with self.db.transaction():
            for key, value in values.items():
                self.db.execute(
                    "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
                    (str(key), json.dumps(value, ensure_ascii=False)),
                )

    # ------------------------------------------------------------------ book epoch (stage 9)
    def _revision(self, reader: Optional[Any] = None) -> int:
        """Current book epoch (0 for an empty legacy book / right after ``clear``)."""
        row = (reader or self.db).query_one(
            f"SELECT revision FROM {_REVISION_TABLE} WHERE id = 1"
        )
        if not row:
            return 0
        try:
            value = int(row["revision"] or 0)
        except (TypeError, ValueError):
            return 0
        return max(0, value)

    def _bump_revision(self, executor: Optional[Any] = None) -> int:
        """Increment the book epoch inside the caller's transaction; returns the new value.

        Called only after a successful write, so a rolled-back outer transaction
        (including a failed reconcile) restores the old epoch as well.

        ``executor`` lets retention run the bump inside its own private writer
        transaction; without it the shared Database transaction is used.
        """
        if executor is None:
            with self.db.transaction():
                return self._bump_revision(self.db)
        new = self._revision(executor) + 1
        executor.execute(
            f"INSERT OR REPLACE INTO {_REVISION_TABLE} (id, revision) VALUES (1, ?)",
            (new,),
        )
        return new

    # ------------------------------------------------------------------ per-field scalar provenance (stage 11)
    @staticmethod
    def _int_or_none(value: Any) -> Optional[int]:
        """Read a stored numeric scalar; bool/garbage/None -> None (unknown)."""
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, int):
            return int(value)
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _scalars_provenance(
        meta: Mapping[str, Any],
    ) -> dict[str, dict[str, Any]]:
        """Normalized ``scalars_v1`` entries (invalid records are ignored, not fatal)."""
        raw = meta.get(SCALARS_META_KEY)
        out: dict[str, dict[str, Any]] = {}
        if not isinstance(raw, Mapping):
            return out
        for field in SNAPSHOT_SCALARS:
            entry = raw.get(field)
            if not isinstance(entry, Mapping):
                continue
            as_of = entry.get("as_of")
            if isinstance(as_of, bool) or not isinstance(as_of, (int, float)):
                as_of = None
            else:
                as_of = float(as_of)
            out[field] = {
                "as_of": as_of,
                "source": str(entry.get("source") or ""),
                "confidence": str(entry.get("confidence") or ""),
            }
        return out

    def _field_provenance(
        self,
        meta: Mapping[str, Any],
        field: str,
        value: Optional[int],
        scalars_prov: Optional[Mapping[str, dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Provenance of one non-platinum scalar: manual per-field or legacy snapshot."""
        if value is None:
            return {"as_of": None, "source": "", "confidence": "unknown"}
        if scalars_prov is None:
            scalars_prov = self._scalars_provenance(meta)
        entry = scalars_prov.get(field)
        if entry is not None:
            return entry
        # Legacy book (no scalars_v1): the common snapshot watermark is all we know.
        as_of = meta.get("ts")
        if isinstance(as_of, bool) or not isinstance(as_of, (int, float)):
            as_of = None
        else:
            as_of = float(as_of)
        if as_of is None:
            return {"as_of": None, "source": "", "confidence": "unknown"}
        return {"as_of": as_of, "source": "snapshot", "confidence": "exact"}

    def profile_state(self) -> dict[str, Any]:
        """Current values + per-field provenance of the five reconcile fields.

        ``values`` always contains all five keys (``None`` = unknown, never 0).
        Platinum provenance comes from the live wallet (manual anchor is named
        ``manual_reconcile``, never ``snapshot``); the other four come from
        ``scalars_v1`` with a legacy fallback to the common snapshot watermark.
        """
        meta = self._meta()
        wallet = self._wallet_view(self._wallet(meta))
        values: dict[str, Optional[int]] = {"platinum": wallet.get("amount")}
        provenance: dict[str, dict[str, Any]] = {"platinum": self._wallet_provenance(wallet)}
        for field in PROFILE_RECONCILE_SCALARS:
            value = self._int_or_none(meta.get(field))
            values[field] = value
            provenance[field] = self._field_provenance(meta, field, value)
        return {
            "values": values,
            "provenance": provenance,
            "wallet_state": wallet,
        }

    @staticmethod
    def _wallet_provenance(wallet: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "as_of": wallet.get("as_of"),
            "source": str(wallet.get("source") or ""),
            "confidence": str(wallet.get("confidence") or ""),
        }

    @staticmethod
    def _canonical_provenance(entry: Any) -> dict[str, Any]:
        if not isinstance(entry, Mapping):
            return {"as_of": None, "source": "", "confidence": ""}
        as_of = entry.get("as_of")
        if isinstance(as_of, bool) or not isinstance(as_of, (int, float)):
            as_of = None
        else:
            as_of = float(as_of)
        return {
            "as_of": as_of,
            "source": str(entry.get("source") or ""),
            "confidence": str(entry.get("confidence") or ""),
        }

    # ------------------------------------------------------------------ wallet (0.9.x)
    def _wallet(self, meta: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
        """Read the wallet record; a missing record (legacy DB) anchors on the snapshot.

        Old ``ledger_plat`` rows are history only: we cannot know which of them were
        already included in the last snapshot, so none is replayed into the overlay.
        A *present but unreadable* record (broken JSON, unknown version, invalid
        anchor / pending element) is never silently replaced by the legacy anchor:
        live stays unknown and the raw record is kept as an ``invalid_wallet``
        conflict until a snapshot re-anchors the wallet.
        """
        if meta is None:
            meta = self._meta()
        if WALLET_META_KEY in meta:
            raw = meta.get(WALLET_META_KEY)
            parsed: Optional[dict[str, Any]] = None
            if isinstance(raw, Mapping):
                version = raw.get("version")
                if (
                    not isinstance(version, bool)
                    and isinstance(version, int)
                    and version == WALLET_VERSION
                ):
                    parsed = self._parse_wallet_record(raw)
            if parsed is not None:
                return parsed
            # The record is invalid (broken anchor/version/pending element), so live
            # stays unknown — but readable pending entries must not vanish silently:
            # keep them inside the conflict (never in the overlay) so a manual
            # platinum anchor can record their ids/deltas as unconfirmed.
            readable_pending: list[dict[str, Any]] = []
            if isinstance(raw, Mapping):
                raw_pending = raw.get("pending")
                if isinstance(raw_pending, (list, tuple)):
                    for item in raw_pending:
                        entry = _wallet_entry(item)
                        if entry is not None:
                            readable_pending.append(entry)
            invalid_conflict: dict[str, Any] = {
                "reason": "invalid_wallet",
                "detail": "invalid wallet_v1 record",
                "raw": _wallet_raw_text(raw),
            }
            if readable_pending:
                invalid_conflict["pending"] = readable_pending
            return {
                "version": WALLET_VERSION,
                "anchor": None,
                "pending": [],
                "conflict": invalid_conflict,
            }
        # Legacy DB without wallet_v1: the last snapshot absolute is the anchor; old
        # ledger_plat rows stay history (they may already be part of that snapshot).
        anchor = None
        plat = meta.get("platinum")
        if plat is not None and not isinstance(plat, bool):
            try:
                amount = int(plat)
                ts = float(meta.get("ts")) if meta.get("ts") is not None else None
            except (TypeError, ValueError):
                amount = None
                ts = None
            if amount is not None:
                anchor = {
                    "amount": amount,
                    "ts": ts,
                    "source": str(meta.get("source") or "legacy"),
                }
        return {"version": WALLET_VERSION, "anchor": anchor, "pending": [], "conflict": None}

    @staticmethod
    def _parse_wallet_record(raw: Mapping[str, Any]) -> Optional[dict[str, Any]]:
        """Strict ``wallet_v1`` parse; any invalid anchor/pending element invalidates it."""
        anchor_raw = raw.get("anchor")
        anchor: Optional[dict[str, Any]] = None
        if anchor_raw is not None:
            if not isinstance(anchor_raw, Mapping):
                return None
            amount = anchor_raw.get("amount")
            if isinstance(amount, bool) or not isinstance(amount, int):
                return None
            ts_raw = anchor_raw.get("ts")
            if ts_raw is None:
                ts: Optional[float] = None
            elif isinstance(ts_raw, bool) or not isinstance(ts_raw, (int, float)):
                return None
            else:
                ts = float(ts_raw)
            anchor = {
                "amount": int(amount),
                "ts": ts,
                "source": str(anchor_raw.get("source") or ""),
            }
        pending_raw = raw.get("pending")
        if pending_raw is None:
            pending_raw = []
        if not isinstance(pending_raw, (list, tuple)):
            return None
        pending: list[dict[str, Any]] = []
        for item in pending_raw:
            entry = _wallet_entry(item)
            if entry is None:
                return None
            pending.append(entry)
        conflict_raw = raw.get("conflict")
        if conflict_raw is not None and not isinstance(conflict_raw, Mapping):
            return None
        return {
            "version": WALLET_VERSION,
            "anchor": anchor,
            "pending": pending,
            "conflict": dict(conflict_raw) if conflict_raw is not None else None,
        }

    @staticmethod
    def _wallet_view(wallet: Mapping[str, Any]) -> dict[str, Any]:
        anchor = wallet.get("anchor") if isinstance(wallet.get("anchor"), Mapping) else None
        pending = [dict(p) for p in (wallet.get("pending") or [])]
        pending_net = sum(int(p.get("delta") or 0) for p in pending)
        anchor_amount = int(anchor["amount"]) if anchor is not None else None
        amount = anchor_amount + pending_net if anchor_amount is not None else None
        anchor_source = str(anchor.get("source") or "") if anchor is not None else ""
        manual_anchor = anchor_source == PROFILE_RECONCILE_SOURCE
        if anchor_amount is None:
            confidence, source = "unknown", ("pending" if pending else "")
        elif pending:
            confidence, source = (
                "derived",
                "manual_reconcile+pending" if manual_anchor else "snapshot+pending",
            )
        else:
            confidence, source = "exact", anchor_source if manual_anchor else "snapshot"
        stamps: list[float] = []
        if anchor is not None and anchor.get("ts") is not None:
            stamps.append(float(anchor["ts"]))
        for entry in pending:
            if entry.get("ts") is not None:
                stamps.append(float(entry["ts"]))
        conflict = wallet.get("conflict")
        return {
            "amount": amount,
            "as_of": max(stamps) if (amount is not None and stamps) else None,
            "source": source,
            "confidence": confidence,
            "anchor": dict(anchor) if anchor is not None else None,
            "anchor_amount": anchor_amount,
            "pending": pending,
            "pending_net": pending_net,
            "conflict": dict(conflict) if isinstance(conflict, Mapping) else None,
        }

    def _save_wallet(self, wallet: Mapping[str, Any]) -> None:
        """Persist ``wallet_v1`` inside the caller's transaction (no own commit)."""
        self.db.execute(
            "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
            (WALLET_META_KEY, json.dumps(dict(wallet), ensure_ascii=False)),
        )

    def _reconcile_wallet(
        self, wallet: Mapping[str, Any], observed: int, when: float, source: str
    ) -> dict[str, Any]:
        """Anchor a new snapshot platinum on the wallet.

        With an existing anchor and ordered pending deltas, the first k pending
        operations whose prefix proves the observed balance are confirmed.  Only a
        single matching k is trusted; anything else anchors ``observed`` and keeps
        the pending operations in ``conflict`` for review (never added to live).
        """
        anchor_old = wallet.get("anchor")
        if not isinstance(anchor_old, Mapping):
            anchor_old = None
        pending = [dict(p) for p in (wallet.get("pending") or [])]
        prev_conflict = wallet.get("conflict")
        if not isinstance(prev_conflict, Mapping):
            prev_conflict = None
        anchor = {"amount": int(observed), "ts": float(when), "source": str(source)}
        if anchor_old is None:
            conflict = prev_conflict
            if pending:
                conflict = {
                    "reason": "no_anchor",
                    "ts": float(when),
                    "source": str(source),
                    "observed": int(observed),
                    "pending": pending,
                }
                if prev_conflict is not None:
                    conflict["previous"] = dict(prev_conflict)
            return {
                "version": WALLET_VERSION,
                "anchor": anchor,
                "pending": [],
                "conflict": conflict,
            }
        base = int(anchor_old["amount"])
        matches: list[int] = []
        total = base
        if total == observed:
            matches.append(0)
        for index, entry in enumerate(pending, start=1):
            total += int(entry.get("delta") or 0)
            if total == observed:
                matches.append(index)
        if len(matches) == 1:
            return {
                "version": WALLET_VERSION,
                "anchor": anchor,
                "pending": pending[matches[0]:],
                # A uniquely proven anchor+prefix reconciles the wallet: the old
                # conflict (mismatch / ambiguity / invalid record) is resolved.
                "conflict": None,
            }
        conflict = {
            "reason": "ambiguous" if len(matches) > 1 else "mismatch",
            "ts": float(when),
            "source": str(source),
            "observed": int(observed),
            "anchor": base,
            "matches": len(matches),
            "pending": pending,
        }
        if prev_conflict is not None:
            conflict["previous"] = dict(prev_conflict)
        return {
            "version": WALLET_VERSION,
            "anchor": anchor,
            "pending": [],
            "conflict": conflict,
        }

    def wallet_state(self) -> dict[str, Any]:
        """Live platinum wallet view (read-only).

        ``amount`` is the snapshot anchor plus the pending ``ledger_plat`` deltas
        after it (``None`` while no anchor is known — never 0).  ``source`` is
        ``snapshot`` / ``snapshot+pending`` / ``pending`` / ``""``, ``confidence``
        is ``exact`` / ``derived`` / ``unknown``; ``as_of`` is the newest stamp
        involved and ``conflict`` keeps the last unreconciled snapshot diff / invalid
        record (cleared by the next uniquely proven snapshot reconciliation).
        """
        return self._wallet_view(self._wallet())

    def balance_now(self) -> Optional[int]:
        """Live platinum (anchor + pending operations); ``None`` when unknown."""
        return self.wallet_state()["amount"]

    def acknowledge_wallet_conflict(self) -> bool:
        """Accept the current wallet balance as the new anchor (clear the conflict).

        Clears only ``wallet_v1.conflict``: the anchor, pending operations, the
        live amount and both history tables (``ledger_plat``/``ledger_balance``)
        stay untouched.  Refuses (``False``) when there is no conflict, or when
        the wallet record has no valid anchor amount (``invalid_wallet`` — wait
        for a new snapshot).  The read and the save share one transaction.
        """
        with self.db.transaction():
            meta = self._meta()
            if WALLET_META_KEY not in meta:
                return False  # legacy book: nothing persisted to acknowledge
            wallet = self._wallet(meta)
            conflict = wallet.get("conflict")
            anchor = wallet.get("anchor")
            if not isinstance(conflict, Mapping):
                return False
            if not isinstance(anchor, Mapping) or anchor.get("amount") is None:
                return False
            wallet["conflict"] = None
            self._save_wallet(wallet)
            self._bump_revision()
            return True

    def state(self) -> dict[str, dict[str, int]]:
        """Текущее состояние: {section: {ref: value}}.

        One damaged stored value (a non-finite REAL / non-numeric junk) must not
        make the whole state unreadable: it is read as 0 (same policy as the
        section helpers) so pending/other rows remain visible and repairable.
        """
        out: dict[str, dict[str, int]] = {s: {} for s in ALL_SECTIONS}
        for row in self.db.query("SELECT section, ref, qty FROM ledger_state"):
            section = str(row["section"])
            if section not in out:
                out[section] = {}
            out[section][str(row["ref"])] = _ledger_stored_int(row["qty"])[0]
        return out

    def _ranks(self) -> dict[str, dict[int, int]]:
        """Известные распределения рангов: {ref: {rank: qty}} (только qty > 0)."""
        out: dict[str, dict[int, int]] = {}
        for row in self.db.query("SELECT ref, rank, qty FROM ledger_upgrade_ranks"):
            ref = str(row["ref"])
            try:
                rank = int(row["rank"])
                qty = int(row["qty"] or 0)
            except (TypeError, ValueError, OverflowError):
                continue
            if qty <= 0:
                continue
            out.setdefault(ref, {})[rank] = qty
        return out

    def _emit(
        self,
        ts: float,
        section: str,
        ref: str,
        delta: int,
        reason: str,
        source: str,
        detail: str = "",
        dedupe: Optional[str] = None,
        resolved: int = 1,
        rank: Optional[int] = None,
        op_id: Optional[int] = None,
    ) -> bool:
        """Append one journal row.  False means only «this dedupe key already exists»;
        every real database error propagates to the caller (which must roll back
        the surrounding transaction)."""
        if dedupe and self.db.query_one(
            "SELECT id FROM ledger_events WHERE dedupe = ? LIMIT 1", (dedupe,)
        ):
            return False
        try:
            written = self.db.execute(
                "INSERT INTO ledger_events (ts, section, ref, delta, reason, source, detail, "
                "dedupe, resolved, rank, op_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    float(ts), section, ref, int(delta), reason, source, detail, dedupe,
                    int(resolved), None if rank is None else int(rank),
                    None if op_id is None else int(op_id),
                ),
            )
        except sqlite3.IntegrityError:
            # A real duplicate is reported by the partial unique index: confirm the row
            # with this dedupe key exists; any other integrity failure is a real error.
            if dedupe and self.db.query_one(
                "SELECT id FROM ledger_events WHERE dedupe = ? LIMIT 1", (dedupe,)
            ):
                return False
            raise
        if int(written or 0) <= 0:
            raise LedgerError("ledger event was not recorded")
        # Any new journal row is a book change: the upgrade token must see even an
        # event in another section/rank (its event_hi is global).  Same transaction.
        self._bump_revision()
        return True

    def _emit_required(
        self,
        ts: float,
        section: str,
        ref: str,
        delta: int,
        reason: str,
        source: str,
        detail: str = "",
        resolved: int = 1,
        rank: Optional[int] = None,
    ) -> None:
        """Like :meth:`_emit` for callers where a skipped event means «not applied»."""
        if not self._emit(ts, section, ref, delta, reason, source, detail, None, resolved, rank):
            raise LedgerError("ledger event was not recorded")

    # ------------------------------------------------------------------ snapshots
    def apply_snapshot(
        self,
        snapshot: InventorySnapshot,
        source: str = "alecaframe",
        ts: Optional[float] = None,
        recipes: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, Any]:
        """Принять полный снимок: одной транзакцией заменить состояние и записать разницу.

        Первый снимок (пустая книга) просто закладывает базу — события не пишутся.
        Последующие: каждый изменившийся счётчик → событие ``snapshot`` (сверка),
        чтобы в «Журнале» было видно, где наш учёт разошёлся с реальностью.

        Снимок старше последнего применённого (по ``ts`` или ``fetched_at``) отклоняется
        с :class:`StaleSnapshotError`; неполный снимок (``snapshot.complete is False``)
        отклоняется с :class:`IncompleteSnapshotError`.  В обоих случаях книга не
        меняется.  Любая ошибка БД откатывает state/meta/balance/events целиком.

        0.9.x: for upgrade refs with an exact distribution on both sides the diff is
        compared per rank.  A same-total rebalance (e.g. 0→5) writes visible
        ``rank_change`` events with ``rank`` and ``resolved=1`` (never an unresolved
        deficit) while the aggregate stays unchanged; a total change emits per-rank
        ``drop``/``snapshot`` events.  Unknown→known with the same total only learns
        the breakdown; known→unknown keeps it; an unknown side with a changed total
        invalidates the rank rows (the aggregate event stays rank-less).

        Per-order/per-instance details: ``snapshot.pending_orders`` (when not
        ``None``) syncs ``ledger_foundry_jobs`` — new jobs start ``pending`` at this
        snapshot's ts, still-pending jobs update their completion/blueprint/item,
        a previously pending job absent from the snapshot becomes ``claimed`` (its
        ``claimed_event_id`` links the craft_claim event emitted by the existing
        aggregate inference for the same product, when there is one), and a claimed
        or closed job id that reappears in a live snapshot is reactivated as pending.
        When ``pending_orders`` is ``None`` (legacy snapshot without per-order
        detail) each blueprint whose canonical pending row changed follows the
        aggregate: at most ``pending_count`` oldest by ``(started_at, job_id)`` jobs
        stay pending, the excess becomes ``closed`` (never ``claimed``, no events)
        and a single order learns the aggregate completion.  After either mode
        pending jobs per blueprint never exceed the aggregate count (a detailed
        snapshot listing more orders than its own aggregate count closes the
        excess).  ``snapshot.equipment_instances`` (when not ``None``) replaces
        ``ledger_equipment_instances`` exactly, preserving ``first_seen`` for
        surviving (game_ref, instance_id) keys; ``None`` leaves that table untouched.
        Aggregate state/events/ranks keep their existing behaviour; no extra craft
        events are invented here.
        """
        # Per-order/per-instance rows are validated BEFORE any write (a malformed row
        # raises FoundryJobValidationError / EquipmentInstanceValidationError and the
        # whole snapshot, including its aggregate state, stays untouched).
        pending_rows: Optional[list[dict[str, Any]]] = None
        if getattr(snapshot, "pending_orders", None) is not None:
            pending_rows = _validate_pending_order_rows(snapshot.pending_orders)
        equipment_rows: Optional[list[dict[str, Any]]] = None
        if getattr(snapshot, "equipment_instances", None) is not None:
            equipment_rows = _validate_equipment_instance_rows(snapshot.equipment_instances)
        when = float(self._clock() if ts is None else ts)
        new = flatten_snapshot(snapshot)
        with self.db.transaction():
            # High-water mark BEFORE this snapshot emits its craft/claim events: job
            # claimed_event_id linking only looks at claim events created right here.
            event_hi_before = self._journal_event_hi() if pending_rows is not None else 0
            # Read the ordering keys and the current state under the write lock, so two
            # concurrent snapshots are serialized and cannot lose each other's update.
            stored_meta = self._meta()
            last_ts = stored_meta.get("ts")
            if last_ts is not None and when < float(last_ts):
                raise StaleSnapshotError(
                    "snapshot is older than the last applied snapshot; ledger is unchanged"
                )
            previous_fetched = stored_meta.get("fetched_at")
            if previous_fetched is not None and snapshot.fetched_at is not None:
                try:
                    fetched_older = int(snapshot.fetched_at) < int(previous_fetched)
                except (TypeError, ValueError):
                    fetched_older = False
                if fetched_older:
                    raise StaleSnapshotError(
                        "snapshot was fetched before the last applied snapshot; ledger is unchanged"
                    )
            # A snapshot without fetched_at must not erase the known watermark: keep the
            # previous key so a later snapshot fetched earlier is still rejected.
            fetched_watermark = (
                snapshot.fetched_at if snapshot.fetched_at is not None else previous_fetched
            )
            old = self.state()
            first = not any(old.get(s) for s in ALL_SECTIONS)
            if not bool(getattr(snapshot, "complete", True)):
                raise IncompleteSnapshotError(
                    "partial snapshot cannot replace ledger state; ledger is unchanged"
                )
            # 0.9.x: exact upgrade rank distributions (both sides of this snapshot).
            final_ranks, rank_events = _plan_upgrade_ranks(
                old.get("upgrade", {}),
                new.get("upgrade", {}),
                self._ranks(),
                _snapshot_upgrade_levels(snapshot, new.get("upgrade", {})),
            )
            changed = 0
            added = 0
            removed = 0
            rank_refs: set[str] = set()
            if not first:
                diffs: list[list[Any]] = []
                for section in COUNT_SECTIONS:
                    a = old.get(section, {})
                    b = new.get(section, {})
                    for ref in set(a) | set(b):
                        d = int(b.get(ref, 0)) - int(a.get(ref, 0))
                        if d:
                            diffs.append([section, ref, d])

                # 0.6.3: крафт. Появился рецепт в PendingRecipes → списались чертёж и
                # ингредиенты (craft_start). Исчез рецепт → пришёл результат (craft_claim).
                craft: dict[int, tuple[str, str]] = {}
                old_pending = old.get("pending") or {}
                new_pending = new.get("pending") or {}
                started = [r for r in new_pending if r not in old_pending]
                claimed = [r for r in old_pending if r not in new_pending]
                if recipes:
                    from ..core.catalog import normalize_game_ref

                    def _norm(value: Any) -> str:
                        try:
                            return normalize_game_ref(value)
                        except Exception:  # noqa: BLE001
                            return str(value or "")

                    taken: set[int] = set()
                    for r in started:
                        info = recipes.get(r) or recipes.get(_norm(r))
                        if not isinstance(info, Mapping):
                            continue
                        label = str(info.get("result") or r).rsplit("/", 1)[-1]
                        wanted: list[Any] = [r] + list(info.get("ingredients") or [])
                        for need_ref in wanted:
                            nref = _norm(need_ref[0] if isinstance(need_ref, (list, tuple)) else need_ref)
                            for i, (sec, rf, d) in enumerate(diffs):
                                if i in taken or d >= 0:
                                    continue
                                if _norm(rf) == nref:
                                    taken.add(i)
                                    craft[i] = ("craft_start", f"крафт: {label}")
                                    break
                    for r in claimed:
                        info = recipes.get(r) or recipes.get(_norm(r))
                        if not isinstance(info, Mapping):
                            continue
                        res_ref = _norm(info.get("result") or "")
                        if not res_ref:
                            continue
                        for i, (sec, rf, d) in enumerate(diffs):
                            if i in taken or d <= 0:
                                continue
                            if _norm(rf) == res_ref:
                                taken.add(i)
                                num = int(info.get("num") or 1)
                                craft[i] = ("craft_claim", f"крафт готов: {res_ref.rsplit('/', 1)[-1]} ×{num}")
                                break

                    # 0.6.4: крафт без pending — по диффам одного снимка: чертёж и все ингредиенты
                    # ушли в минус, а результат пришёл в плюс (успел начать и забрать между снимками).
                    negative: dict[str, list[int]] = {}
                    positive: dict[str, list[int]] = {}
                    for i, (sec, rf, d) in enumerate(diffs):
                        if i in taken:
                            continue
                        (negative if d < 0 else positive).setdefault(_norm(rf), []).append(i)
                    for bp, info in recipes.items():
                        if not isinstance(info, Mapping):
                            continue
                        nbp = _norm(bp)
                        if nbp not in negative:
                            continue
                        res_ref = _norm(info.get("result") or "")
                        if not res_ref or res_ref not in positive:
                            continue
                        ing = [
                            _norm(x[0] if isinstance(x, (list, tuple)) else x)
                            for x in (info.get("ingredients") or [])
                        ]
                        if not ing or not all(r in negative for r in ing):
                            continue
                        idxs = [negative[nbp][0]] + [negative[r][0] for r in ing] + [positive[res_ref][0]]
                        if any(i in taken for i in idxs):
                            continue
                        label = res_ref.rsplit("/", 1)[-1]
                        for i in idxs[:-1]:
                            taken.add(i)
                            craft[i] = ("craft_start", f"крафт: {label}")
                        taken.add(idxs[-1])
                        craft[idxs[-1]] = (
                            "craft_claim",
                            f"крафт готов: {label} ×{int(info.get('num') or 1)}",
                        )

                # A craft-mapped upgrade ref keeps its craft event; every other
                # upgrade ref with exact distributions on both sides is emitted
                # rank-by-rank (rebalance / per-rank drop / per-rank deficit).
                craft_upgrade_refs = {
                    diffs[i][1] for i in craft if diffs[i][0] == "upgrade"
                }
                rank_refs = {ref for ref in rank_events if ref not in craft_upgrade_refs}
                for i, (section, ref, d) in enumerate(diffs):
                    changed += 1
                    if d > 0:
                        added += d
                    else:
                        removed += -d
                    if section == "upgrade" and ref in rank_refs:
                        continue
                    if i in craft:
                        reason, detail = craft[i]
                        self._emit_required(when, section, ref, d, reason, source, detail, resolved=1)
                    elif d > 0:
                        # 0.7.1: приход — это почти всегда лут/награда миссии, не «расхождение».
                        # Пишем в журнал как drop и НЕ засоряем «Сверку».
                        self._emit_required(when, section, ref, d, "drop", source, "приход (лут/награда)", resolved=1)
                    else:
                        # 0.7.0: недостача — «необъяснённое» (крафт/продажа/трейд), в «Сверку».
                        self._emit_required(when, section, ref, d, "snapshot", source, "сверка снимка", resolved=0)
                for ref in rank_refs:
                    for rank, dd, reason, resolved, detail in rank_events[ref]:
                        self._emit_required(
                            when, "upgrade", ref, dd, reason, source, detail,
                            resolved=resolved, rank=rank,
                        )
                # A same-total rebalance has no aggregate diff entry but did change
                # the visible book — count it like any other changed item.
                upgrade_diff_refs = {
                    diffs[i][1] for i in range(len(diffs)) if diffs[i][0] == "upgrade"
                }
                changed += sum(1 for ref in rank_refs if ref not in upgrade_diff_refs)
            self.db.execute("DELETE FROM ledger_state")
            rows = []
            for section in ALL_SECTIONS:
                for ref, value in new.get(section, {}).items():
                    # pending=0 is an unknown/absent CompletionDate, not "no craft":
                    # both pending sections must survive with zero values too.
                    if value or section in ("pending", "pending_count"):
                        rows.append((section, ref, int(value), when))
            if rows:
                self.db.executemany(
                    "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    rows,
                )
            # The rank table mirrors the exact (known) distributions only and is
            # rewritten in the same transaction as ledger_state.
            self.db.execute("DELETE FROM ledger_upgrade_ranks")
            rank_rows: list[tuple[str, int, int, float]] = []
            for ref, dist in final_ranks.items():
                total = int(new.get("upgrade", {}).get(ref, 0) or 0)
                if total <= 0 or not dist or sum(dist.values()) != total:
                    continue
                for rank, qty in dist.items():
                    if int(qty) > 0:
                        rank_rows.append((ref, int(rank), int(qty), when))
            if rank_rows:
                self.db.executemany(
                    "INSERT OR REPLACE INTO ledger_upgrade_ranks (ref, rank, qty, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    rank_rows,
                )
            # Per-order jobs / per-instance equipment: synced in the SAME transaction.
            # A ``None`` equipment_instances field is a legacy snapshot and leaves the
            # instance table alone.  A ``None`` pending_orders field has no per-order
            # detail, so pending jobs follow the (possibly changed) aggregate instead.
            if pending_rows is not None:
                self._sync_foundry_jobs(
                    pending_rows,
                    when=when,
                    source=str(source),
                    recipes=recipes,
                    event_hi=event_hi_before,
                )
            if equipment_rows is not None:
                self._sync_equipment_instances(equipment_rows, when=when, source=str(source))
            # Invariant: pending jobs per blueprint never exceed the new pending count.
            # Detailed snapshots already synced their membership above — trim any
            # excess.  A legacy snapshot (no per-order rows) follows the aggregate for
            # every blueprint whose canonical pending row changed: oldest jobs up to
            # the new count stay pending, the excess is closed (never claimed), and a
            # single-order row teaches its one pending job the aggregate completion.
            if pending_rows is None:
                old_pending = self._foundry_rows_from_raw(
                    old.get("pending", {}), old.get("pending_count", {})
                )
                new_pending = self._foundry_rows_from_raw(
                    new.get("pending", {}), new.get("pending_count", {})
                )
                changed_pending = {
                    ref
                    for ref in set(old_pending) | set(new_pending)
                    if old_pending.get(ref) != new_pending.get(ref)
                }
                legacy_completion = {
                    ref: int(new_pending[ref]["completion_ms"])
                    for ref in changed_pending
                    if int(new_pending.get(ref, {}).get("count", 0)) == 1
                }
                self._sync_jobs_to_aggregate(
                    when=when,
                    completion_overrides=legacy_completion,
                )
            else:
                self._sync_jobs_to_aggregate(when=when)
            meta: dict[str, Any] = {
                "ts": when,
                "source": str(source),
                "last_sync": snapshot.last_sync,
                "fetched_at": fetched_watermark,
                "unmapped": int(getattr(snapshot, "unmapped", 0) or 0),
            }
            # Stage 11: a snapshot replaces a known scalar (including a manual one)
            # with a fresh non-None value and records per-field provenance; a None
            # field must not erase a known value (manual baseline or older snapshot).
            scalars_prov = self._scalars_provenance(stored_meta)
            for field in SNAPSHOT_SCALARS:
                # A legacy book has no scalars_v1: freeze the old snapshot watermark
                # BEFORE meta["ts"] moves, otherwise a None field kept from that
                # legacy snapshot would wrongly appear as fresh as the new snapshot.
                old_value = self._int_or_none(stored_meta.get(field))
                if old_value is not None and field not in scalars_prov:
                    scalars_prov[field] = self._field_provenance(
                        stored_meta, field, old_value, scalars_prov
                    )
            for key in SNAPSHOT_SCALARS:
                value = getattr(snapshot, key, None)
                if value is None:
                    continue
                meta[key] = value
                scalars_prov[key] = {
                    "as_of": float(when),
                    "source": "snapshot",
                    "confidence": "exact",
                }
            meta[SCALARS_META_KEY] = scalars_prov
            meta["avatar_id"] = getattr(snapshot, "avatar_id", None)
            if snapshot.platinum is None:
                # A snapshot without a platinum field must not erase the known anchor
                # (wallet_v1 keeps it too); the stale scalar stays as the last absolute.
                meta.pop("platinum", None)
            else:
                observed = int(snapshot.platinum)
                wallet = self._reconcile_wallet(
                    self._wallet(stored_meta), observed, when, str(source)
                )
                meta[WALLET_META_KEY] = wallet
                meta["platinum"] = observed
                self.db.execute(
                    "INSERT INTO ledger_balance (ts, balance, source) VALUES (?, ?, ?)",
                    (when, observed, str(source)),
                )
            self._set_meta(**meta)
            # A successful snapshot always invalidates an open upgrade-reconcile
            # draft, even when every diff was zero/event-less (unknown→known
            # same-total only learns ranks; an identical snapshot is still applied).
            self._bump_revision()
        return {
            "first": first,
            "changed": changed,
            "added": added,
            "removed": removed,
            "ts": when,
        }

    # ------------------------------------------------------------------ events
    def add_event(
        self,
        section: str,
        ref: str,
        delta: int,
        reason: str,
        source: str = "ee_log",
        detail: str = "",
        dedupe: Optional[str] = None,
        ts: Optional[float] = None,
        resolved: int = 1,
        rank: Optional[int] = None,
    ) -> bool:
        """Применить дельту к состоянию (``+1`` награда и т.п.). True — если применили.

        Dedupe-check, qty read, clamp, state update and the journal row share one
        ``BEGIN IMMEDIATE`` transaction, so concurrent calls serialize and a duplicate
        dedupe key is a pure no-op.  The stored event delta is the *actual* state
        change after clamping (``−100`` at qty 5 → state 0, event ``−5``; the requested
        value is kept in ``detail``).  False means «not applied» (duplicate dedupe,
        empty ref, zero delta, or nothing left to remove); real database errors raise.

        0.9.x: for ``section="upgrade"`` with ``rank=N`` the exact rank bucket
        (``ledger_upgrade_ranks``) and the aggregate change together; an unknown
        distribution (aggregate > 0 without rank rows) refuses a ranked change
        (False) instead of inventing a bucket.  ``rank=None`` on an upgrade
        changes the aggregate and invalidates the rank breakdown (deletes the
        ref's rank rows) — an honest «unknown ranks» after a manual/legacy edit.
        A rank on a non-upgrade section is ignored (rank stays NULL).
        """
        return self._add_event(
            section, ref, delta, reason, source, detail, dedupe, ts, resolved, rank
        )

    def _add_event(
        self,
        section: str,
        ref: str,
        delta: int,
        reason: str,
        source: str = "ee_log",
        detail: str = "",
        dedupe: Optional[str] = None,
        ts: Optional[float] = None,
        resolved: int = 1,
        rank: Optional[int] = None,
        op_id: Optional[int] = None,
    ) -> bool:
        """Internal add_event with an optional typed-operation link."""
        if not ref or not delta:
            return False
        when = float(self._clock() if ts is None else ts)
        rank_value: Optional[int] = None
        if section == "upgrade" and rank is not None:
            if isinstance(rank, bool):
                return False
            try:
                rank_value = int(rank)
            except (TypeError, ValueError):
                return False
            if rank_value < 0:
                return False
        with self.db.transaction():
            row = self.db.query_one(
                "SELECT qty FROM ledger_state WHERE section = ? AND ref = ?", (section, ref)
            )
            cur = _ledger_stored_int(row["qty"])[0] if row else 0
            requested = int(delta)
            if rank_value is not None:
                # Exact rank bucket: its rows are the source of truth for a known
                # distribution.  No rows at aggregate > 0 = unknown → refuse.
                dist: dict[int, int] = {}
                for r in self.db.query(
                    "SELECT rank, qty FROM ledger_upgrade_ranks WHERE ref = ?", (ref,)
                ):
                    try:
                        rk = int(r["rank"])
                        q = int(r["qty"] or 0)
                    except (TypeError, ValueError):
                        continue
                    if q > 0:
                        dist[rk] = q
                if dist:
                    if sum(dist.values()) != cur:
                        return False  # inconsistent book: never guess a bucket
                elif cur > 0:
                    return False  # unknown distribution: no bucket to change
                bucket = int(dist.get(rank_value, 0))
                new_bucket = max(0, bucket + requested)
                applied = new_bucket - bucket
                if applied == 0:
                    return False
                new_qty = cur + applied
                event_detail = detail
                if applied != requested:
                    note = f"запрошено: {requested}"
                    event_detail = f"{detail} · {note}".strip(" ·") if detail else note
                if not self._emit(
                    when, section, ref, applied, reason, source, event_detail,
                    dedupe, resolved, rank_value, op_id,
                ):
                    return False
                if new_bucket <= 0:
                    self.db.execute(
                        "DELETE FROM ledger_upgrade_ranks WHERE ref = ? AND rank = ?",
                        (ref, rank_value),
                    )
                else:
                    self.db.execute(
                        "INSERT OR REPLACE INTO ledger_upgrade_ranks "
                        "(ref, rank, qty, updated_at) VALUES (?, ?, ?, ?)",
                        (ref, rank_value, new_bucket, when),
                    )
                if new_qty <= 0:
                    written = self.db.execute(
                        "DELETE FROM ledger_state WHERE section = ? AND ref = ?", (section, ref)
                    )
                else:
                    written = self.db.execute(
                        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
                        "VALUES (?, ?, ?, ?)",
                        (section, ref, new_qty, when),
                    )
                if int(written or 0) <= 0:
                    raise LedgerError("ledger state was not updated")
                return True
            new_qty = max(0, cur + requested)
            applied = new_qty - cur
            if applied == 0:
                return False  # nothing to remove / clamped to the unchanged value
            event_detail = detail
            if applied != requested:
                note = f"запрошено: {requested}"
                event_detail = f"{detail} · {note}".strip(" ·") if detail else note
            # _emit checks the dedupe key under the same write lock.  False = duplicate:
            # return before touching ledger_state so the transaction commits nothing.
            if not self._emit(
                when, section, ref, applied, reason, source, event_detail,
                dedupe, resolved, op_id=op_id,
            ):
                return False
            if section == "upgrade":
                # Aggregate (rank-less) change: the exact breakdown can no longer
                # be trusted, so invalidate it (kept in the same transaction).
                self.db.execute("DELETE FROM ledger_upgrade_ranks WHERE ref = ?", (ref,))
            if new_qty <= 0:
                written = self.db.execute(
                    "DELETE FROM ledger_state WHERE section = ? AND ref = ?", (section, ref)
                )
            else:
                written = self.db.execute(
                    "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (section, ref, new_qty, when),
                )
            if int(written or 0) <= 0:
                raise LedgerError("ledger state was not updated")
        return True

    # ------------------------------------------------------------------ foundry jobs (per-order)
    @staticmethod
    def _job_dict(row: Mapping[str, Any], now: float) -> dict[str, Any]:
        completion_ms, broken = _ledger_stored_int(row.get("completion_ms"))
        if broken:
            completion_ms = 0
        status = str(row.get("status") or "")
        ready = (
            status == "pending"
            and completion_ms > 0
            and now * 1000.0 >= float(completion_ms)
        )
        claim_dedupe = row.get("claim_dedupe")
        return {
            "job_id": str(row.get("job_id") or ""),
            "blueprint_ref": str(row.get("blueprint_ref") or ""),
            "item_id": str(row.get("item_id") or ""),
            "item_id_known": bool(row.get("item_id_known")),
            "completion_ms": int(completion_ms),
            "status": status,
            "started_at": _stored_float_or_none(row.get("started_at")),
            "claimed_at": _stored_float_or_none(row.get("claimed_at")),
            "claimed_event_id": _stored_int_or_none(row.get("claimed_event_id")),
            "claim_dedupe": str(claim_dedupe) if claim_dedupe is not None else None,
            "closed_at": _stored_float_or_none(row.get("closed_at")),
            "source": str(row.get("source") or ""),
            "updated_at": _stored_float_or_none(row.get("updated_at")),
            # Informational only: completion never gates a claim.  0 = unknown.
            "ready": bool(ready),
        }

    def foundry_jobs(
        self, *, status: Optional[str] = None, blueprint_ref: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """Per-order foundry jobs, sorted by ``job_id``.

        ``status`` is ``pending``, ``claimed`` (a real claim or an authoritative
        detailed-snapshot completion) or ``closed`` (removed by an aggregate-only
        reconcile/legacy snapshot without claim evidence; ``closed_at`` is set and
        the claimed_* fields stay NULL).  ``ready`` is computed from the ledger
        clock: True for a pending job with a known completion at or before now
        (epoch ms).  It is informational — a job may be claimed before or after
        its completion time.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(str(status))
        if blueprint_ref is not None:
            clauses.append("blueprint_ref = ?")
            params.append(str(blueprint_ref))
        sql = "SELECT * FROM ledger_foundry_jobs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY job_id"
        now = float(self._clock())
        return [self._job_dict(row, now) for row in self.db.query(sql, tuple(params))]

    def foundry_job(self, job_id: Any) -> Optional[dict[str, Any]]:
        """One per-order foundry job by id, or ``None`` when it does not exist."""
        if not isinstance(job_id, str) or not job_id.strip():
            return None
        row = self.db.query_one(
            "SELECT * FROM ledger_foundry_jobs WHERE job_id = ?", (job_id.strip(),)
        )
        return self._job_dict(row, float(self._clock())) if row is not None else None

    def set_foundry_job_completion(
        self, job_id: Any, completion_ms: Any, *, ts: Any = None
    ) -> bool:
        """Change the informational completion of ONE pending job.

        ``completion_ms`` must be a non-bool int in ``0..2**63-1`` (0 = unknown).
        Only ``completion_ms``/``updated_at`` change and the book epoch is bumped in
        the same transaction.  Returns ``False`` for the same value (no bump); an
        unknown or already claimed job raises a :class:`FoundryJobError` subclass.
        """
        if not isinstance(job_id, str) or not job_id.strip():
            raise FoundryJobValidationError("job_id: нужна непустая строка")
        key = job_id.strip()
        value = _validate_foundry_job_int(completion_ms, "completion_ms")
        when = _ledger_event_ts(ts, self._clock, FoundryJobValidationError)
        with self.db.transaction():
            row = self.db.query_one(
                "SELECT status, completion_ms FROM ledger_foundry_jobs WHERE job_id = ?",
                (key,),
            )
            if row is None:
                raise FoundryJobValidationError("foundry job не найден")
            if str(row.get("status") or "") != "pending":
                raise FoundryJobError("менять время можно только у pending-заказа")
            current, _broken = _ledger_stored_int(row.get("completion_ms"))
            if current == value:
                return False
            written = self.db.execute(
                "UPDATE ledger_foundry_jobs SET completion_ms = ?, updated_at = ? "
                "WHERE job_id = ? AND status = 'pending'",
                (value, when, key),
            )
            if int(written or 0) <= 0:
                raise FoundryJobError("foundry job не обновлён")
            self._bump_revision()
        return True

    def _catalog_item_for_ref(self, ref: str) -> Optional[dict[str, Any]]:
        """Catalog ``items`` metadata (category/tags) for one product ref, if present.

        The ledger database normally carries the catalog tables.  A DB without an
        ``items`` table is fine (ref classification still applies); any other DB
        error propagates instead of being silently treated as "no metadata".
        """
        try:
            row = self.db.query_one(
                "SELECT category, tags_json FROM items WHERE game_ref = ? LIMIT 1",
                (ref,),
            )
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            return None
        if row is None:
            return None
        try:
            tags = json.loads(str(row.get("tags_json") or "[]"))
        except (TypeError, ValueError):
            tags = []
        return {
            "category": str(row.get("category") or ""),
            "tags": tags if isinstance(tags, list) else [],
        }

    def _claim_product(self, recipes: Any, blueprint_ref: str) -> tuple[str, int, str]:
        """Validated ``(result_ref, num, section)`` for a claim, or a validation error.

        ``section`` follows the actual inventory sections: built equipment
        (warframes, weapons, sentinels, pets, ...) is ``equip``; mods/arcanes in the
        Upgrades/RawUpgrades sections are ``upgrade``; Focus lenses, Skins and
        everything else are ``stack`` (the normalizer stores lenses in MiscItems and
        skins in FlavourItems).  A recipe's optional ``section`` metadata
        (``core.recipes.load_recipes`` adds it) wins when valid; otherwise the
        result-ref classifier runs with the catalog ``items`` metadata from this
        ledger's DB when available, then its ref-tree fallback.
        """
        if not isinstance(recipes, Mapping):
            raise FoundryJobValidationError("recipes: нужна карта рецептов")
        info = _recipe_for(recipes, blueprint_ref)
        if info is None:
            raise FoundryJobValidationError("recipes: рецепт для чертежа не найден")
        result = info.get("result")
        if not isinstance(result, str) or not result.strip():
            raise FoundryJobValidationError("recipes: result должен быть непустой строкой")
        num = info.get("num", 1)
        if isinstance(num, bool) or not isinstance(num, int) or num <= 0 or num > LEDGER_MAX_INT:
            raise FoundryJobValidationError("recipes: num должен быть целым числом > 0")
        try:
            from ..core.catalog import normalize_game_ref

            result_ref = normalize_game_ref(result)
        except Exception:  # noqa: BLE001
            result_ref = result.strip()
        if not result_ref:
            raise FoundryJobValidationError("recipes: result должен быть непустой строкой")
        section = info.get("section")
        if section not in ("stack", "equip", "upgrade"):
            from .normalizer import recipe_product_section

            section = recipe_product_section(
                result_ref, self._catalog_item_for_ref(result_ref)
            )
        return result_ref, int(num), str(section)

    def _claim_count(self, blueprint_ref: str) -> int:
        """Validate the aggregate pending pair for a claim BEFORE any write."""
        pending_raw, counts_raw, broken = self._foundry_raw()
        if blueprint_ref in broken:
            raise FoundryJobError("foundry aggregate повреждён; книга не изменена")
        if blueprint_ref not in counts_raw and blueprint_ref not in pending_raw:
            raise FoundryJobError("foundry aggregate для чертежа отсутствует; книга не изменена")
        if blueprint_ref in counts_raw:
            count = int(counts_raw[blueprint_ref])
        else:
            count = 1  # legacy pending-only pair means exactly one order
        if count < 1 or count > LEDGER_MAX_INT:
            raise FoundryJobError("foundry aggregate count недопустим; книга не изменена")
        completion = int(pending_raw.get(blueprint_ref, 0))
        if completion < 0 or completion > LEDGER_MAX_INT:
            raise FoundryJobError("foundry aggregate completion недопустим; книга не изменена")
        return count

    def claim_foundry_job(
        self,
        job_id: Any,
        *,
        recipes: Any = None,
        ts: Any = None,
        dedupe: Any = None,
    ) -> dict[str, Any]:
        """Claim ONE pending foundry job atomically (per-order completion).

        The job's blueprint aggregate is decremented by one (count 1 → both pending
        rows removed; count > 1 → ``pending_count`` - 1 and unknown completion 0),
        the product from ``recipes[blueprint_ref] = {result, num}`` is added through
        the normal add_event path (``reason="craft_claim"``, ``source="foundry_job"``,
        ``resolved=1``) and the job is marked ``claimed`` with the event id.  The
        product section follows the recipe metadata or the catalog/result-ref
        classifier: built equipment (warframes, weapons, sentinels, pets, ...) goes
        to ``equip`` like the normalizer stores it, mods/arcanes of the
        Upgrades/RawUpgrades sections go to ``upgrade`` (rank 0), and Focus lenses,
        Skins and everything else go to ``stack``.  The aggregate validation, state
        change, event and job update share one transaction; any fault rolls all of
        it back.
        A missing/invalid aggregate, missing recipe/product, unknown job or already
        claimed job raises a :class:`FoundryJobError` subclass and changes nothing.

        Completion time is informational: a claim is NOT gated on the clock.
        Replaying the call with the same ``dedupe`` after a successful claim returns
        ``{"created": False, "claimed": False, ...}`` without touching the book;
        any other call on the claimed job is a domain error.  With dedupe given the
        event gets the derived key ``foundry_job:{job_id}:{dedupe}``.
        """
        if not isinstance(job_id, str) or not job_id.strip():
            raise FoundryJobValidationError("job_id: нужна непустая строка")
        key = job_id.strip()
        dedupe_value: Optional[str] = None
        if dedupe is not None:
            if not isinstance(dedupe, str) or not dedupe.strip():
                raise FoundryJobValidationError("dedupe: нужна непустая строка или None")
            dedupe_value = dedupe.strip()
        when = _ledger_event_ts(ts, self._clock, FoundryJobValidationError)
        with self.db.transaction():
            row = self.db.query_one(
                "SELECT * FROM ledger_foundry_jobs WHERE job_id = ?", (key,)
            )
            if row is None:
                raise FoundryJobValidationError("foundry job не найден")
            status = str(row.get("status") or "")
            if status == "claimed":
                if dedupe_value is not None and row.get("claim_dedupe") == dedupe_value:
                    return {
                        "created": False,
                        "claimed": False,
                        "job_id": key,
                        "blueprint_ref": str(row.get("blueprint_ref") or ""),
                        "item_id": str(row.get("item_id") or ""),
                        "event_id": _stored_int_or_none(row.get("claimed_event_id")),
                        "job": self._job_dict(row, when),
                        "revision": self._revision(),
                        "ts": when,
                    }
                raise FoundryJobError("foundry job уже забран; книга не изменена")
            if status != "pending":
                raise FoundryJobError("foundry job в недопустимом статусе; книга не изменена")
            blueprint_ref = str(row.get("blueprint_ref") or "")
            if not blueprint_ref:
                raise FoundryJobError("foundry job без чертежа; книга не изменена")
            result_ref, num, section = self._claim_product(recipes, blueprint_ref)
            count = self._claim_count(blueprint_ref)
            # --- writes from here on: any failure must roll the whole claim back ---
            if count == 1:
                self.db.execute(
                    "DELETE FROM ledger_state WHERE section = 'pending' AND ref = ?",
                    (blueprint_ref,),
                )
                self.db.execute(
                    "DELETE FROM ledger_state WHERE section = 'pending_count' AND ref = ?",
                    (blueprint_ref,),
                )
            else:
                self.db.execute(
                    "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
                    "VALUES ('pending_count', ?, ?, ?)",
                    (blueprint_ref, count - 1, when),
                )
                # One timestamp cannot describe several independent orders.
                self.db.execute(
                    "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
                    "VALUES ('pending', ?, ?, ?)",
                    (blueprint_ref, 0, when),
                )
            label = result_ref.rsplit("/", 1)[-1]
            detail = f"крафт готов: {label} ×{num} · job {key}"
            event_dedupe = (
                f"{FOUNDRY_JOB_SOURCE}:{key}:{dedupe_value}" if dedupe_value else None
            )
            event_hi = self._journal_event_hi()
            applied = self._add_event(
                section,
                result_ref,
                num,
                "craft_claim",
                FOUNDRY_JOB_SOURCE,
                detail,
                event_dedupe,
                when,
                1,
                0 if section == "upgrade" else None,
            )
            if not applied:
                raise FoundryJobError("foundry product не записан; книга не изменена")
            event = self.db.query_one(
                "SELECT id FROM ledger_events WHERE id > ? AND reason = 'craft_claim' "
                "AND ref = ? ORDER BY id DESC LIMIT 1",
                (event_hi, result_ref),
            )
            event_id = _stored_int_or_none(event.get("id")) if event is not None else None
            if event_id is None:
                raise FoundryJobError("foundry claim event не записан; книга не изменена")
            written = self.db.execute(
                "UPDATE ledger_foundry_jobs SET status = 'claimed', claimed_at = ?, "
                "claimed_event_id = ?, claim_dedupe = ?, closed_at = NULL, updated_at = ? "
                "WHERE job_id = ? AND status = 'pending'",
                (when, event_id, dedupe_value, when, key),
            )
            if int(written or 0) <= 0:
                raise FoundryJobError("foundry job не забран; книга не изменена")
            claimed = self.db.query_one(
                "SELECT * FROM ledger_foundry_jobs WHERE job_id = ?", (key,)
            )
            if claimed is None:
                raise FoundryJobError("foundry job не забран; книга не изменена")
            job = self._job_dict(claimed, when)
            revision = self._revision()
            return {
                "created": True,
                "claimed": True,
                "job_id": key,
                "blueprint_ref": blueprint_ref,
                "item_id": job["item_id"],
                "section": section,
                "ref": result_ref,
                "qty": num,
                "event_id": event_id,
                "job": job,
                "revision": revision,
                "ts": when,
                "dedupe": dedupe_value,
            }

    @staticmethod
    def _normalized_ref(value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        try:
            from ..core.catalog import normalize_game_ref

            return normalize_game_ref(text)
        except Exception:  # noqa: BLE001
            return text

    def _claim_event_ids_by_blueprint(
        self, event_hi: int, recipes: Any, blueprint_refs: list[str]
    ) -> dict[str, int]:
        """Best-effort map blueprint → craft_claim event emitted by THIS snapshot.

        Only events with ``id > event_hi`` (created by the aggregate inference of
        this very apply_snapshot) whose normalized product ref matches the recipe
        result are linked.  Several absent orders of one blueprint may point at the
        single claim event the existing inference emits per blueprint ref.
        """
        wanted: dict[str, list[str]] = {}
        for blueprint in sorted(set(blueprint_refs)):
            info = _recipe_for(recipes, blueprint)
            if info is None:
                continue
            result = self._normalized_ref(info.get("result"))
            if not result:
                continue
            wanted.setdefault(result, []).append(blueprint)
        if not wanted:
            return {}
        found: dict[str, int] = {}
        for event in self.db.query(
            "SELECT id, ref FROM ledger_events "
            "WHERE id > ? AND reason = 'craft_claim' ORDER BY id",
            (int(event_hi),),
        ):
            ref = self._normalized_ref(event.get("ref"))
            if ref in wanted and ref not in found:
                event_id = _stored_int_or_none(event.get("id"))
                if event_id is not None:
                    found[ref] = event_id
        linked: dict[str, int] = {}
        for ref, event_id in found.items():
            for blueprint in wanted[ref]:
                linked[blueprint] = event_id
        return linked

    def _sync_foundry_jobs(
        self,
        rows: list[dict[str, Any]],
        *,
        when: float,
        source: str,
        recipes: Any,
        event_hi: int,
    ) -> None:
        """Sync ``ledger_foundry_jobs`` to the snapshot's authoritative order list."""
        incoming = {row["job_id"]: row for row in rows}
        existing = {
            str(row["job_id"]): row
            for row in self.db.query(
                "SELECT job_id, status, blueprint_ref FROM ledger_foundry_jobs"
            )
        }
        for job_id, row in incoming.items():
            previous = existing.get(job_id)
            if previous is None:
                self.db.execute(
                    "INSERT INTO ledger_foundry_jobs (job_id, blueprint_ref, item_id, "
                    "item_id_known, completion_ms, status, started_at, source, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
                    (
                        job_id,
                        row["blueprint_ref"],
                        row["item_id"],
                        1 if row["item_id_known"] else 0,
                        row["completion_ms"],
                        when,
                        source,
                        when,
                    ),
                )
            elif str(previous["status"]) == "pending":
                self.db.execute(
                    "UPDATE ledger_foundry_jobs SET blueprint_ref = ?, item_id = ?, "
                    "item_id_known = ?, completion_ms = ?, source = ?, updated_at = ? "
                    "WHERE job_id = ? AND status = 'pending'",
                    (
                        row["blueprint_ref"],
                        row["item_id"],
                        1 if row["item_id_known"] else 0,
                        row["completion_ms"],
                        source,
                        when,
                        job_id,
                    ),
                )
            else:
                # A previously claimed job id reappears in the authoritative live
                # snapshot: reopen it as a fresh pending order.  The old claim stays
                # in the journal; claimed_* bookkeeping and its claim key are cleared.
                self.db.execute(
                    "UPDATE ledger_foundry_jobs SET blueprint_ref = ?, item_id = ?, "
                    "item_id_known = ?, completion_ms = ?, status = 'pending', "
                    "started_at = ?, claimed_at = NULL, claimed_event_id = NULL, "
                    "claim_dedupe = NULL, closed_at = NULL, source = ?, updated_at = ? "
                    "WHERE job_id = ?",
                    (
                        row["blueprint_ref"],
                        row["item_id"],
                        1 if row["item_id_known"] else 0,
                        row["completion_ms"],
                        when,
                        source,
                        when,
                        job_id,
                    ),
                )
        gone = [
            job_id
            for job_id, previous in existing.items()
            if job_id not in incoming and str(previous["status"]) == "pending"
        ]
        if not gone:
            return
        targets = [str(existing[job_id]["blueprint_ref"] or "") for job_id in gone]
        linked = self._claim_event_ids_by_blueprint(event_hi, recipes, targets)
        for job_id in sorted(gone):
            blueprint_ref = str(existing[job_id]["blueprint_ref"] or "")
            self.db.execute(
                "UPDATE ledger_foundry_jobs SET status = 'claimed', claimed_at = ?, "
                "claimed_event_id = ?, claim_dedupe = NULL, closed_at = NULL, "
                "updated_at = ? WHERE job_id = ? AND status = 'pending'",
                (when, linked.get(blueprint_ref), when, job_id),
            )

    def _sync_jobs_to_aggregate(
        self,
        *,
        when: float,
        refs: Optional[Iterable[str]] = None,
        completion_overrides: Optional[Mapping[str, int]] = None,
    ) -> None:
        """Close pending jobs not backed by the aggregate pending count (same TX).

        Invariant: pending jobs per blueprint never exceed ``pending_count``.  Must
        be called AFTER the aggregate pending rows reached their final values and
        inside the caller's transaction.  A blueprint's canonical count is
        ``pending_count`` (legacy pending-only = 1); a count <= 0 closes every
        pending job for it.  Pending jobs are ordered oldest first by
        ``(started_at, job_id)``; at most ``count`` stay pending and the excess
        become ``closed`` — never ``claimed``, no ``ledger_events``, claim_* stays
        NULL, closed_at/updated_at = when.  With exactly one kept job, count == 1
        and a blueprint in ``completion_overrides``, that job's completion_ms and
        updated_at are set to the override (reconcile target completion / legacy
        snapshot aggregate).  Does not bump the book epoch — the caller's single
        bump covers the change.
        """
        wanted: Optional[set[str]] = None if refs is None else {str(ref) for ref in refs}
        pending_raw, counts_raw, _broken = self._foundry_raw()
        canonical = self._foundry_rows_from_raw(pending_raw, counts_raw)
        rows = self.db.query(
            "SELECT job_id, blueprint_ref, started_at FROM ledger_foundry_jobs "
            "WHERE status = 'pending'"
        )
        by_blueprint: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            blueprint_ref = str(row.get("blueprint_ref") or "")
            if wanted is not None and blueprint_ref not in wanted:
                continue
            by_blueprint.setdefault(blueprint_ref, []).append(row)
        overrides = completion_overrides or {}
        for blueprint_ref, jobs in by_blueprint.items():
            jobs.sort(key=_pending_job_order_key)
            count = int(canonical.get(blueprint_ref, {}).get("count", 0) or 0)
            keep = max(0, min(len(jobs), count))
            for row in jobs[keep:]:
                self.db.execute(
                    "UPDATE ledger_foundry_jobs SET status = 'closed', closed_at = ?, "
                    "claimed_at = NULL, claimed_event_id = NULL, claim_dedupe = NULL, "
                    "updated_at = ? WHERE job_id = ? AND status = 'pending'",
                    (when, when, row["job_id"]),
                )
            kept = jobs[:keep]
            if len(kept) == 1 and count == 1 and blueprint_ref in overrides:
                self.db.execute(
                    "UPDATE ledger_foundry_jobs SET completion_ms = ?, updated_at = ? "
                    "WHERE job_id = ? AND status = 'pending'",
                    (int(overrides[blueprint_ref]), when, kept[0]["job_id"]),
                )

    # ------------------------------------------------------------------ equipment instances (per-instance)
    @staticmethod
    def _instance_dict(row: Mapping[str, Any]) -> dict[str, Any]:
        xp, broken = _ledger_stored_int(row.get("xp"))
        if broken:
            xp = 0
        return {
            "game_ref": str(row.get("game_ref") or ""),
            "instance_id": str(row.get("instance_id") or ""),
            "section": str(row.get("section") or ""),
            "xp": int(xp),
            "first_seen": _stored_float_or_none(row.get("first_seen")),
            "last_seen": _stored_float_or_none(row.get("last_seen")),
            "source": str(row.get("source") or ""),
            "updated_at": _stored_float_or_none(row.get("updated_at")),
        }

    def equipment_instances(self, *, game_ref: Optional[str] = None) -> list[dict[str, Any]]:
        """Per-instance equipment rows, sorted by ``(game_ref, instance_id)``."""
        if game_ref is None:
            rows = self.db.query(
                "SELECT * FROM ledger_equipment_instances ORDER BY game_ref, instance_id"
            )
        else:
            rows = self.db.query(
                "SELECT * FROM ledger_equipment_instances WHERE game_ref = ? "
                "ORDER BY game_ref, instance_id",
                (str(game_ref),),
            )
        return [self._instance_dict(row) for row in rows]

    def set_equipment_xp(
        self, game_ref: Any, instance_id: Any, xp: Any, *, ts: Any = None
    ) -> bool:
        """Change XP of exactly ONE instance ``(game_ref, instance_id)``.

        ``xp`` must be a non-bool int in ``0..2**63-1``.  Unknown instances raise
        :class:`EquipmentInstanceError`; the same XP returns ``False`` with no
        revision bump.  A real change updates ``xp``/``updated_at`` and bumps the
        book epoch in the same transaction (a fault rolls both back).
        """
        if not isinstance(game_ref, str) or not game_ref.strip():
            raise EquipmentInstanceValidationError("game_ref: нужна непустая строка")
        if not isinstance(instance_id, str) or not instance_id.strip():
            raise EquipmentInstanceValidationError("instance_id: нужна непустая строка")
        key_game = game_ref.strip()
        key_instance = instance_id.strip()
        value = _validate_instance_int(xp, "xp")
        when = _ledger_event_ts(ts, self._clock, EquipmentInstanceValidationError)
        with self.db.transaction():
            row = self.db.query_one(
                "SELECT xp FROM ledger_equipment_instances "
                "WHERE game_ref = ? AND instance_id = ?",
                (key_game, key_instance),
            )
            if row is None:
                raise EquipmentInstanceError("equipment instance не найден; книга не изменена")
            current, _broken = _ledger_stored_int(row.get("xp"))
            if current == value:
                return False
            written = self.db.execute(
                "UPDATE ledger_equipment_instances SET xp = ?, updated_at = ? "
                "WHERE game_ref = ? AND instance_id = ?",
                (value, when, key_game, key_instance),
            )
            if int(written or 0) <= 0:
                raise EquipmentInstanceError("equipment instance не обновлён")
            self._bump_revision()
        return True

    def _sync_equipment_instances(
        self, rows: list[dict[str, Any]], *, when: float, source: str
    ) -> None:
        """Make ``ledger_equipment_instances`` exactly the snapshot's instance list."""
        incoming = {(row["game_ref"], row["instance_id"]): row for row in rows}
        existing = {
            (str(row["game_ref"]), str(row["instance_id"])): row.get("first_seen")
            for row in self.db.query(
                "SELECT game_ref, instance_id, first_seen FROM ledger_equipment_instances"
            )
        }
        for key, row in incoming.items():
            if key in existing:
                # first_seen stays frozen for a surviving (game_ref, instance_id) key.
                self.db.execute(
                    "UPDATE ledger_equipment_instances SET section = ?, xp = ?, "
                    "last_seen = ?, source = ?, updated_at = ? "
                    "WHERE game_ref = ? AND instance_id = ?",
                    (row["section"], row["xp"], when, source, when, key[0], key[1]),
                )
            else:
                self.db.execute(
                    "INSERT INTO ledger_equipment_instances (game_ref, instance_id, "
                    "section, xp, first_seen, last_seen, source, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        key[0],
                        key[1],
                        row["section"],
                        row["xp"],
                        when,
                        when,
                        source,
                        when,
                    ),
                )
        for key in existing:
            if key not in incoming:
                self.db.execute(
                    "DELETE FROM ledger_equipment_instances "
                    "WHERE game_ref = ? AND instance_id = ?",
                    key,
                )

    # ------------------------------------------------------------------ reading
    def to_snapshot(self) -> InventorySnapshot:
        """Восстановить :class:`InventorySnapshot` из состояния книги учёта."""
        from .normalizer import is_relic_ref

        st = self.state()
        meta = self._meta()
        stacks = dict(st.get("stack", {}))
        relic = {ref: int(cnt) for ref, cnt in stacks.items() if is_relic_ref(ref)}
        snap = InventorySnapshot()
        snap.source = "ledgerx"
        snap.stacks = stacks
        snap.equipment = dict(st.get("equip", {}))
        snap.upgrades = dict(st.get("upgrade", {}))
        # Only refs with rank rows have a known breakdown; everything else with a
        # positive upgrade aggregate stays unknown (absent from this dict).
        snap.upgrade_levels = {
            ref: {int(rk): int(q) for rk, q in dist.items() if int(q) > 0}
            for ref, dist in self._ranks().items()
            if dist and sum(int(q) for q in dist.values()) == int(snap.upgrades.get(ref, 0) or 0)
        }
        snap.mastery = dict(st.get("mastery", {}))
        snap.pending = dict(st.get("pending", {}))
        snap.pending_counts = dict(st.get("pending_count", {}))
        snap.relic_counts = relic
        snap.last_sync = meta.get("last_sync")
        try:
            snap.fetched_at = int(meta.get("fetched_at") or meta.get("ts") or 0) or None
        except (TypeError, ValueError):
            snap.fetched_at = None
        for key in ("credits", "ducats", "endo", "mastery_xp", "player_level"):
            value = meta.get(key)
            if value is not None:
                try:
                    setattr(snap, key, int(value))
                except (TypeError, ValueError):
                    pass
        # 0.9.x: platinum is the live wallet (snapshot anchor + pending operations),
        # never the last absolute snapshot.  The other scalars remain snapshot-only
        # and expose their snapshot time via ``scalars_as_of``.
        wallet = self._wallet_view(self._wallet(meta))
        snap.platinum = wallet["amount"]
        snap.platinum_as_of = (
            int(wallet["as_of"]) if wallet["as_of"] is not None else None
        )
        snap.platinum_source = str(wallet["source"] or "")
        snap.platinum_confidence = str(wallet["confidence"] or "")
        snap.wallet_conflict = bool(wallet.get("conflict"))
        try:
            snap.scalars_as_of = int(meta.get("ts")) if meta.get("ts") is not None else None
        except (TypeError, ValueError):
            snap.scalars_as_of = None
        # Stage 11: per-field provenance for the non-platinum scalars (the common
        # ``scalars_as_of`` watermark stays for backward compatibility only).
        prov_map = self._scalars_provenance(meta)
        snap.scalars_v1 = {}
        for field in SNAPSHOT_SCALARS:
            field_value = self._int_or_none(meta.get(field))
            if field_value is not None:
                snap.scalars_v1[field] = self._field_provenance(
                    meta, field, field_value, prov_map
                )
        if meta.get("avatar_id"):
            snap.avatar_id = str(meta["avatar_id"])
        try:
            snap.unmapped = int(meta.get("unmapped") or 0)
        except (TypeError, ValueError):
            snap.unmapped = 0
        # Per-order foundry jobs (pending only) and per-instance equipment.  An actual
        # tuple (possibly empty) is returned.  Pending orders are filtered to those
        # BACKED by the aggregate pending/pending_count rows: at most pending_count
        # oldest jobs per blueprint (same order as the aggregate sync).  This keeps
        # to_snapshot and a re-applied snapshot coherent even if the job table was
        # edited outside LedgerX.  Pending arrays use the normalizer's stable order.
        pending_backing = self._foundry_rows_from_raw(
            st.get("pending", {}), st.get("pending_count", {})
        )
        jobs_by_blueprint: dict[str, list[dict[str, Any]]] = {}
        for job in self.foundry_jobs(status="pending"):
            jobs_by_blueprint.setdefault(job["blueprint_ref"], []).append(job)
        backed_jobs: list[dict[str, Any]] = []
        for blueprint_ref, jobs in jobs_by_blueprint.items():
            count = int(pending_backing.get(blueprint_ref, {}).get("count", 0) or 0)
            if count <= 0:
                continue
            jobs.sort(key=_pending_job_order_key)
            backed_jobs.extend(jobs[:count])
        snap.pending_orders = tuple(
            PendingOrder(
                blueprint_ref=job["blueprint_ref"],
                job_id=job["job_id"],
                completion_ms=job["completion_ms"],
                item_id=job["item_id"],
                item_id_known=job["item_id_known"],
            )
            for job in sorted(
                backed_jobs, key=lambda item: (item["blueprint_ref"], item["job_id"])
            )
        )
        snap.equipment_instances = tuple(
            EquipmentInstance(
                game_ref=instance["game_ref"],
                instance_id=instance["instance_id"],
                section=instance["section"],
                xp=instance["xp"],
            )
            for instance in self.equipment_instances()
        )
        return snap

    def stats(self) -> dict[str, Any]:
        st = self.state()
        items = 0
        total = 0
        for section in COUNT_SECTIONS:
            for qty in st.get(section, {}).values():
                if qty > 0:
                    items += 1
                    total += int(qty)
        try:
            from .normalizer import is_relic_ref

            relics = sum(1 for ref, cnt in st.get("stack", {}).items() if cnt and is_relic_ref(ref))
        except Exception:  # noqa: BLE001
            relics = 0
        meta = self._meta()
        ev = self.db.query_one("SELECT COUNT(*) AS n, MAX(ts) AS last_ts FROM ledger_events") or {}
        unresolved = self.unresolved_count()
        return {
            "items": items,
            "total": total,
            "stacks": len(st.get("stack", {})),
            "relics": relics,
            "events": int(ev.get("n") or 0),
            "unresolved": unresolved,
            "last_event_ts": ev.get("last_ts"),
            "last_snapshot_ts": meta.get("ts"),
            "last_snapshot_source": meta.get("source"),
            "has_state": bool(items),
        }

    def has_data(self) -> bool:
        """True when any LedgerX table still holds data (state/events/plat/balance/operations/jobs/instances)."""
        for table in (
            "ledger_state",
            "ledger_events",
            "ledger_plat",
            "ledger_balance",
            "ledger_operations",
            "ledger_foundry_jobs",
            "ledger_equipment_instances",
        ):
            if self.db.query_one(f"SELECT 1 AS present FROM {table} LIMIT 1"):
                return True
        return False

    def seed_balance_from_meta(self) -> bool:
        """0.6.7: если истории баланса ещё нет — заложить точку из meta (последний снимок).

        The «empty history?» check and the insert are one transaction; DB errors raise
        instead of pretending that there was nothing to seed.
        """
        with self.db.transaction():
            if self.db.query_one("SELECT id FROM ledger_balance LIMIT 1"):
                return False
            meta = self._meta()
            plat = meta.get("platinum")
            if plat is None:
                return False
            ts = float(meta.get("ts") or self._clock())
            self.db.execute(
                "INSERT INTO ledger_balance (ts, balance, source) VALUES (?, ?, ?)",
                (ts, int(plat), "meta"),
            )
            self._bump_revision()
            return True

    def meta_get(self, key: str, default: Any = None) -> Any:
        return self._meta().get(str(key), default)

    def meta_set(self, key: str, value: Any) -> None:
        self._set_meta(**{str(key): value})

    def add_plat(
        self,
        delta: int,
        category: str = "trade",
        item: str = "",
        qty: int = 0,
        unit_price: int = 0,
        source: str = "wfmarket",
        note: str = "",
        ts: Optional[float] = None,
        dedupe: Optional[str] = None,
    ) -> int:
        """0.6.4: записать платиновую операцию (доход/расход) для будущего дневного отчёта.

        ``dedupe`` (stage 6): an optional idempotency key.  A repeated call with
        the same key is a pure no-op (returns 0, no ledger_plat row, no wallet
        pending delta); the check and the insert share one transaction.
        """
        return self._add_plat(
            delta, category, item, qty, unit_price, source, note, ts, dedupe
        )

    def _add_plat(
        self,
        delta: int,
        category: str = "trade",
        item: str = "",
        qty: int = 0,
        unit_price: int = 0,
        source: str = "wfmarket",
        note: str = "",
        ts: Optional[float] = None,
        dedupe: Optional[str] = None,
        op_id: Optional[int] = None,
    ) -> int:
        """Internal add_plat with an optional typed-operation link."""
        when = float(self._clock() if ts is None else ts)
        try:
            d = int(delta)
        except (TypeError, ValueError):
            return 0
        if d == 0:
            return 0
        with self.db.transaction():
            if dedupe:
                existing = self.db.query_one(
                    "SELECT id FROM ledger_plat WHERE dedupe = ? LIMIT 1", (dedupe,)
                )
                if existing:
                    return 0
            try:
                self.db.execute(
                    "INSERT INTO ledger_plat (ts, delta, category, item, qty, unit_price, "
                    "source, note, dedupe, op_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (when, d, str(category or "other"), str(item or ""), int(qty or 0),
                     int(unit_price or 0), str(source or ""), str(note or ""), dedupe,
                     None if op_id is None else int(op_id)),
                )
            except sqlite3.IntegrityError:
                # Only a real duplicate dedupe key is a no-op; any other integrity
                # failure (or a key that is not present) must propagate.
                if dedupe and self.db.query_one(
                    "SELECT id FROM ledger_plat WHERE dedupe = ? LIMIT 1", (dedupe,)
                ):
                    return 0
                raise
            # Same connection + same transaction + the lock held: this is *our* row id.
            row_id = int((self.db.query_one("SELECT last_insert_rowid() AS id") or {}).get("id") or 0)
            if row_id <= 0:
                raise LedgerError("platinum operation was not recorded")
            # 0.9.x: the transaction is itself a pending wallet delta until the next
            # snapshot proves whether it is already included in the absolute balance.
            wallet = self._wallet(self._meta())
            pending = list(wallet.get("pending") or [])
            pending.append(
                {
                    "id": row_id,
                    "delta": d,
                    "ts": when,
                    "source": str(source or ""),
                    "category": str(category or "other"),
                    "item": str(item or ""),
                }
            )
            wallet["pending"] = pending
            self._save_wallet(wallet)
            self._bump_revision()
            return row_id

    # ------------------------------------------------------------------ typed ledger operations
    def _validate_typed_state(
        self, inputs: list[dict[str, Any]], outputs: list[dict[str, Any]]
    ) -> None:
        """Check item lines against the *current* book before any write.

        Inputs are simulated first (in order) and must be covered by the quantity
        already in the book: an output of the same operation never funds its
        inputs.  Upgrade lines mirror ``add_event`` exactly: a ranked line needs
        a known, consistent rank distribution and its exact bucket; a rank-less
        line works on the aggregate and invalidates the breakdown.
        """
        all_lines = [*inputs, *outputs]
        agg: dict[tuple[str, str], int] = {}
        for section, ref in {(line["section"], line["ref"]) for line in all_lines}:
            row = self.db.query_one(
                "SELECT qty FROM ledger_state WHERE section = ? AND ref = ?", (section, ref)
            )
            agg[(section, ref)] = _ledger_stored_int(row["qty"])[0] if row else 0
        ranks: dict[str, dict[int, int]] = {}
        known: dict[str, bool] = {}
        upgrade_refs = {
            line["ref"] for line in all_lines if line["section"] == "upgrade"
        }
        for ref in upgrade_refs:
            dist: dict[int, int] = {}
            for row in self.db.query(
                "SELECT rank, qty FROM ledger_upgrade_ranks WHERE ref = ?", (ref,)
            ):
                try:
                    rank_key = int(row["rank"])
                    qty_value = int(row["qty"] or 0)
                except (TypeError, ValueError):
                    continue
                if qty_value > 0:
                    dist[rank_key] = qty_value
            ranks[ref] = dist
            total = agg.get(("upgrade", ref), 0)
            known[ref] = sum(dist.values()) == total and (total > 0 or not dist)
        for is_input, lines in ((True, inputs), (False, outputs)):
            for line in lines:
                section = line["section"]
                ref = line["ref"]
                qty = int(line["qty"])
                rank = line["rank"]
                key = (section, ref)
                delta = -qty if is_input else qty
                cur = agg.get(key, 0)
                if section != "upgrade":
                    if is_input and cur < qty:
                        raise TypedOperationValidationError(
                            "недостаточно доступного количества в секции %s" % section
                        )
                    agg[key] = cur + delta
                    continue
                if rank is None:
                    if is_input and cur < qty:
                        raise TypedOperationValidationError(
                            "недостаточно доступного количества upgrade (агрегат)"
                        )
                    agg[key] = cur + delta
                    ranks[ref] = {}
                    known[ref] = agg[key] == 0
                    continue
                if not known.get(ref, False):
                    raise TypedOperationValidationError(
                        "распределение рангов upgrade неизвестно или несогласовано"
                    )
                dist = ranks.setdefault(ref, {})
                bucket = int(dist.get(rank, 0))
                if is_input and bucket < qty:
                    raise TypedOperationValidationError(
                        "недостаточно доступного количества upgrade для ранга %d" % rank
                    )
                new_bucket = bucket + delta
                if new_bucket > 0:
                    dist[rank] = new_bucket
                else:
                    dist.pop(rank, None)
                agg[key] = cur + delta

    def record_operation(
        self,
        kind: str,
        *,
        inputs: Any = None,
        outputs: Any = None,
        platinum: int = 0,
        credits: int = 0,
        ducats: int = 0,
        endo: int = 0,
        note: str = "",
        dedupe: Optional[str] = None,
        ts: Optional[float] = None,
    ) -> dict[str, Any]:
        """Record one typed ledger operation (purchase/trade/npc/ducats/fusion/dissolve).

        ``inputs`` (consumed) and ``outputs`` (gained) are iterables of mappings
        ``{section, ref, qty[, rank]}`` (stack/equip/upgrade; rank only for
        upgrade).  The signed currency arguments are validated per kind.  One
        outer transaction writes the ``ledger_operations`` row first, then the
        stock/journal events, the optional platinum row + wallet pending delta,
        the non-platinum scalars with their ``scalars_v1`` provenance, the book
        epoch and finally the operation's ``revision``.  Any failure rolls the
        whole operation back.  All validation happens before the first write.

        A repeated non-NULL ``dedupe`` returns the stored operation with
        ``created=False`` and ``changed=False`` (no state/event/platinum/scalar/
        revision change).  A new operation returns ``created=True``,
        ``changed=True``, its ``revision`` (the book epoch after it), ``ts``,
        ``dedupe``, normalised ``inputs``/``outputs``, currency deltas, ``note``
        and the linked ``plat_id`` (or None).  Invalid kinds/lines/currencies,
        insufficient stock, a missing rank distribution or an unknown current
        scalar raise :class:`TypedOperationValidationError` and write nothing.
        """
        dedupe_key: Optional[str] = None
        if dedupe is not None:
            if not isinstance(dedupe, str):
                raise TypedOperationValidationError("dedupe: ожидается строка")
            dedupe_key = dedupe or None
        with self.db.transaction():
            # Idempotency wins: a known key returns the stored result unchanged.
            if dedupe_key is not None:
                existing = self.db.query_one(
                    "SELECT id, ts, kind, dedupe, payload, note, revision "
                    "FROM ledger_operations WHERE dedupe = ? LIMIT 1",
                    (dedupe_key,),
                )
                if existing is not None:
                    return self._operation_result(existing, created=False)
            if not isinstance(kind, str) or kind not in TYPED_OPERATION_KINDS:
                raise TypedOperationValidationError(
                    "kind: допустимо " + "/".join(TYPED_OPERATION_KINDS)
                )
            in_lines = _normalize_typed_lines(inputs, "inputs")
            out_lines = _normalize_typed_lines(outputs, "outputs")
            platinum_value = _typed_int(platinum, "platinum")
            credits_value = _typed_int(credits, "credits")
            ducats_value = _typed_int(ducats, "ducats")
            endo_value = _typed_int(endo, "endo")
            if note is None:
                note_text = ""
            elif isinstance(note, str):
                note_text = note
            else:
                raise TypedOperationValidationError("note: ожидается строка")
            try:
                when = float(self._clock() if ts is None else ts)
            except (TypeError, ValueError) as exc:
                raise TypedOperationValidationError("ts: ожидается число") from exc
            if not math.isfinite(when):
                raise TypedOperationValidationError("ts: недопустимое значение")
            _validate_typed_operation(
                kind, in_lines, out_lines,
                platinum_value, credits_value, ducats_value, endo_value,
            )
            payload = {
                "inputs": in_lines,
                "outputs": out_lines,
                "platinum": platinum_value,
                "credits": credits_value,
                "ducats": ducats_value,
                "endo": endo_value,
                "note": note_text,
            }
            payload_text = json.dumps(
                payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
            )
            meta = self._meta()
            scalar_deltas = {
                "credits": credits_value, "ducats": ducats_value, "endo": endo_value,
            }
            scalar_values: dict[str, int] = {}
            for field in _TYPED_SCALARS:
                if scalar_deltas[field] == 0:
                    continue
                current = self._int_or_none(meta.get(field))
                if current is None:
                    raise TypedOperationValidationError(
                        f"{field}: текущее значение неизвестно — дельта невозможна"
                    )
                scalar_values[field] = current + scalar_deltas[field]
            self._validate_typed_state(in_lines, out_lines)

            # The operation row comes first; every following row links to its id.
            self.db.execute(
                "INSERT INTO ledger_operations (ts, kind, dedupe, payload, note, revision) "
                "VALUES (?, ?, ?, ?, ?, 0)",
                (when, kind, dedupe_key, payload_text, note_text),
            )
            inserted = self.db.query_one("SELECT last_insert_rowid() AS id") or {}
            op_id = int(inserted.get("id") or 0)
            if op_id <= 0:
                raise LedgerError("typed ledger operation was not recorded")
            detail_base = f"typed operation #{op_id} ({kind})"
            if dedupe_key is not None:
                detail_base += f" · dedupe={dedupe_key}"
            event_index = 0
            for is_input, lines in ((True, in_lines), (False, out_lines)):
                for line in lines:
                    section = line["section"]
                    ref = line["ref"]
                    qty = int(line["qty"])
                    rank = line["rank"]
                    derived: Optional[str] = None
                    if dedupe_key is not None:
                        derived = (
                            f"typed:{dedupe_key}:ev:{event_index}:{section}:{ref}:"
                            f"{'-' if rank is None else rank}"
                        )
                    direction = "in" if is_input else "out"
                    applied = self._add_event(
                        section, ref, -qty if is_input else qty, kind,
                        source="typed",
                        detail=f"{detail_base} · line {event_index} {direction}",
                        dedupe=derived, ts=when, resolved=1, rank=rank, op_id=op_id,
                    )
                    if not applied:
                        raise LedgerError("typed ledger operation line was not applied")
                    event_index += 1
            plat_id: Optional[int] = None
            if platinum_value != 0:
                item_count = sum(int(line["qty"]) for line in in_lines) + sum(
                    int(line["qty"]) for line in out_lines
                )
                unit_price = 0
                if (
                    item_count > 0
                    and abs(platinum_value) % item_count == 0
                    and bool(in_lines) != bool(out_lines)
                ):
                    unit_price = abs(platinum_value) // item_count

                def _summary_line(prefix: str, line: Mapping[str, Any]) -> str:
                    rank_part = ""
                    if line["section"] == "upgrade" and line["rank"] is not None:
                        rank_part = f" r{int(line['rank'])}"
                    return f"{prefix} {line['ref']} x{int(line['qty'])}{rank_part}"

                item_summary = "; ".join(
                    [_summary_line("in", line) for line in in_lines]
                    + [_summary_line("out", line) for line in out_lines]
                )
                plat_dedupe = (
                    f"typed:{dedupe_key}:plat" if dedupe_key is not None else None
                )
                plat_id = self._add_plat(
                    platinum_value, category=kind, item=item_summary, qty=item_count,
                    unit_price=unit_price, source="typed", note=note_text, ts=when,
                    dedupe=plat_dedupe, op_id=op_id,
                )
                if plat_id <= 0:
                    raise LedgerError("typed operation platinum row was not recorded")
            if scalar_values:
                scalars_prov = self._scalars_provenance(meta)
                meta_updates: dict[str, Any] = {}
                for field, new_value in scalar_values.items():
                    meta_updates[field] = new_value
                    scalars_prov[field] = {
                        "as_of": float(when), "source": "typed", "confidence": "exact",
                    }
                meta_updates[SCALARS_META_KEY] = scalars_prov
                self._set_meta(**meta_updates)
            revision = self._bump_revision()
            updated = self.db.execute(
                "UPDATE ledger_operations SET revision = ? WHERE id = ?",
                (revision, op_id),
            )
            if int(updated or 0) != 1:
                raise LedgerError("typed ledger operation revision was not stored")
            return {
                "id": op_id,
                "kind": kind,
                "created": True,
                "changed": True,
                "revision": revision,
                "ts": when,
                "dedupe": dedupe_key,
                "note": note_text,
                "inputs": in_lines,
                "outputs": out_lines,
                "platinum": platinum_value,
                "credits": credits_value,
                "ducats": ducats_value,
                "endo": endo_value,
                "plat_id": plat_id,
            }

    @staticmethod
    def _operation_row(row: Mapping[str, Any]) -> dict[str, Any]:
        payload = _decode_typed_payload(row.get("payload"))
        result: dict[str, Any] = dict(payload)
        result.update({
            "id": int(row["id"]),
            "ts": row.get("ts"),
            "kind": str(row["kind"]),
            "dedupe": row.get("dedupe"),
            "revision": int(row["revision"] or 0),
        })
        if row.get("note") is not None:
            result["note"] = str(row.get("note") or "")
        for key, default in (
            ("inputs", []), ("outputs", []), ("platinum", 0),
            ("credits", 0), ("ducats", 0), ("endo", 0),
        ):
            result.setdefault(key, default)
        result.setdefault("note", "")
        return result

    def _operation_result(
        self, row: Mapping[str, Any], *, created: bool
    ) -> dict[str, Any]:
        result = self._operation_row(row)
        result["created"] = bool(created)
        result["changed"] = bool(created)
        return result

    def operations(self, limit: int = 50) -> list[dict[str, Any]]:
        """Typed operations newest first (limit clamped to 1..200 like events)."""
        try:
            limited = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            limited = 50
        rows = self.db.query(
            "SELECT id, ts, kind, dedupe, payload, note, revision "
            "FROM ledger_operations ORDER BY ts DESC, id DESC LIMIT ?",
            (limited,),
        )
        return [self._operation_row(row) for row in rows]

    def operation(self, op_id: Any) -> Optional[dict[str, Any]]:
        """One typed operation by id (payload flattened) or None."""
        if isinstance(op_id, bool):
            return None
        try:
            oid = int(op_id)
        except (TypeError, ValueError):
            return None
        if oid <= 0:
            return None
        row = self.db.query_one(
            "SELECT id, ts, kind, dedupe, payload, note, revision "
            "FROM ledger_operations WHERE id = ?",
            (oid,),
        )
        return self._operation_row(row) if row is not None else None

    def operation_events(self, op_id: Any) -> list[dict[str, Any]]:
        """Journal rows linked to one typed operation, in application order."""
        if isinstance(op_id, bool):
            return []
        try:
            oid = int(op_id)
        except (TypeError, ValueError):
            return []
        if oid <= 0:
            return []
        rows = self.db.query(
            "SELECT id, ts, section, ref, delta, reason, source, detail, rank, op_id "
            "FROM ledger_events WHERE op_id = ? ORDER BY id ASC",
            (oid,),
        )
        return [dict(row) for row in rows]

    def plat_tx(self, limit: int = 100) -> list[dict[str, Any]]:
        try:
            lim = max(1, min(1000, int(limit)))
        except (TypeError, ValueError):
            lim = 100
        rows = self.db.query(
            "SELECT id, ts, delta, category, item, qty, unit_price, source, note "
            "FROM ledger_plat ORDER BY ts DESC, id DESC LIMIT ?",
            (lim,),
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ cheap aggregates (Stage 7)
    def earned_in_periods(self, now: Optional[float] = None) -> dict[str, int]:
        """SQL-only earned totals for today/week/month (no full report scan).

        Mirrors ``platinum_report()[key]["earned"]``: positive deltas whose ts
        lies in ``[period_start, ts_now + 1.0)``.  Used by goal notifications so
        the UI thread never runs the Python report scan.
        """
        ts_now = float(self._clock() if now is None else now)
        _, day_start, week_start, month_start = _platinum_period_starts(ts_now)
        end = ts_now + 1.0
        window_start = min(day_start, week_start, month_start)
        row = self.db.query_one(
            "SELECT "
            "COALESCE(SUM(CASE WHEN delta > 0 AND ts >= ? AND ts < ? THEN delta ELSE 0 END), 0) AS today, "
            "COALESCE(SUM(CASE WHEN delta > 0 AND ts >= ? AND ts < ? THEN delta ELSE 0 END), 0) AS week, "
            "COALESCE(SUM(CASE WHEN delta > 0 AND ts >= ? AND ts < ? THEN delta ELSE 0 END), 0) AS month "
            "FROM ledger_plat WHERE ts >= ? AND ts < ?",
            (
                float(day_start), end,
                float(week_start), end,
                float(month_start), end,
                float(window_start), end,
            ),
        ) or {}
        return {
            "today": int(row.get("today") or 0),
            "week": int(row.get("week") or 0),
            "month": int(row.get("month") or 0),
        }

    def plat_range_summary(self, from_ts: float, to_ts: float) -> dict[str, int]:
        """SQL aggregate over ``ledger_plat`` in ``[from_ts, to_ts)``.

        ``earned`` — sum of positive deltas, ``count`` — number of operations
        (both income and expenses).  Used by the daily report notice.
        """
        row = self.db.query_one(
            "SELECT COALESCE(SUM(CASE WHEN delta > 0 THEN delta ELSE 0 END), 0) AS earned, "
            "COUNT(*) AS n FROM ledger_plat WHERE ts >= ? AND ts < ?",
            (float(from_ts), float(to_ts)),
        ) or {}
        return {"earned": int(row.get("earned") or 0), "count": int(row.get("n") or 0)}

    # ------------------------------------------------------------------ 0.6.6/0.6.7: отчётность по платине
    def platinum_report(
        self,
        now: Optional[float] = None,
        *,
        days: int = 14,
    ) -> dict[str, Any]:
        """0.6.6/0.6.7: сводка по платине из ``ledger_plat`` + баланс из ``ledger_balance``.

        День — локальные сутки (00:00 → сейчас), неделя — с понедельника, месяц — с 1-го числа.
        В каждом периоде: earned/spent/net/count/income_count/avg_check/categories/top +
        balance_start/balance_end/balance_delta/unexplained.  Плюс series (по дням), recent,
        stats: avg_check_month, best_sale, best_day, streak, best_streak.
        """
        import datetime as _dt

        ts_now = float(self._clock() if now is None else now)
        d, day_start, week_start, month_start = _platinum_period_starts(ts_now)

        rows = self.db.query(
            "SELECT id, ts, delta, category, item, qty, unit_price, source, note "
            "FROM ledger_plat ORDER BY ts DESC, id DESC"
        )
        tx = [dict(r) for r in rows]

        bal_rows = self.db.query("SELECT ts, balance, source FROM ledger_balance ORDER BY ts, id")
        balances = [
            {"ts": float(b.get("ts") or 0), "balance": int(b.get("balance") or 0)}
            for b in bal_rows
        ]

        def _bal_at(ts_limit: float) -> Optional[int]:
            last: Optional[int] = None
            for b in balances:
                if b["ts"] <= ts_limit:
                    last = int(b["balance"])
                else:
                    break
            return last

        def _agg(from_ts: float, to_ts: float) -> dict[str, Any]:
            sel = [r for r in tx if from_ts <= float(r.get("ts") or 0) < to_ts]
            earned = sum(int(r["delta"]) for r in sel if int(r.get("delta") or 0) > 0)
            spent = -sum(int(r["delta"]) for r in sel if int(r.get("delta") or 0) < 0)
            income_count = sum(1 for r in sel if int(r.get("delta") or 0) > 0)
            expense_count = sum(1 for r in sel if int(r.get("delta") or 0) < 0)
            cats: dict[str, int] = {}
            exp_cats: dict[str, int] = {}
            items: dict[str, dict[str, Any]] = {}
            for r in sel:
                dlt = int(r.get("delta") or 0)
                cat = str(r.get("category") or "other")
                if dlt < 0:
                    exp_cats[cat] = exp_cats.get(cat, 0) + (-dlt)
                    continue
                if dlt <= 0:
                    continue
                cats[cat] = cats.get(cat, 0) + dlt
                name = str(r.get("item") or "?")
                it = items.setdefault(name, {"name": name, "total": 0, "qty": 0, "count": 0})
                it["total"] += dlt
                it["qty"] += int(r.get("qty") or 0)
                it["count"] += 1
            top = sorted(items.values(), key=lambda x: (-x["total"], x["name"]))[:5]
            b0 = _bal_at(from_ts)
            b1 = _bal_at(ts_now + 1.0)
            partial = False
            b0_ts = from_ts
            if b0 is None and balances:
                # 0.6.7: нет снимка до начала периода — берём самый ранний снимок внутри
                # (баланс «с первого известного снимка», partial=True).
                first = next((b for b in balances if b["ts"] <= ts_now + 1.0), None)
                if first is not None:
                    b0 = int(first["balance"])
                    b0_ts = float(first["ts"])
                    partial = True
            w_earned = 0
            w_spent = 0
            if b0 is None or b1 is None:
                bal_delta = None
                unexplained = None
            else:
                bal_delta = b1 - b0
                # 0.6.10/0.7.0: окно баланса — с первого известного снимка (partial) или с начала
                # периода; «учтено» и «неучтено» считаются по ТОМУ ЖЕ окну (цифры сходятся).
                win_from = b0_ts if partial else from_ts
                win = [r for r in tx if win_from <= float(r.get("ts") or 0) < ts_now + 1.0]
                w_earned = sum(int(r["delta"]) for r in win if int(r.get("delta") or 0) > 0)
                w_spent = -sum(int(r["delta"]) for r in win if int(r.get("delta") or 0) < 0)
                unexplained = bal_delta - (w_earned - w_spent)
            return {
                "from": from_ts,
                "to": to_ts,
                "earned": earned,
                "spent": spent,
                "net": earned - spent,
                "count": len(sel),
                "income_count": income_count,
                "expense_count": expense_count,
                "avg_check": round(earned / income_count, 1) if income_count else 0.0,
                "categories": cats,
                "expense_categories": exp_cats,
                "top": top,
                "balance_start": b0,
                "balance_end": b1,
                "balance_delta": bal_delta,
                "balance_partial": partial,
                "balance_from_ts": (b0_ts if b0 is not None else None),
                "balance_earned": w_earned,
                "balance_spent": w_spent,
                "unexplained": unexplained,
            }

        today = _agg(day_start, ts_now + 1.0)
        week = _agg(week_start, ts_now + 1.0)
        month = _agg(month_start, ts_now + 1.0)
        alltime = _agg(0.0, ts_now + 1.0)
        # 0.6.10: сколько дней периода уже прошло (для «в среднем …/день»).
        today["elapsed_days"] = 1
        week["elapsed_days"] = max(1, d.weekday() + 1)
        month["elapsed_days"] = max(1, d.day)

        # серия по дням (14 дней по умолчанию)
        try:
            nd = max(1, min(90, int(days)))
        except (TypeError, ValueError):
            nd = 14
        series: list[dict[str, Any]] = []
        for i in range(nd - 1, -1, -1):
            dd = d - _dt.timedelta(days=i)
            nxt = dd + _dt.timedelta(days=1)
            start = time.mktime((dd.year, dd.month, dd.day, 0, 0, 0, 0, 0, -1))
            end = time.mktime((nxt.year, nxt.month, nxt.day, 0, 0, 0, 0, 0, -1))
            sel = [r for r in tx if start <= float(r.get("ts") or 0) < end]
            series.append(
                {
                    "day": dd.strftime("%d.%m"),
                    "ts": start,
                    "earned": sum(int(r["delta"]) for r in sel if int(r.get("delta") or 0) > 0),
                    "spent": -sum(int(r["delta"]) for r in sel if int(r.get("delta") or 0) < 0),
                }
            )

        # 0.6.7: рекорды и серии
        by_day: dict[Any, int] = {}
        for r in tx:
            dlt = int(r.get("delta") or 0)
            if dlt <= 0:
                continue
            try:
                dd = _dt.date.fromtimestamp(float(r.get("ts") or 0))
            except Exception:  # noqa: BLE001
                continue
            by_day[dd] = by_day.get(dd, 0) + dlt
        best_day = None
        if by_day:
            bd_date, bd_earned = max(by_day.items(), key=lambda kv: (kv[1], -kv[0].toordinal()))
            best_day = {
                "day": bd_date.strftime("%d.%m"),
                "date": bd_date.strftime("%Y-%m-%d"),
                "earned": int(bd_earned),
            }
        # текущая серия: считаем от сегодня (или вчера, если сегодня ещё не продано)
        streak = 0
        cur = d if by_day.get(d, 0) > 0 else d - _dt.timedelta(days=1)
        while by_day.get(cur, 0) > 0:
            streak += 1
            cur -= _dt.timedelta(days=1)
        best_streak = 0
        run = 0
        prev: Any = None
        for dd in sorted(by_day):
            run = run + 1 if (prev is not None and (dd - prev).days == 1) else 1
            best_streak = max(best_streak, run)
            prev = dd
        best_sale = None
        for r in tx:
            dlt = int(r.get("delta") or 0)
            if dlt > 0 and (best_sale is None or dlt > int(best_sale.get("delta") or 0)):
                best_sale = {
                    "delta": dlt,
                    "item": str(r.get("item") or "?"),
                    "ts": float(r.get("ts") or 0),
                }

        # 0.9.x: ``balance_now`` is the live wallet (anchor + pending operations);
        # the per-period ``balance_start/end`` fields stay the snapshot reconciliation
        # from ledger_balance, so existing report math is untouched.
        wallet = self._wallet_view(self._wallet())
        conflict = wallet.get("conflict")
        return {
            "ts": ts_now,
            "today": today,
            "week": week,
            "month": month,
            "all_time": alltime,
            "series": series,
            "recent": tx[:20],
            "has_data": bool(tx),
            "balance_now": wallet["amount"],
            "balance_now_as_of": wallet["as_of"],
            "balance_now_source": wallet["source"],
            "balance_now_confidence": wallet["confidence"],
            "wallet": wallet,
            "wallet_conflict": bool(conflict),
            "wallet_conflict_reason": (
                str(conflict.get("reason") or "") if isinstance(conflict, Mapping) else ""
            ),
            "stats": {
                "avg_check_month": month["avg_check"],
                "best_sale": best_sale,
                "best_day": best_day,
                "streak": streak,
                "best_streak": best_streak,
            },
        }

    def events(self, limit: int = 20) -> list[dict[str, Any]]:
        try:
            limited = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            limited = 20
        rows = self.db.query(
            "SELECT id, ts, section, ref, delta, reason, source, detail, rank "
            "FROM ledger_events ORDER BY ts DESC, id DESC LIMIT ?",
            (limited,),
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ 0.7.0: сверка / ручные правки
    def unresolved(self, limit: int = 30) -> list[dict[str, Any]]:
        """Расхождения со снимком, которые пользователь ещё не объяснил."""
        try:
            limited = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            limited = 30
        rows = self.db.query(
            "SELECT id, ts, section, ref, delta, reason, source, detail, rank "
            "FROM ledger_events WHERE resolved = 0 ORDER BY ts DESC, id DESC LIMIT ?",
            (limited,),
        )
        return [dict(r) for r in rows]

    def unresolved_count(self) -> int:
        """Unexplained reconcile rows.  A database error raises — it is not «0 rows»."""
        return int(
            (self.db.query_one("SELECT COUNT(*) AS n FROM ledger_events WHERE resolved = 0") or {}).get("n") or 0
        )

    def resolve_positive_backlog(self) -> int:
        """0.7.1: старые «плюсы» в очереди сверки → приход (drop), resolved=1."""
        with self.db.transaction():
            moved = int(
                self.db.execute(
                    "UPDATE ledger_events SET resolved = 1, reason = 'drop', "
                    "detail = 'приход (лут/награда)' "
                    "WHERE resolved = 0 AND delta > 0 AND reason = 'snapshot'"
                ) or 0
            )
            if moved > 0:
                self._bump_revision()
            return moved

    def resolve_event(self, event_id: int, reason: str = "", detail: str = "") -> bool:
        """0.7.0: пользователь объяснил расхождение (крафт/продажа/трейд/…) — снять из «Сверки»."""
        try:
            eid = int(event_id)
        except (TypeError, ValueError):
            return False
        with self.db.transaction():
            row = self.db.query_one("SELECT id, detail FROM ledger_events WHERE id = ?", (eid,))
            if not row:
                return False
            new_reason = str(reason or "").strip() or "other"
            old_detail = str(row.get("detail") or "")
            new_detail = (old_detail + " · подтверждено").strip(" ·")
            if detail:
                new_detail = detail
            changed = self.db.execute(
                "UPDATE ledger_events SET resolved = 1, reason = ?, detail = ? WHERE id = ?",
                (new_reason, new_detail, eid),
            )
            if int(changed or 0) > 0:
                self._bump_revision()
                return True
            return False

    def consume_deficits(
        self,
        ref: str,
        units: int,
        *,
        reason: str = "sale",
        detail: str = "",
        source: str = "wfmarket",
        rank: Optional[int] = None,
    ) -> int:
        """0.6.11: объяснить продажу очередью недостач ref (FIFO, старые первыми).

        0.9.x: explanation only.  Real WFM/manual sales no longer call this: they
        decrement ``ledger_state`` at once via ``add_event``.  Old unresolved snapshot
        deficits stay in the queue for this separate explanation/reconciliation and
        never block a new write-off.

        Списывает до ``units`` штук:
        - недостача ≤ остатка → ``resolve_event`` (полностью объяснена);
        - недостача больше остатка → её ``delta`` уменьшается на остаток (остаётся в «Сверке»),
          а объяснённая часть пишется resolved-событием reason БЕЗ изменения ``ledger_state``
          (снимок уже списал эти штуки).
        0.9.x: ``rank`` restricts the FIFO queue to deficit events of that exact
        rank (``None`` = only rank-less aggregate events).  A ranked sale never
        explains another rank's deficit; a partially explained event keeps its
        rank on the new resolved sale row.

        Возвращает число объяснённых штук (0..units).  Весь проход — одна транзакция:
        исключение на любом шаге откатывает и уже снятые, и частично изменённые
        недостачи; ошибки БД не превращаются в «0 объяснено».
        """
        try:
            left = int(units)
        except (TypeError, ValueError):
            return 0
        if left <= 0 or not ref:
            return 0
        rank_value: Optional[int] = None
        if rank is not None:
            if isinstance(rank, bool):
                return 0
            try:
                rank_value = int(rank)
            except (TypeError, ValueError):
                return 0
            if rank_value < 0:
                return 0
        explained = 0
        when = float(self._clock())
        with self.db.transaction():
            rows = self.db.query(
                "SELECT id, ts, section, delta, rank FROM ledger_events "
                "WHERE resolved = 0 AND delta < 0 AND ref = ? AND rank IS ? "
                "ORDER BY ts ASC, id ASC",
                (ref, rank_value),
            )
            for row in rows:
                if left <= 0:
                    break
                try:
                    mag = abs(int(row.get("delta") or 0))
                except (TypeError, ValueError):
                    continue
                if mag <= 0:
                    continue
                if mag <= left:
                    if not self.resolve_event(int(row["id"]), reason, detail):
                        raise LedgerError("deficit event could not be resolved")
                    left -= mag
                    explained += mag
                else:
                    changed = self.db.execute(
                        "UPDATE ledger_events SET delta = ? WHERE id = ? AND resolved = 0",
                        (-(mag - left), int(row["id"])),
                    )
                    if int(changed or 0) <= 0:
                        raise LedgerError("deficit event was not updated")
                    self._emit_required(
                        when,
                        str(row.get("section") or "stack"),
                        ref,
                        -left,
                        reason,
                        source,
                        detail,
                        resolved=1,
                        rank=row.get("rank"),
                    )
                    explained += left
                    left = 0
        return explained

    def set_qty(self, ref: str, qty: int, section: str = "stack", detail: str = "") -> bool:
        """0.7.0: ручная правка количества (событие manual с дельтой до нужного числа).

        An aggregate ``section="upgrade"`` edit changes the total with rank=None,
        which invalidates the ref's exact rank breakdown (unknown ranks) instead
        of leaving a stale distribution that no longer sums to the aggregate.
        """
        if not ref:
            return False
        try:
            want = max(0, int(qty))
        except (TypeError, ValueError):
            return False
        # The read and the delta-event update are one transaction: a concurrent
        # add_event cannot slip between «what is stored now?» and «write the diff».
        with self.db.transaction():
            row = self.db.query_one(
                "SELECT qty FROM ledger_state WHERE section = ? AND ref = ?", (section, ref)
            )
            cur = _ledger_stored_int(row["qty"])[0] if row else 0
            delta = want - cur
            if delta == 0:
                return True
            return self.add_event(
                section, ref, delta, "manual", "manual", detail or "ручная правка", resolved=1
            )

    # ------------------------------------------------------------------ stage 8: manual stack reconcile
    def _stack_rows(self) -> dict[str, int]:
        """Current positive ``stack`` rows: the only state a stack reconcile may touch."""
        out: dict[str, int] = {}
        for row in self.db.query("SELECT ref, qty FROM ledger_state WHERE section = 'stack'"):
            try:
                qty = int(row["qty"] or 0)
            except (TypeError, ValueError, OverflowError):
                qty = 0
            if qty > 0:
                out[str(row["ref"])] = qty
        return out

    def _stack_event_hi(self) -> int:
        row = self.db.query_one(
            "SELECT COALESCE(MAX(id), 0) AS hi FROM ledger_events WHERE section = 'stack'"
        )
        return int(row["hi"] or 0) if row else 0

    @staticmethod
    def _stack_reconcile_revision(meta: Mapping[str, Any]) -> int:
        raw = meta.get(STACK_RECONCILE_META_KEY)
        if not isinstance(raw, Mapping):
            return 0
        value = raw.get("revision")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return 0
        return int(value)

    @staticmethod
    def _validate_stack_reconcile_int(value: Any, label: str, maximum: Optional[int]) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise StackReconcileValidationError(f"{label}: нужно целое число")
        if value < 0:
            raise StackReconcileValidationError(f"{label}: отрицательное количество недопустимо")
        if maximum is not None and value > maximum:
            raise StackReconcileValidationError(
                f"{label}: больше допустимого максимума {maximum}"
            )
        return int(value)

    def stack_reconcile_token(self) -> dict[str, Any]:
        """Consistent read token for a manual stack reconciliation session.

        ``rows`` is the immutable snapshot of the positive ``stack`` rows (only the
        stack section, other sections are never part of the token), ``event_hi`` is
        the stack-event high-water mark (max ledger_events.id for section='stack')
        and ``revision`` is the last confirmation revision.  All three are read in
        one transaction so the token is internally consistent.  The token is
        single-session: a newer token or any successful reconcile invalidates it.

        ``epoch`` is the shared monotonic book epoch (stage 9).  It is optional
        for compatibility: when the caller passes it back to
        :meth:`reconcile_stack`, ANY book change (another section, an event-less
        snapshot, ``clear()``) invalidates the token as well — the stack's own
        ``revision`` remains its local confirmation counter.
        """
        with self.db.transaction():
            rows = self._stack_rows()
            event_hi = self._stack_event_hi()
            revision = self._stack_reconcile_revision(self._meta())
            epoch = self._revision()
        return {
            "rows": rows,
            "event_hi": int(event_hi),
            "revision": int(revision),
            "epoch": int(epoch),
            "session_id": uuid.uuid4().hex,
        }

    def stack_reconcile_status(self) -> Optional[dict[str, Any]]:
        """Last valid manual stack confirmation, or ``None`` when there is none.

        The record covers ONLY the ``stack`` section at ``confirmed_at``; later
        stack events may have changed the book since then, and mods/equipment/
        foundry/currencies were never checked by this confirmation.
        """
        raw = self._meta().get(STACK_RECONCILE_META_KEY)
        if not isinstance(raw, Mapping):
            return None
        if raw.get("scope") != "stack" or raw.get("source") != STACK_RECONCILE_SOURCE:
            return None
        try:
            confirmed = float(raw.get("confirmed_at"))
        except (TypeError, ValueError):
            return None
        try:
            checked = max(0, int(raw.get("checked_count") or 0))
            changed = max(0, int(raw.get("changed_count") or 0))
        except (TypeError, ValueError):
            checked, changed = 0, 0
        rev = raw.get("revision")
        out: dict[str, Any] = {
            "confirmed_at": confirmed,
            "scope": "stack",
            "source": STACK_RECONCILE_SOURCE,
            "checked_count": checked,
            "changed_count": changed,
            "revision": rev if isinstance(rev, int) and not isinstance(rev, bool) else 0,
        }
        if raw.get("session_id"):
            out["session_id"] = str(raw.get("session_id"))
        return out

    def reconcile_stack(
        self,
        expected_rows: Mapping[str, int],
        targets: Mapping[str, int],
        event_hi: int,
        detail: str = "",
        session_id: str = "",
        revision: int = 0,
        epoch: Optional[int] = None,
    ) -> dict[str, Any]:
        """Atomically reconcile the ``stack`` section with manually checked quantities.

        Optimistic concurrency: under one outer ``BEGIN IMMEDIATE`` transaction the
        current positive stack map, the stack-event high-water mark and the confirm
        revision are re-read.  Any mismatch with the token (``expected_rows``,
        ``event_hi``, ``revision``, and ``epoch`` when supplied) raises
        :class:`StackReconcileConflict` and leaves state/events/meta/wallet
        untouched.  ``epoch`` is the optional shared book epoch from
        :meth:`stack_reconcile_token`: with it any book change (other sections,
        event-less snapshots, ``clear()``) invalidates the token too.  Only refs
        present in ``targets`` are
        changed; target 0 deletes the row, a new ref with target > 0 is added, and
        refs missing from ``targets`` stay as they are.  Quantities are plain
        non-negative ints up to ``STACK_RECONCILE_MAX_QTY``; an existing stack above
        that limit may keep (or reduce) its current quantity, so large values are
        never silently clamped.  Every real difference is a
        regular ``manual`` event with ``source="manual_reconcile"`` and
        ``resolved=1`` (delta = target - current).  A no-op still records the
        confirmation, without events.  ``add_event`` returning False for a required
        change aborts (and rolls back) the whole reconcile.  Only ``ledger_state``
        stack rows, stack ``ledger_events`` and the ``ledger_meta`` confirmation
        are written; pending/pending_count, upgrades/ranks, equipment, scalars,
        wallet, platinum history, ``inventory_*`` and ``wf_*`` are never touched.
        """
        if not isinstance(expected_rows, Mapping) or not isinstance(targets, Mapping):
            raise StackReconcileValidationError("строки и цели должны быть словарями")
        expected: dict[str, int] = {}
        for ref, qty in expected_rows.items():
            if not isinstance(ref, str) or not ref:
                raise StackReconcileValidationError("ожидаемая строка без ссылки на предмет")
            value = self._validate_stack_reconcile_int(qty, str(ref), None)
            if value > 0:
                expected[ref] = value
        wanted: dict[str, int] = {}
        for ref, qty in targets.items():
            if not isinstance(ref, str) or not ref:
                raise StackReconcileValidationError("цель без ссылки на предмет")
            # Never force an existing huge stack down: keeping it (or reducing it)
            # stays valid even when the current quantity is above the UI limit.
            ceiling = max(STACK_RECONCILE_MAX_QTY, expected.get(ref, 0))
            wanted[ref] = self._validate_stack_reconcile_int(
                qty, str(ref), ceiling
            )
        hi = self._validate_stack_reconcile_int(event_hi, "event_hi", None)
        rev = self._validate_stack_reconcile_int(revision, "revision", None)
        ep = (
            None
            if epoch is None
            else self._validate_stack_reconcile_int(epoch, "epoch", None)
        )
        sid = "" if session_id is None else str(session_id)
        when = float(self._clock())
        with self.db.transaction():
            current = self._stack_rows()
            cur_hi = self._stack_event_hi()
            stored_rev = self._stack_reconcile_revision(self._meta())
            stored_epoch = self._revision()
            if (
                current != expected
                or cur_hi != hi
                or stored_rev != rev
                or (ep is not None and stored_epoch != ep)
            ):
                raise StackReconcileConflict(
                    "учёт изменился после открытия сверки — обновите данные и проверьте снова"
                )
            event_detail = str(detail) if detail else "ручная сверка стеков"
            changed = 0
            for ref, target in wanted.items():
                cur = current.get(ref, 0)
                delta = target - cur
                if delta == 0:
                    continue
                applied = self.add_event(
                    "stack",
                    ref,
                    delta,
                    "manual",
                    STACK_RECONCILE_SOURCE,
                    detail=event_detail,
                    resolved=1,
                )
                if not applied:
                    raise StackReconcileError(
                        f"изменение по «{ref}» не применено — сверка отменена"
                    )
                changed += 1
            confirmation: dict[str, Any] = {
                "confirmed_at": when,
                "scope": "stack",
                "source": STACK_RECONCILE_SOURCE,
                "checked_count": len(expected),
                "changed_count": changed,
                "revision": rev + 1,
            }
            if sid:
                confirmation["session_id"] = sid
            self.db.execute(
                "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
                (STACK_RECONCILE_META_KEY, json.dumps(confirmation, ensure_ascii=False)),
            )
            # The stack token keeps its own local revision; the shared book epoch
            # only makes an open upgrade draft see this confirmation (no-op included).
            self._bump_revision()
        return dict(confirmation)

    # ------------------------------------------------------------------ stage 9: manual upgrade/ranks reconcile
    @staticmethod
    def _validate_upgrade_int(value: Any, label: str, maximum: Optional[int]) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise UpgradeReconcileValidationError(f"{label}: нужно целое число")
        if value < 0:
            raise UpgradeReconcileValidationError(f"{label}: отрицательное количество недопустимо")
        if maximum is not None and value > maximum:
            raise UpgradeReconcileValidationError(
                f"{label}: больше допустимого максимума {maximum}"
            )
        return int(value)

    def _upgrade_map(self) -> dict[str, dict[str, Any]]:
        """Full positive ``upgrade`` map: ``{ref: {total, ranks|None}}``.

        ``ranks`` is known only when positive rank rows exist AND their sum equals
        the aggregate total.  A corrupt/incomplete breakdown is reported as unknown
        (never as rank 0).  Rank rows of absent/zero refs are ignored.
        """
        totals: dict[str, int] = {}
        for row in self.db.query("SELECT ref, qty FROM ledger_state WHERE section = 'upgrade'"):
            try:
                qty = int(row["qty"] or 0)
            except (TypeError, ValueError, OverflowError):
                qty = 0
            if qty > 0:
                totals[str(row["ref"])] = qty
        ranks: dict[str, dict[int, int]] = {}
        bad: set[str] = set()
        for row in self.db.query("SELECT ref, rank, qty FROM ledger_upgrade_ranks"):
            ref = str(row["ref"])
            if ref not in totals:
                continue
            raw_rank, raw_qty = row["rank"], row["qty"]
            if isinstance(raw_rank, bool) or isinstance(raw_qty, bool):
                bad.add(ref)
                continue
            try:
                rank = int(raw_rank)
                qty = int(raw_qty or 0)
            except (TypeError, ValueError):
                bad.add(ref)
                continue
            if rank < 0 or qty < 0:
                bad.add(ref)
                continue
            if qty > 0:
                ranks.setdefault(ref, {})[rank] = ranks.setdefault(ref, {}).get(rank, 0) + qty
        out: dict[str, dict[str, Any]] = {}
        for ref, total in totals.items():
            dist = ranks.get(ref)
            if ref not in bad and dist and sum(dist.values()) == total:
                out[ref] = {"total": total, "ranks": dict(sorted(dist.items()))}
            else:
                out[ref] = {"total": total, "ranks": None}
        return out

    def _upgrade_event_hi(self) -> int:
        """Global journal high-water mark: EVERY section and rank counts."""
        row = self.db.query_one("SELECT COALESCE(MAX(id), 0) AS hi FROM ledger_events")
        return int(row["hi"] or 0) if row else 0

    def _catalog_row_for_rank(self, ref: str) -> Optional[Mapping[str, Any]]:
        return self.db.query_one(
            "SELECT game_ref, category, max_rank, tags_json FROM items "
            "WHERE game_ref = ? LIMIT 1",
            (ref,),
        )

    def _validate_upgrade_expected(
        self, expected: Mapping[str, Any]
    ) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for ref, raw in expected.items():
            if not isinstance(ref, str) or not ref:
                raise UpgradeReconcileValidationError("ожидаемая строка без ссылки на предмет")
            if not isinstance(raw, Mapping):
                raise UpgradeReconcileValidationError(f"{ref}: повреждённая строка токена")
            total_raw = raw.get("total")
            ranks_raw = raw.get("ranks")
            total = self._validate_upgrade_int(total_raw, f"{ref}: total", None)
            if total <= 0:
                raise UpgradeReconcileValidationError(f"{ref}: положительный итог ожидается в токене")
            if ranks_raw is None:
                out[ref] = {"total": total, "ranks": None}
                continue
            if not isinstance(ranks_raw, Mapping):
                raise UpgradeReconcileValidationError(f"{ref}: повреждённое распределение в токене")
            dist: dict[int, int] = {}
            for rk_raw, qty_raw in ranks_raw.items():
                if isinstance(rk_raw, bool):
                    raise UpgradeReconcileValidationError(f"{ref}: ранг должен быть целым числом")
                if isinstance(rk_raw, int):
                    rank = rk_raw
                elif isinstance(rk_raw, str) and rk_raw.isdigit():
                    rank = int(rk_raw)  # JSON round-trip keeps numeric keys as strings
                else:
                    raise UpgradeReconcileValidationError(f"{ref}: ранг должен быть целым числом")
                if rank < 0:
                    raise UpgradeReconcileValidationError(f"{ref}: отрицательный ранг")
                qty = self._validate_upgrade_int(qty_raw, f"{ref}: ранг {rank}", None)
                if qty <= 0:
                    raise UpgradeReconcileValidationError(f"{ref}: нулевой ранг в токене")
                dist[rank] = dist.get(rank, 0) + qty
            if sum(dist.values()) != total:
                raise UpgradeReconcileValidationError(f"{ref}: сумма рангов не равна итогу")
            out[ref] = {"total": total, "ranks": dict(sorted(dist.items()))}
        return out

    def _parse_upgrade_ranks(
        self, ref: str, ranks_raw: Any, declared_total: Optional[int]
    ) -> dict[str, Any]:
        if not isinstance(ranks_raw, Mapping):
            raise UpgradeReconcileValidationError(f"{ref}: распределение должно быть словарём")
        clean: dict[int, int] = {}
        for rk_raw, qty_raw in ranks_raw.items():
            if isinstance(rk_raw, bool):
                raise UpgradeReconcileValidationError(f"{ref}: ранг должен быть целым числом")
            if isinstance(rk_raw, int):
                rank = rk_raw
            elif isinstance(rk_raw, str) and rk_raw.isdigit():
                rank = int(rk_raw)
            else:
                raise UpgradeReconcileValidationError(f"{ref}: ранг должен быть целым числом")
            if rank < 0:
                raise UpgradeReconcileValidationError(f"{ref}: отрицательный ранг")
            qty = self._validate_upgrade_int(
                qty_raw, f"{ref}: ранг {rank}", UPGRADE_RECONCILE_MAX_QTY
            )
            if qty:
                clean[rank] = clean.get(rank, 0) + qty
        total = sum(clean.values())
        if total > UPGRADE_RECONCILE_MAX_QTY:
            raise UpgradeReconcileValidationError(
                f"{ref}: сумма по рангам больше допустимого максимума {UPGRADE_RECONCILE_MAX_QTY}"
            )
        if declared_total is not None and declared_total != total:
            raise UpgradeReconcileValidationError(
                f"{ref}: сумма рангов {total} не равна заявленному итогу {declared_total}"
            )
        if not clean:
            # All ranks zero = delete the ref's copies and rank rows.
            return {"kind": "known", "ranks": {}}
        item = self._catalog_row_for_rank(ref)
        if item is None:
            raise UpgradeReconcileValidationError(f"{ref}: предмет не найден в каталоге")
        from .rankable import is_rankable_item, item_max_rank

        if not is_rankable_item(item):
            raise UpgradeReconcileValidationError(
                f"{ref}: предмет не относится к модам/арканам — ранги вне сверки"
            )
        max_rank = item_max_rank(item)
        if max_rank is None:
            raise UpgradeReconcileValidationError(
                f"{ref}: максимальный ранг неизвестен (max_rank не задан) — ранги вне MVP"
            )
        for rank in clean:
            if rank > max_rank:
                raise UpgradeReconcileValidationError(
                    f"{ref}: ранг {rank} вне диапазона 0..{max_rank}"
                )
        return {"kind": "known", "ranks": clean}

    def _validate_upgrade_targets(self, targets: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for ref, raw in targets.items():
            if not isinstance(ref, str) or not ref:
                raise UpgradeReconcileValidationError("цель без ссылки на предмет")
            if raw is None:
                out[ref] = {"kind": "unknown", "total": None}
                continue
            if not isinstance(raw, Mapping):
                raise UpgradeReconcileValidationError(f"{ref}: цель должна быть словарём")
            structured = any(isinstance(key, str) and key in ("total", "ranks") for key in raw)
            if not structured:
                # Shorthand: ``{rank: qty, ...}`` = a fully known distribution whose
                # total is the sum of the buckets.
                out[ref] = self._parse_upgrade_ranks(ref, raw, None)
                continue
            for key in raw:
                if key not in ("total", "ranks"):
                    raise UpgradeReconcileValidationError(f"{ref}: неизвестное поле цели")
            total_raw = raw.get("total")
            ranks_raw = raw.get("ranks")
            declared = (
                None
                if total_raw is None
                else self._validate_upgrade_int(
                    total_raw, f"{ref}: total", UPGRADE_RECONCILE_MAX_QTY
                )
            )
            if ranks_raw is None:
                # Total-only target: keep/set the total, distribution stays unknown.
                out[ref] = {"kind": "unknown", "total": declared}
            else:
                out[ref] = self._parse_upgrade_ranks(ref, ranks_raw, declared)
        return out

    def _replace_upgrade_ranks(
        self, ref: str, ranks: Mapping[int, int], when: float
    ) -> None:
        self.db.execute("DELETE FROM ledger_upgrade_ranks WHERE ref = ?", (ref,))
        for rank, qty in sorted(ranks.items()):
            if int(qty) <= 0:
                continue
            self.db.execute(
                "INSERT OR REPLACE INTO ledger_upgrade_ranks (ref, rank, qty, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (ref, int(rank), int(qty), when),
            )

    def upgrade_reconcile_token(self) -> dict[str, Any]:
        """Consistent read token for a manual upgrade/ranks reconciliation session.

        ``rows`` is the full positive ``upgrade`` map ``{ref: {total, ranks|None}}``
        (``ranks=None`` = distribution unknown, never an empty/rank-0 map).  ``event_hi``
        is the max ledger_events.id over ALL sections and ranks; ``revision`` is the
        shared book epoch that changes on every successful state/rank/snapshot/event
        write (including event-less ones).  Everything is read in one transaction.
        """
        with self.db.transaction():
            rows = self._upgrade_map()
            event_hi = self._upgrade_event_hi()
            revision = self._revision()
        return {
            "rows": rows,
            "event_hi": int(event_hi),
            "revision": int(revision),
            "session_id": uuid.uuid4().hex,
        }

    def upgrade_reconcile_status(self) -> Optional[dict[str, Any]]:
        """Last valid manual upgrade/ranks confirmation, or ``None``.

        Covers ONLY the ``upgrade`` rank breakdown at ``confirmed_at`` (rivens and
        every other section are explicitly outside this confirmation); later changes
        may invalidate the picture.  The stack confirmation lives under its own key.
        """
        raw = self._meta().get(UPGRADE_RECONCILE_META_KEY)
        if not isinstance(raw, Mapping):
            return None
        if raw.get("scope") != "upgrade_ranks" or raw.get("source") != UPGRADE_RECONCILE_SOURCE:
            return None
        try:
            confirmed = float(raw.get("confirmed_at"))
        except (TypeError, ValueError):
            return None
        try:
            checked = max(0, int(raw.get("checked_count") or 0))
            changed = max(0, int(raw.get("changed_count") or 0))
        except (TypeError, ValueError):
            checked, changed = 0, 0
        rev = raw.get("revision")
        out: dict[str, Any] = {
            "confirmed_at": confirmed,
            "scope": "upgrade_ranks",
            "source": UPGRADE_RECONCILE_SOURCE,
            "checked_count": checked,
            "changed_count": changed,
            "revision": rev if isinstance(rev, int) and not isinstance(rev, bool) else 0,
        }
        if raw.get("session_id"):
            out["session_id"] = str(raw.get("session_id"))
        return out

    def reconcile_upgrades(
        self,
        expected: Mapping[str, Any],
        targets: Mapping[str, Any],
        event_hi: int,
        revision: int = 0,
        detail: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        """Atomically reconcile upgrade totals and their per-rank distribution.

        Optimistic concurrency: under one outer transaction the full upgrade map,
        the global journal high-water mark and the book epoch are re-read; any
        mismatch raises :class:`UpgradeReconcileConflict` without changing anything.

        Target forms per ref:

        * ``{rank: qty, ...}`` — known distribution (total = sum of buckets);
        * ``{"total": T, "ranks": {rank: qty, ...}}`` — known distribution with an
          explicit total that must equal the sum, validated against the catalog
          ``max_rank`` (rankable mods/arcanes only, 0..cap, no NULL/zero cap);
        * ``{"total": T}`` / ``{"total": T, "ranks": None}`` / ``None`` — the
          distribution becomes/stays unknown; a total change is one rank-less
          aggregate manual event, an unchanged total only drops the rank rows.

        Known→known uses real per-rank ``manual``/``manual_reconcile`` events with
        ``resolved=1`` and ``rank=r``; unknown→known with the same total only learns
        the buckets (no fictitious events), otherwise one rank-less aggregate event
        plus the new buckets.  A no-op still records the confirmation and bumps the
        epoch (the token is single-use).  Missing refs stay as they are.  Every
        failure (refused ``add_event``, validation, DB error, outer rollback) leaves
        state/ranks/events/meta unchanged.  Only upgrade rows, upgrade rank rows,
        upgrade manual events and the upgrade confirmation are written.
        """
        if not isinstance(expected, Mapping) or not isinstance(targets, Mapping):
            raise UpgradeReconcileValidationError("строки и цели должны быть словарями")
        expected_map = self._validate_upgrade_expected(expected)
        wanted = self._validate_upgrade_targets(targets)
        hi = self._validate_upgrade_int(event_hi, "event_hi", None)
        rev = self._validate_upgrade_int(revision, "revision", None)
        sid = "" if session_id is None else str(session_id)
        when = float(self._clock())
        with self.db.transaction():
            current = self._upgrade_map()
            cur_hi = self._upgrade_event_hi()
            stored_rev = self._revision()
            if current != expected_map or cur_hi != hi or stored_rev != rev:
                raise UpgradeReconcileConflict(
                    "учёт изменился после открытия сверки — обновите данные и проверьте снова"
                )
            event_detail = str(detail) if detail else "ручная сверка модов и рангов"
            changed = 0
            for ref in sorted(wanted):
                spec = wanted[ref]
                cur = current.get(ref)
                cur_total = int(cur.get("total") or 0) if cur else 0
                cur_ranks = cur.get("ranks") if cur else None
                if spec["kind"] == "unknown":
                    new_total = cur_total if spec.get("total") is None else int(spec["total"])
                    if cur_total > 0 and cur_ranks is not None:
                        # Explicit known→unknown: drop the rank rows first.  With the
                        # same total there is no event at all; a changed total is one
                        # rank-less aggregate manual event.
                        self.db.execute(
                            "DELETE FROM ledger_upgrade_ranks WHERE ref = ?", (ref,)
                        )
                        if new_total == cur_total:
                            changed += 1
                            continue
                    if new_total != cur_total:
                        applied = self.add_event(
                            "upgrade", ref, new_total - cur_total, "manual",
                            UPGRADE_RECONCILE_SOURCE, detail=event_detail, resolved=1,
                        )
                        if not applied:
                            raise UpgradeReconcileError(
                                f"изменение по «{ref}» не применено — сверка отменена"
                            )
                        changed += 1
                    continue
                # Known target distribution.
                ranks: dict[int, int] = dict(spec["ranks"])
                new_total = sum(ranks.values())
                if cur_total > 0 and cur_ranks is None:
                    # Unknown old distribution: the old buckets cannot be diffed.
                    if new_total != cur_total:
                        applied = self.add_event(
                            "upgrade", ref, new_total - cur_total, "manual",
                            UPGRADE_RECONCILE_SOURCE, detail=event_detail, resolved=1,
                        )
                        if not applied:
                            raise UpgradeReconcileError(
                                f"изменение по «{ref}» не применено — сверка отменена"
                            )
                    changed += 1
                    # Same total: only learn the breakdown, no fictitious events.  A
                    # changed total already has its single rank-less aggregate event;
                    # the new buckets are written after it (the event clears old rows).
                    self._replace_upgrade_ranks(ref, ranks, when)
                    continue
                # Known old distribution (or a brand-new/zero ref = known empty).
                cur_dist = dict(cur_ranks or {}) if cur_total > 0 else {}
                if cur_total <= 0:
                    # Drop orphan rank rows of an absent/zero ref before adding.
                    self.db.execute("DELETE FROM ledger_upgrade_ranks WHERE ref = ?", (ref,))
                diffs = [
                    (rank, ranks.get(rank, 0) - cur_dist.get(rank, 0))
                    for rank in sorted(set(cur_dist) | set(ranks))
                ]
                diffs = [(rank, delta) for rank, delta in diffs if delta != 0]
                if not diffs:
                    continue
                for rank, delta in diffs:
                    applied = self.add_event(
                        "upgrade", ref, delta, "manual", UPGRADE_RECONCILE_SOURCE,
                        detail=event_detail, resolved=1, rank=rank,
                    )
                    if not applied:
                        raise UpgradeReconcileError(
                            f"изменение по «{ref}» не применено — сверка отменена"
                        )
                changed += 1
            new_revision = self._bump_revision()
            confirmation: dict[str, Any] = {
                "confirmed_at": when,
                "scope": "upgrade_ranks",
                "source": UPGRADE_RECONCILE_SOURCE,
                "checked_count": len(expected_map),
                "changed_count": changed,
                "revision": new_revision,
            }
            if sid:
                confirmation["session_id"] = sid
            self.db.execute(
                "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
                (UPGRADE_RECONCILE_META_KEY, json.dumps(confirmation, ensure_ascii=False)),
            )
        return dict(confirmation)

    # ------------------------------------------------------------------ stage 10: manual equipment reconcile
    @staticmethod
    def _validate_equip_int(value: Any, label: str, maximum: Optional[int]) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise EquipReconcileValidationError(f"{label}: нужно целое число")
        if value < 0:
            raise EquipReconcileValidationError(f"{label}: отрицательное количество недопустимо")
        if maximum is not None and value > maximum:
            raise EquipReconcileValidationError(
                f"{label}: больше допустимого максимума {maximum}"
            )
        return int(value)

    def _equip_rows(self) -> dict[str, int]:
        """Current positive ``equip`` rows: the only state an equipment reconcile may touch."""
        out: dict[str, int] = {}
        for row in self.db.query("SELECT ref, qty FROM ledger_state WHERE section = 'equip'"):
            try:
                qty = int(row["qty"] or 0)
            except (TypeError, ValueError, OverflowError):
                qty = 0
            if qty > 0:
                out[str(row["ref"])] = qty
        return out

    def _equip_event_hi(self) -> int:
        """Global journal high-water mark: EVERY section and rank counts."""
        row = self.db.query_one("SELECT COALESCE(MAX(id), 0) AS hi FROM ledger_events")
        return int(row["hi"] or 0) if row else 0

    def equip_reconcile_token(self) -> dict[str, Any]:
        """Consistent read token for a manual equipment reconciliation session.

        ``rows`` is the full positive ``equip`` map ``{ref: qty}`` (aggregate built
        instance counts only — no instance ids, XP, mods or foundry jobs are stored
        in LedgerX); ``event_hi`` is the max ``ledger_events.id`` over ALL sections;
        ``revision`` is the shared book epoch that changes on every successful
        state/rank/snapshot/event write (including event-less ones).  Everything is
        read in one transaction; the token is single-use.
        """
        with self.db.transaction():
            rows = self._equip_rows()
            event_hi = self._equip_event_hi()
            revision = self._revision()
        return {
            "rows": rows,
            "event_hi": int(event_hi),
            "revision": int(revision),
            "session_id": uuid.uuid4().hex,
        }

    def equip_reconcile_status(self) -> Optional[dict[str, Any]]:
        """Last valid manual equipment confirmation, or ``None``.

        Covers ONLY the ``equip`` aggregate counts at ``confirmed_at``; instances
        (ids/XP/mods), stacks, upgrade ranks, foundry and currencies are explicitly
        outside this confirmation.  The stack/upgrade confirmations live under
        their own keys.
        """
        raw = self._meta().get(EQUIP_RECONCILE_META_KEY)
        if not isinstance(raw, Mapping):
            return None
        if raw.get("scope") != "equip" or raw.get("source") != EQUIP_RECONCILE_SOURCE:
            return None
        try:
            confirmed = float(raw.get("confirmed_at"))
        except (TypeError, ValueError):
            return None
        try:
            checked = max(0, int(raw.get("checked_count") or 0))
            changed = max(0, int(raw.get("changed_count") or 0))
        except (TypeError, ValueError):
            checked, changed = 0, 0
        rev = raw.get("revision")
        out: dict[str, Any] = {
            "confirmed_at": confirmed,
            "scope": "equip",
            "source": EQUIP_RECONCILE_SOURCE,
            "checked_count": checked,
            "changed_count": changed,
            "revision": rev if isinstance(rev, int) and not isinstance(rev, bool) else 0,
        }
        if raw.get("session_id"):
            out["session_id"] = str(raw.get("session_id"))
        return out

    def reconcile_equipment(
        self,
        expected_rows: Mapping[str, int],
        targets: Mapping[str, int],
        event_hi: int,
        revision: int = 0,
        detail: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        """Atomically reconcile the ``equip`` aggregate counts with manual values.

        Optimistic concurrency: under one outer ``BEGIN IMMEDIATE`` transaction the
        current positive equip map, the global journal high-water mark and the book
        epoch are re-read; any mismatch raises :class:`EquipReconcileConflict`
        without changing state/events/meta/wallet.  Only refs present in ``targets``
        are changed: target 0 deletes the row, a new ref with target > 0 is added,
        missing refs stay as they are.  Targets are plain non-negative ints up to
        ``EQUIP_RECONCILE_MAX_QTY``; an existing row above that limit is never
        silently clamped (the UI keeps it read-only and does not send it — the core
        leaves refs missing from ``targets`` untouched).  Every real difference is a
        regular ``manual`` event with ``source="manual_reconcile"`` and
        ``resolved=1`` (delta = target - current).  A no-op still records the
        confirmation and bumps the epoch.  A refused ``add_event`` (False), a
        validation error, a DB/meta error or an outer rollback leaves state/events/
        meta untouched.

        Only ``ledger_state`` equip rows, equip ``ledger_events``, the ``ledger_meta``
        confirmation and the book epoch are written: stacks, upgrades/ranks,
        pending/pending_count, mastery, scalars, wallet, platinum history,
        ``inventory_*`` and ``wf_*`` are never touched.  Instance ids / XP / mods
        are outside LedgerX's model and this confirmation never claims them.
        """
        if not isinstance(expected_rows, Mapping) or not isinstance(targets, Mapping):
            raise EquipReconcileValidationError("строки и цели должны быть словарями")
        expected: dict[str, int] = {}
        for ref, qty in expected_rows.items():
            if not isinstance(ref, str) or not ref:
                raise EquipReconcileValidationError("ожидаемая строка без ссылки на предмет")
            # Existing book values may legitimately exceed the editable maximum.
            value = self._validate_equip_int(qty, str(ref), None)
            if value > 0:
                expected[ref] = value
        wanted: dict[str, int] = {}
        for ref, qty in targets.items():
            if not isinstance(ref, str) or not ref:
                raise EquipReconcileValidationError("цель без ссылки на предмет")
            wanted[ref] = self._validate_equip_int(
                qty, str(ref), EQUIP_RECONCILE_MAX_QTY
            )
        hi = self._validate_equip_int(event_hi, "event_hi", None)
        rev = self._validate_equip_int(revision, "revision", None)
        sid = "" if session_id is None else str(session_id)
        when = float(self._clock())
        with self.db.transaction():
            current = self._equip_rows()
            cur_hi = self._equip_event_hi()
            stored_rev = self._revision()
            if current != expected or cur_hi != hi or stored_rev != rev:
                raise EquipReconcileConflict(
                    "учёт изменился после открытия сверки — обновите данные и проверьте снова"
                )
            event_detail = str(detail) if detail else "ручная сверка оборудования"
            changed = 0
            for ref in sorted(wanted):
                target = wanted[ref]
                cur = current.get(ref, 0)
                delta = target - cur
                if delta == 0:
                    continue
                applied = self.add_event(
                    "equip", ref, delta, "manual", EQUIP_RECONCILE_SOURCE,
                    detail=event_detail, resolved=1,
                )
                if not applied:
                    raise EquipReconcileError(
                        f"изменение по «{ref}» не применено — сверка отменена"
                    )
                changed += 1
            new_revision = self._bump_revision()
            confirmation: dict[str, Any] = {
                "confirmed_at": when,
                "scope": "equip",
                "source": EQUIP_RECONCILE_SOURCE,
                "checked_count": len(expected),
                "changed_count": changed,
                "revision": new_revision,
            }
            if sid:
                confirmation["session_id"] = sid
            self.db.execute(
                "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
                (EQUIP_RECONCILE_META_KEY, json.dumps(confirmation, ensure_ascii=False)),
            )
        return dict(confirmation)

    # ------------------------------------------------------------------ stage 11: manual profile/currency reconcile
    @staticmethod
    def _validate_profile_int(value: Any, label: str, maximum: Optional[int]) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ProfileReconcileValidationError(f"{label}: нужно целое число")
        if value < 0:
            raise ProfileReconcileValidationError(f"{label}: отрицательное значение недопустимо")
        if maximum is not None and value > maximum:
            raise ProfileReconcileValidationError(
                f"{label}: больше допустимого максимума {maximum}"
            )
        return int(value)

    def _journal_event_hi(self) -> int:
        """Global journal high-water mark: EVERY section/rank/source counts."""
        row = self.db.query_one("SELECT COALESCE(MAX(id), 0) AS hi FROM ledger_events")
        return int(row["hi"] or 0) if row else 0

    @staticmethod
    def _unwrap_wallet_pending(wallet: Mapping[str, Any]) -> list[dict[str, Any]]:
        """All pending entries parked in an active conflict (plus its previous chain)."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        cur: Any = wallet.get("conflict")
        while isinstance(cur, Mapping):
            for raw in cur.get("pending") or []:
                entry = _wallet_entry(raw)
                if entry is None:
                    continue
                key = json.dumps(entry, sort_keys=True, ensure_ascii=False, default=str)
                if key not in seen:
                    seen.add(key)
                    out.append(entry)
            cur = cur.get("previous")
        return out

    def _unconfirmed_after_manual_platinum(
        self, wallet: Mapping[str, Any], observed: int
    ) -> list[dict[str, Any]]:
        """Classify pending deltas against the manual absolute ``observed``.

        With no active conflict and a valid anchor the unique prefix whose sum
        equals ``observed`` counts as confirmed; the tail is unconfirmed.  An
        active conflict (mismatch/ambiguous/no_anchor/invalid_wallet) is accepted
        explicitly by the user: nothing is trusted, every readable pending delta
        (in ``wallet.pending`` and in the conflict chain) becomes unconfirmed.
        """
        pending = [dict(p) for p in (wallet.get("pending") or [])]
        conflict = wallet.get("conflict")
        if isinstance(conflict, Mapping):
            return pending + self._unwrap_wallet_pending(wallet)
        anchor = wallet.get("anchor")
        base: Optional[int] = None
        if isinstance(anchor, Mapping):
            raw = anchor.get("amount")
            if isinstance(raw, int) and not isinstance(raw, bool):
                base = int(raw)
        if base is None:
            return pending
        matches: list[int] = []
        total = base
        if total == observed:
            matches.append(0)
        for index, entry in enumerate(pending, start=1):
            try:
                total += int(entry.get("delta") or 0)
            except (TypeError, ValueError):
                return pending
            if total == observed:
                matches.append(index)
        if len(matches) == 1:
            return pending[matches[0]:]
        return pending

    def profile_reconcile_token(self) -> dict[str, Any]:
        """Consistent read token for one manual profile/currency reconciliation.

        One transaction reads the five allowed values (``None`` = unknown),
        their per-field provenance, the live wallet view, the GLOBAL journal
        high-water mark and the shared book epoch.  ``mastery_xp``, avatar,
        loadout, foundry and inventory are not part of the token.
        """
        with self.db.transaction():
            state = self.profile_state()
            event_hi = self._journal_event_hi()
            epoch = self._revision()
        return {
            "values": dict(state["values"]),
            "provenance": state["provenance"],
            "wallet_state": state["wallet_state"],
            "event_hi": int(event_hi),
            "epoch": int(epoch),
            "revision": int(epoch),
            "session_id": uuid.uuid4().hex,
        }

    def profile_reconcile_status(self) -> Optional[dict[str, Any]]:
        """Last valid manual profile/currency confirmation, or ``None``.

        Strictly checks ``scope="profile_numeric"`` and
        ``source="manual_reconcile"``; belongs only to the five profile numeric
        fields at ``confirmed_at`` (not to mastery_xp/avatar/loadout/inventory).
        """
        raw = self._meta().get(PROFILE_RECONCILE_META_KEY)
        if not isinstance(raw, Mapping):
            return None
        if (
            raw.get("scope") != PROFILE_RECONCILE_SCOPE
            or raw.get("source") != PROFILE_RECONCILE_SOURCE
        ):
            return None
        try:
            confirmed = float(raw.get("confirmed_at"))
        except (TypeError, ValueError):
            return None

        def _fields(key: str) -> list[str]:
            value = raw.get(key)
            if not isinstance(value, (list, tuple)):
                return []
            return [str(v) for v in value if isinstance(v, str)]

        rev = raw.get("revision")
        out: dict[str, Any] = {
            "confirmed_at": confirmed,
            "scope": PROFILE_RECONCILE_SCOPE,
            "source": PROFILE_RECONCILE_SOURCE,
            "checked_fields": _fields("checked_fields"),
            "changed_fields": _fields("changed_fields"),
            "revision": rev if isinstance(rev, int) and not isinstance(rev, bool) else 0,
        }
        if raw.get("session_id"):
            out["session_id"] = str(raw.get("session_id"))
        ids = raw.get("unconfirmed_plat_ids")
        if isinstance(ids, (list, tuple)):
            out["unconfirmed_plat_ids"] = [
                int(v) for v in ids
                if isinstance(v, int) and not isinstance(v, bool)
            ]
        unconfirmed = raw.get("unconfirmed")
        if isinstance(unconfirmed, (list, tuple)):
            out["unconfirmed"] = [
                dict(v) for v in unconfirmed if isinstance(v, Mapping)
            ]
        return out

    def reconcile_profile(
        self,
        expected: Mapping[str, Any],
        targets: Mapping[str, Any],
        event_hi: int,
        revision: int = 0,
        session_id: str = "",
        expected_provenance: Any = _PROVENANCE_REQUIRED,
    ) -> dict[str, Any]:
        """Atomically anchor the five profile numeric fields on manual values.

        ``expected`` is the token's ``values`` map (missing fields are treated
        as ``None``) and ``expected_provenance`` is the token's per-field
        ``provenance`` map — it is REQUIRED: omitting it is a validation error,
        never a provenance-less commit.  For convenience the whole token
        (``{"values": ..., "provenance": ...}``) may be passed as ``expected``.
        Any mismatch of a value, a provenance entry, the global journal
        high-water mark or the book epoch raises :class:`ProfileReconcileConflict`
        without touching anything.  ``targets`` must be non-empty and contain only the
        five allowed fields; values are plain non-bool ints in
        ``0..PROFILE_RECONCILE_MAX``.  A field absent from ``targets`` stays
        unknown/unchanged.

        Platinum is a terminal «now» observation: the new wallet is exactly
        ``{anchor: {amount: B, ts: now, source: "manual_reconcile"},
        pending: [], conflict: None}`` plus ONE ``ledger_balance`` anchor row
        ``(now, B, "manual_reconcile")``.  Pending deltas are never deleted or
        changed in ``ledger_plat``: the uniquely proven prefix is confirmed and
        the tail (or all pending under an active conflict) is recorded in the
        confirmation as ``unconfirmed``/``unconfirmed_plat_ids``.  The snapshot
        watermark ``ledger_meta["platinum"]``/``ts``/``fetched_at`` is untouched.

        The other four scalars update their ``ledger_meta`` value and per-field
        ``scalars_v1`` provenance; ``mastery_xp`` (read-only), avatar, exp,
        loadout, inventory, foundry, upgrades, equipment and all journal rows
        are untouched.  Even identical numbers refresh the provenance, the
        confirmation and the book epoch (no new ``ledger_events`` rows).
        ``unconfirmed``/``unconfirmed_plat_ids`` accumulate across confirmations:
        a later confirmation that does not include platinum keeps the earlier
        history instead of erasing it.
        """
        if not isinstance(expected, Mapping):
            raise ProfileReconcileValidationError("ожидаемые значения должны быть словарём")
        if expected_provenance is _PROVENANCE_REQUIRED:
            token_values = expected.get("values")
            token_provenance = expected.get("provenance")
            if isinstance(token_values, Mapping) and isinstance(token_provenance, Mapping):
                expected = token_values
                expected_provenance = token_provenance
            else:
                raise ProfileReconcileValidationError(
                    "provenance обязателен: передайте provenance из токена сверки"
                )
        if not isinstance(expected_provenance, Mapping):
            raise ProfileReconcileValidationError("ожидаемый provenance должен быть словарём")
        if not isinstance(targets, Mapping):
            raise ProfileReconcileValidationError("цели должны быть словарём")
        for key in expected:
            if key not in PROFILE_RECONCILE_FIELDS:
                raise ProfileReconcileValidationError(f"поле «{key}» вне области сверки")
        wants: dict[str, int] = {}
        for key, raw in targets.items():
            if not isinstance(key, str) or key not in PROFILE_RECONCILE_FIELDS:
                raise ProfileReconcileValidationError(f"поле «{key}» вне области сверки")
            wants[key] = self._validate_profile_int(
                raw, str(key), PROFILE_RECONCILE_MAX
            )
        if not wants:
            raise ProfileReconcileValidationError("не выбрано ни одного поля для подтверждения")
        exp: dict[str, Optional[int]] = {}
        for key in PROFILE_RECONCILE_FIELDS:
            raw = expected.get(key)
            if raw is None:
                exp[key] = None
            else:
                exp[key] = self._validate_profile_int(raw, f"ожидание {key}", None)
        hi = self._validate_profile_int(event_hi, "event_hi", None)
        rev = self._validate_profile_int(revision, "revision", None)
        sid = "" if session_id is None else str(session_id)
        when = float(self._clock())
        with self.db.transaction():
            meta = self._meta()
            wallet = self._wallet(meta)
            wallet_view = self._wallet_view(wallet)
            current: dict[str, Optional[int]] = {"platinum": wallet_view.get("amount")}
            for field in PROFILE_RECONCILE_SCALARS:
                current[field] = self._int_or_none(meta.get(field))
            cur_hi = self._journal_event_hi()
            cur_rev = self._revision()
            current_prov = {"platinum": self._wallet_provenance(wallet_view)}
            for field in PROFILE_RECONCILE_SCALARS:
                current_prov[field] = self._field_provenance(meta, field, current[field])
            prov_mismatch = {
                f: self._canonical_provenance(expected_provenance.get(f))
                for f in PROFILE_RECONCILE_FIELDS
            } != {
                f: self._canonical_provenance(current_prov.get(f))
                for f in PROFILE_RECONCILE_FIELDS
            }
            if exp != current or cur_hi != hi or cur_rev != rev or prov_mismatch:
                raise ProfileReconcileConflict(
                    "профиль изменился после открытия сверки — обновите данные и проверьте снова"
                )
            scalars_prov = self._scalars_provenance(meta)
            meta_updates: dict[str, Any] = {}
            changed_fields: list[str] = []
            for field in PROFILE_RECONCILE_SCALARS:
                if field not in wants:
                    continue
                new_value = wants[field]
                if current.get(field) != new_value:
                    changed_fields.append(field)
                meta_updates[field] = new_value
                scalars_prov[field] = {
                    "as_of": when,
                    "source": PROFILE_RECONCILE_SOURCE,
                    "confidence": "exact",
                }
            meta_updates[SCALARS_META_KEY] = scalars_prov
            unconfirmed: list[dict[str, Any]] = []
            if "platinum" in wants:
                observed = wants["platinum"]
                unconfirmed = self._unconfirmed_after_manual_platinum(wallet, observed)
                # ``changed_fields`` reports numeric value changes (same numbers are
                # still a manual confirmation: new anchor/provenance/epoch, no event).
                if current.get("platinum") != observed:
                    changed_fields.append("platinum")
                new_wallet = {
                    "version": WALLET_VERSION,
                    "anchor": {
                        "amount": int(observed),
                        "ts": when,
                        "source": PROFILE_RECONCILE_SOURCE,
                    },
                    "pending": [],
                    "conflict": None,
                }
                self._save_wallet(new_wallet)
                self.db.execute(
                    "INSERT INTO ledger_balance (ts, balance, source) VALUES (?, ?, ?)",
                    (when, int(observed), PROFILE_RECONCILE_SOURCE),
                )
            new_revision = self._bump_revision()
            checked_fields = [f for f in PROFILE_RECONCILE_FIELDS if f in wants]
            confirmation: dict[str, Any] = {
                "confirmed_at": when,
                "scope": PROFILE_RECONCILE_SCOPE,
                "source": PROFILE_RECONCILE_SOURCE,
                "checked_fields": checked_fields,
                "changed_fields": [
                    f for f in PROFILE_RECONCILE_FIELDS if f in changed_fields
                ],
                "revision": new_revision,
            }
            if sid:
                confirmation["session_id"] = sid
            # Unconfirmed pending deltas are history: a later confirmation (with
            # or without platinum) keeps the earlier ids/deltas instead of losing
            # them when ``profile_reconcile_v1`` is rewritten.
            prev_conf = meta.get(PROFILE_RECONCILE_META_KEY)
            prev_entries: list[dict[str, Any]] = []
            prev_ids: list[int] = []
            if (
                isinstance(prev_conf, Mapping)
                and prev_conf.get("scope") == PROFILE_RECONCILE_SCOPE
                and prev_conf.get("source") == PROFILE_RECONCILE_SOURCE
            ):
                raw_prev = prev_conf.get("unconfirmed")
                if isinstance(raw_prev, (list, tuple)):
                    for item in raw_prev:
                        entry = _wallet_entry(item)
                        if entry is not None:
                            prev_entries.append(entry)
                raw_ids = prev_conf.get("unconfirmed_plat_ids")
                if isinstance(raw_ids, (list, tuple)):
                    prev_ids = [
                        int(v) for v in raw_ids
                        if isinstance(v, int) and not isinstance(v, bool)
                    ]
            merged: list[dict[str, Any]] = []
            seen_entries: set[str] = set()
            for entry in prev_entries + unconfirmed:
                key = json.dumps(entry, sort_keys=True, ensure_ascii=False, default=str)
                if key not in seen_entries:
                    seen_entries.add(key)
                    merged.append(dict(entry))
            merged_ids: list[int] = []
            seen_ids: set[int] = set()
            for value in prev_ids + [
                e["id"] for e in merged if isinstance(e.get("id"), int)
                and not isinstance(e.get("id"), bool)
            ]:
                if value not in seen_ids:
                    seen_ids.add(value)
                    merged_ids.append(int(value))
            if merged:
                confirmation["unconfirmed"] = merged
                confirmation["unconfirmed_plat_ids"] = merged_ids
            meta_updates[PROFILE_RECONCILE_META_KEY] = confirmation
            self._set_meta(**meta_updates)
        return dict(confirmation)

    # ------------------------------------------------------------------ stage 12: manual foundry/pending reconcile
    @staticmethod
    def _validate_foundry_int(value: Any, label: str, maximum: Optional[int]) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise FoundryReconcileValidationError(f"{label}: нужно целое число")
        if value < 0:
            raise FoundryReconcileValidationError(f"{label}: отрицательное значение недопустимо")
        if maximum is not None and value > maximum:
            raise FoundryReconcileValidationError(
                f"{label}: больше допустимого максимума {maximum}"
            )
        return int(value)

    def _foundry_raw(self) -> tuple[dict[str, int], dict[str, int], set[str]]:
        """Raw ``pending``/``pending_count`` maps plus the refs with broken values.

        Values are read exactly as stored (an existing row above the editable limit
        is never clamped or dropped here).  A non-numeric legacy value or a
        non-finite REAL (inf/-inf/nan, which raises on ``int()``) becomes 0 and is
        reported in the third element: the row stays visible, can be repaired or
        explicitly deleted, and never makes the whole token unreadable.
        """
        pending: dict[str, int] = {}
        counts: dict[str, int] = {}
        broken: set[str] = set()
        for row in self.db.query(
            "SELECT section, ref, qty FROM ledger_state "
            "WHERE section IN ('pending', 'pending_count')"
        ):
            ref = str(row["ref"])
            value, is_broken = _ledger_stored_int(row["qty"])
            if is_broken:
                broken.add(ref)
            (pending if str(row["section"]) == "pending" else counts)[ref] = value
        return pending, counts, broken

    @staticmethod
    def _foundry_rows_from_raw(
        pending: Mapping[str, int], counts: Mapping[str, int]
    ) -> dict[str, dict[str, int]]:
        """Canonical foundry view: ``{ref: {count, completion_ms}}``.

        * ``pending_count`` wins when present; a legacy ``pending`` row without a
          count row means exactly one order (fallback 1, never 0).
        * a positive count without a ``pending`` key is still shown (completion 0 =
          unknown) so the missing membership is never hidden.
        * a stored count of 0 or a negative/broken value is exposed as stored, not
          normalised away or clamped.
        * completion for more than one order is always unknown (0): one timestamp
          cannot describe the readiness of several independent jobs.
        """
        out: dict[str, dict[str, int]] = {}
        for ref in sorted(set(pending) | set(counts)):
            if ref in counts:
                count = int(counts[ref])
            elif ref in pending:
                count = 1
            else:
                count = 0
            completion = int(pending.get(ref, 0))
            if count > 1 or count < 0:
                completion = 0
            out[str(ref)] = {"count": count, "completion_ms": completion}
        return out

    def _foundry_rows(self) -> dict[str, dict[str, int]]:
        """Canonical current foundry rows (the only state a foundry reconcile may touch)."""
        pending, counts, _broken = self._foundry_raw()
        return self._foundry_rows_from_raw(pending, counts)

    def foundry_reconcile_token(self) -> dict[str, Any]:
        """Consistent read token for one manual foundry/pending reconciliation.

        ``rows`` is ``{blueprint_ref: {count, completion_ms}}``:

        * ``count`` is the aggregated number of foundry orders for the blueprint
          (``pending_count``; a legacy ``pending`` row without a count row is one
          order);
        * ``completion_ms`` is an absolute UTC epoch-millisecond readiness time,
          ``0`` meaning unknown.  For ``count > 1`` it is ALWAYS 0: one timestamp
          cannot describe several independent orders.

        Zero/broken pairs are not hidden: a positive count without a ``pending``
        row is returned with completion 0, a stored completion 0 is still an
        order (never «absent») and an existing value above the editable limit is
        returned as stored, never clamped.  ``event_hi`` is the max
        ``ledger_events.id`` over ALL sections and ``revision`` is the shared book
        epoch; rows, high-water mark and epoch are read in one transaction.  The
        token is single-use.  ``broken`` lists the refs whose stored value was a
        non-finite REAL / non-numeric junk (shown as 0 in ``rows``): the row is
        still visible and can be repaired or explicitly deleted by a target.
        """
        with self.db.transaction():
            pending_raw, counts_raw, broken = self._foundry_raw()
            rows = self._foundry_rows_from_raw(pending_raw, counts_raw)
            event_hi = self._journal_event_hi()
            revision = self._revision()
        return {
            "rows": rows,
            "broken": sorted(
                broken
                | {
                    ref
                    for ref, row in rows.items()
                    if row["count"] < 0 or row["completion_ms"] < 0
                }
            ),
            "event_hi": int(event_hi),
            "revision": int(revision),
            "session_id": uuid.uuid4().hex,
        }

    def foundry_reconcile_status(self) -> Optional[dict[str, Any]]:
        """Last valid manual foundry confirmation, or ``None``.

        Strictly checks ``scope="foundry_pending"`` and
        ``source="manual_reconcile"``.  Covers ONLY the aggregated blueprint orders
        at ``confirmed_at``: no job ids / ItemIds, no ingredients/results, no
        equipment, ranks or currencies.  A later snapshot replaces the pending
        sections, so this is history, not a guarantee of the current data.
        """
        raw = self._meta().get(FOUNDRY_RECONCILE_META_KEY)
        if not isinstance(raw, Mapping):
            return None
        if (
            raw.get("scope") != FOUNDRY_RECONCILE_SCOPE
            or raw.get("source") != FOUNDRY_RECONCILE_SOURCE
        ):
            return None
        try:
            confirmed = float(raw.get("confirmed_at"))
        except (TypeError, ValueError):
            return None
        try:
            checked = max(0, int(raw.get("checked_count") or 0))
            changed = max(0, int(raw.get("changed_count") or 0))
        except (TypeError, ValueError):
            checked, changed = 0, 0
        rev = raw.get("revision")
        out: dict[str, Any] = {
            "confirmed_at": confirmed,
            "scope": FOUNDRY_RECONCILE_SCOPE,
            "source": FOUNDRY_RECONCILE_SOURCE,
            "checked_count": checked,
            "changed_count": changed,
            "revision": rev if isinstance(rev, int) and not isinstance(rev, bool) else 0,
        }
        if raw.get("session_id"):
            out["session_id"] = str(raw.get("session_id"))
        return out

    def reconcile_foundry(
        self,
        expected_rows: Mapping[str, Any],
        targets: Mapping[str, Any],
        event_hi: int,
        revision: int = 0,
        detail: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        """Atomically apply a manual baseline to the foundry ``pending`` sections.

        ``expected_rows`` is the token's ``rows`` map
        (``{ref: {count, completion_ms}}``); ``targets`` is a PARTIAL map
        ``{ref: {count, completion_ms?}}``: a ref absent from ``targets`` is not
        changed at all.  ``count == 0`` deletes BOTH the ``pending`` and the
        ``pending_count`` rows; ``count > 0`` upserts both (the ``pending`` row
        exists even when completion is unknown/0, because membership is what
        marks read as «в кузнице»).  Omitting ``completion_ms`` keeps the current
        completion for a single order and means unknown (0) for a new ref or a
        changed multiplicity.  A non-zero completion is valid ONLY for
        ``count == 1``; an absolute UTC epoch-ms value in the past is allowed
        (ready but not claimed).  Counts are non-bool ints
        ``0..FOUNDRY_RECONCILE_MAX_COUNT`` and completions non-bool ints
        ``0..FOUNDRY_RECONCILE_MAX_COMPLETION_MS``; existing values above those
        limits are read-only (never clamped — a ref simply stays out of targets).
        A stored non-finite REAL / non-numeric junk is read as 0 and flagged in the
        token's ``broken`` list; an explicit target rewrites both rows, so such a
        row can be repaired (or deleted with count 0) instead of blocking the read.

        Optimistic concurrency: under one outer ``BEGIN IMMEDIATE`` transaction
        the current canonical rows, the GLOBAL journal high-water mark and the
        shared book epoch are re-read; any mismatch raises
        :class:`FoundryReconcileConflict` and changes nothing (state, meta and the
        epoch are rolled back atomically on any error / outer rollback).

        There are NO ``ledger_events`` rows (and no ``add_event``): pending is not
        a quantity for the event-based reconciliation, ``COUNT_SECTIONS`` is
        untouched.  The pending sections are written directly and the single
        confirmation ``ledger_meta["foundry_reconcile_v1"] = {confirmed_at, scope:
        "foundry_pending", source: "manual_reconcile", checked_count,
        changed_count, revision: <new epoch>, session_id?}`` is written even for a
        no-op; the epoch is bumped exactly once.  Only ``ledger_state`` rows of
        the two pending sections, ``ledger_foundry_jobs`` for the targeted
        blueprints, that confirmation key and the epoch change: stacks,
        upgrades/ranks, equipment, mastery, scalars, wallet, platinum history,
        ``inventory_*`` and ``wf_*`` are never touched.

        Pending jobs follow the reconciled aggregate atomically: a target count of
        0 closes every pending job of that blueprint; a lower count keeps at most
        the ``count`` oldest jobs by ``(started_at, job_id)`` and closes the excess
        with status ``closed`` (never ``claimed``, no ``claimed_event_id``, no
        events); a larger count never invents jobs.  When a target has count 1 and
        explicitly provides ``completion_ms``, the one remaining pending job (if
        any) learns that completion.  ``claim_foundry_job`` on a closed job raises
        :class:`FoundryJobError` without writes.

        ``completion`` for ``count > 1`` is stored as unknown (0).  If the book
        already holds a non-zero stored completion for a multi-order row, the
        token/UI show unknown; keeping that row unchanged (count and completion
        omitted/0) preserves the stored raw value untouched — it is not silently
        discarded.  Changing the multiplicity (except staying at the same
        multi-order count) writes completion 0.

        Known side-effect: a later ``apply_snapshot`` compares ``pending`` KEY
        membership.  A manually added pending ref is part of the «old» side, so
        the next snapshot that still has it pending will NOT infer
        ``craft_start`` for it (the diff is classified by the ordinary
        drop/snapshot rules instead).  A snapshot without the ref may classify it
        as ``craft_claim``.  A snapshot fully replaces both pending sections and
        the confirmation stays historical.
        """
        if not isinstance(expected_rows, Mapping) or not isinstance(targets, Mapping):
            raise FoundryReconcileValidationError("строки и цели должны быть словарями")
        expected: dict[str, dict[str, int]] = {}
        for ref, spec in expected_rows.items():
            if not isinstance(ref, str) or not ref:
                raise FoundryReconcileValidationError("ожидаемая строка без ссылки на чертёж")
            if not isinstance(spec, Mapping):
                raise FoundryReconcileValidationError(f"«{ref}»: ожидаемая строка повреждена")
            raw_count = spec.get("count")
            raw_completion = spec.get("completion_ms", 0)
            # Existing book values may legitimately exceed the editable maximum:
            # they are accepted as expected (never clamped), only targets are bounded.
            if isinstance(raw_count, bool) or not isinstance(raw_count, int):
                raise FoundryReconcileValidationError(f"«{ref}»: ожидаемое число заказов — целое")
            if isinstance(raw_completion, bool) or not isinstance(raw_completion, int):
                raise FoundryReconcileValidationError(
                    f"«{ref}»: ожидаемое время готовности — целое"
                )
            expected[str(ref)] = {
                "count": int(raw_count),
                "completion_ms": int(raw_completion),
            }
        wanted: dict[str, dict[str, Any]] = {}
        for ref, spec in targets.items():
            if not isinstance(ref, str) or not ref:
                raise FoundryReconcileValidationError("цель без ссылки на чертёж")
            if not isinstance(spec, Mapping):
                raise FoundryReconcileValidationError(f"«{ref}»: цель должна быть словарём")
            if "count" not in spec:
                raise FoundryReconcileValidationError(f"«{ref}»: не указано число заказов")
            count = self._validate_foundry_int(
                spec.get("count"), f"«{ref}»: число заказов", FOUNDRY_RECONCILE_MAX_COUNT
            )
            target: dict[str, Any] = {"count": count}
            if "completion_ms" in spec:
                completion = self._validate_foundry_int(
                    spec.get("completion_ms"),
                    f"«{ref}»: время готовности",
                    FOUNDRY_RECONCILE_MAX_COMPLETION_MS,
                )
                if completion and count != 1:
                    raise FoundryReconcileValidationError(
                        f"«{ref}»: время готовности допустимо только для одного заказа"
                    )
                target["completion_ms"] = completion
            wanted[str(ref)] = target
        hi = self._validate_foundry_int(event_hi, "event_hi", None)
        rev = self._validate_foundry_int(revision, "revision", None)
        sid = "" if session_id is None else str(session_id)
        when = float(self._clock())
        with self.db.transaction():
            pending_raw, counts_raw, _broken = self._foundry_raw()
            current = self._foundry_rows_from_raw(pending_raw, counts_raw)
            cur_hi = self._journal_event_hi()
            stored_epoch = self._revision()
            if current != expected or cur_hi != hi or stored_epoch != rev:
                raise FoundryReconcileConflict(
                    "учёт изменился после открытия сверки — обновите данные и проверьте снова"
                )
            changed = 0
            completion_overrides: dict[str, int] = {}
            for ref in sorted(wanted):
                target = wanted[ref]
                count = int(target["count"])
                raw_count = counts_raw.get(ref)
                raw_completion = pending_raw.get(ref)
                if count == 0:
                    if raw_count is None and raw_completion is None:
                        continue
                    self.db.execute(
                        "DELETE FROM ledger_state "
                        "WHERE section IN ('pending', 'pending_count') AND ref = ?",
                        (ref,),
                    )
                    changed += 1
                    continue
                if "completion_ms" in target:
                    completion = int(target["completion_ms"])
                    # Keeping an already multi-order row unchanged must not wipe a
                    # stored (hidden/unknown) raw completion; only a changed
                    # multiplicity resets it to unknown.
                    if count > 1 and raw_count == count and completion == 0:
                        completion = int(raw_completion if raw_completion is not None else 0)
                elif count == 1:
                    current_count = (
                        raw_count
                        if raw_count is not None
                        else (1 if raw_completion is not None else 0)
                    )
                    completion = int(raw_completion or 0) if current_count == 1 else 0
                elif count > 1 and raw_count == count:
                    completion = int(raw_completion if raw_completion is not None else 0)
                else:
                    completion = 0
                if count == 1 and "completion_ms" in target:
                    # An explicit single-order completion is also taught to the one
                    # pending job (when it exists) by the aggregate sync below.
                    completion_overrides[ref] = completion
                if (
                    raw_count == count
                    and raw_completion == completion
                    and raw_count is not None
                    and raw_completion is not None
                ):
                    continue
                self.db.execute(
                    "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
                    "VALUES ('pending', ?, ?, ?)",
                    (ref, completion, when),
                )
                self.db.execute(
                    "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
                    "VALUES ('pending_count', ?, ?, ?)",
                    (ref, count, when),
                )
                changed += 1
            # Aggregate-only reconciliation must keep the per-order job table in
            # step: close jobs above the target count (never mark them claimed),
            # close all for count 0, and sync the single-order completion when the
            # target provided one.  No ledger_events are written for this sync.
            if wanted:
                self._sync_jobs_to_aggregate(
                    when=when,
                    refs=set(wanted),
                    completion_overrides=completion_overrides,
                )
            new_revision = self._bump_revision()
            confirmation: dict[str, Any] = {
                "confirmed_at": when,
                "scope": FOUNDRY_RECONCILE_SCOPE,
                "source": FOUNDRY_RECONCILE_SOURCE,
                "checked_count": len(expected),
                "changed_count": changed,
                "revision": new_revision,
            }
            if sid:
                confirmation["session_id"] = sid
            self.db.execute(
                "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
                (FOUNDRY_RECONCILE_META_KEY, json.dumps(confirmation, ensure_ascii=False)),
            )
        return dict(confirmation)

    # ------------------------------------------------------------------ stage 13: manual history retention
    def _retention_cutoff(self, before_ts: Any) -> float:
        """Validate an absolute epoch-seconds cutoff (positive, past, at least 1 day old)."""
        if isinstance(before_ts, bool) or not isinstance(before_ts, (int, float)):
            raise LedgerRetentionError("before_ts: нужен абсолютный epoch в секундах")
        value = float(before_ts)
        if not math.isfinite(value):
            raise LedgerRetentionError("before_ts: недопустимое значение cutoff")
        if value <= 0:
            raise LedgerRetentionError("before_ts: должно быть положительным epoch (секунды)")
        now = float(self._clock())
        if not math.isfinite(now) or value > now:
            raise LedgerRetentionError("before_ts: cutoff не может быть в будущем")
        if now - value < RETENTION_MIN_AGE_SECONDS:
            raise LedgerRetentionError(
                "before_ts: cutoff слишком близко к текущему времени — минимум 1 день"
            )
        return value

    def _retention_protected_plat_ids(
        self, meta: Mapping[str, Any]
    ) -> tuple[set[int], bool]:
        """Ledger_plat ids referenced by ANY wallet/confirmation overlay.

        Returns ``(ids, protect_all)``.  Integer ``id`` values are collected from
        EVERY Mapping entry of the wallet pending list, the whole ``conflict``
        chain (``pending`` + nested ``previous``) and the manual profile
        confirmation (``unconfirmed`` + ``unconfirmed_plat_ids``), regardless of
        whether the rest of the entry is valid: an entry with a broken ``delta``
        or extra junk still references the same ``ledger_plat`` row.  Anything
        unreadable/suspicious (invalid ``wallet_v1`` record, malformed conflict /
        pending / unconfirmed container, non-Mapping entry, non-integer id where
        one is present, unreadable profile confirmation) sets
        ``protect_all=True``: then no ``ledger_plat`` row is deleted (the raw
        record stays in the wallet conflict and may still reference any row).
        A plain snapshot anchor holds no ``ledger_plat`` ids.
        """
        ids: set[int] = set()
        protect_all = False

        def _collect_entry(entry: Any) -> None:
            nonlocal protect_all
            if not isinstance(entry, Mapping):
                protect_all = True
                return
            value = entry.get("id")
            if value is None:
                return
            if isinstance(value, int) and not isinstance(value, bool):
                ids.add(int(value))
            else:
                protect_all = True

        def _collect_list(raw: Any) -> None:
            nonlocal protect_all
            if raw is None:
                return
            if not isinstance(raw, (list, tuple)):
                protect_all = True
                return
            for item in raw:
                _collect_entry(item)

        if WALLET_META_KEY in meta:
            raw = meta.get(WALLET_META_KEY)
            parsed: Optional[dict[str, Any]] = None
            if isinstance(raw, Mapping):
                version = raw.get("version")
                if (
                    not isinstance(version, bool)
                    and isinstance(version, int)
                    and version == WALLET_VERSION
                ):
                    parsed = self._parse_wallet_record(raw)
            if parsed is None or not isinstance(raw, Mapping):
                protect_all = True
            else:
                _collect_list(raw.get("pending"))
                conflict = raw.get("conflict")
                while conflict is not None:
                    if not isinstance(conflict, Mapping):
                        protect_all = True
                        break
                    _collect_list(conflict.get("pending"))
                    conflict = conflict.get("previous")
        if PROFILE_RECONCILE_META_KEY in meta:
            confirmation = meta.get(PROFILE_RECONCILE_META_KEY)
            if not isinstance(confirmation, Mapping):
                protect_all = True
            else:
                raw_ids = confirmation.get("unconfirmed_plat_ids")
                if raw_ids is not None:
                    if not isinstance(raw_ids, (list, tuple)):
                        protect_all = True
                    else:
                        for value in raw_ids:
                            if value is None:
                                continue
                            if isinstance(value, int) and not isinstance(value, bool):
                                ids.add(int(value))
                            else:
                                protect_all = True
                _collect_list(confirmation.get("unconfirmed"))
        return ids, protect_all

    @staticmethod
    def _retention_count(row: Optional[Mapping[str, Any]]) -> int:
        return int((row or {}).get("n") or 0)

    @staticmethod
    def _retention_valid_ts(value: Any) -> bool:
        """A positive finite epoch-seconds number; booleans and strings are invalid."""
        return (
            not isinstance(value, bool)
            and isinstance(value, (int, float))
            and math.isfinite(value)
            and value > 0
        )

    @staticmethod
    def _retention_valid_order_json(raw: Any) -> bool:
        """True only for a JSON object: malformed ``order_json`` protects the row."""
        if not isinstance(raw, (str, bytes, bytearray)):
            return False
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError, UnicodeDecodeError):
            return False
        return isinstance(parsed, dict)

    @staticmethod
    def _retention_has_columns(db: Any, table: str, columns: tuple[str, ...]) -> bool:
        present = {str(row.get("name") or "") for row in db.query(f"PRAGMA table_info({table})")}
        return set(columns) <= present

    def _retention_wf_plan(
        self, cutoff: float, db: Any
    ) -> tuple[dict[str, int], list[int], list[tuple[str, str]]]:
        """Counts + delete keys for the WFM evidence tables (read-only).

        Only two kinds of rows may ever be deleted:

        * ``wf_sale_observations`` terminal rows (``applied``/``rejected`` by
          ``confirmed_at``, ``obsolete`` by ``last_checked``) whose timestamp is
          a valid positive finite number strictly older than the cutoff, and
          whose ``order_json`` is still a valid JSON object.  ``pending`` rows of
          any age, unknown states and invalid timestamps/JSON are kept.
        * ``wf_orders_seen`` rows that are ``state='gone'``, have an integer
          ``baseline_qty=0``, a known non-tombstone ``source``, a valid positive
          finite ``last_seen`` strictly older than the cutoff, and NO pending
          observation for the exact ``(account, order_id)`` pair (any age).
          Active rows, positive baselines, tombstones, unknown sources and
          malformed rows are kept.

        ``wf_sale_applied`` (permanent sale idempotency journal) and
        ``wf_order_accounts`` (account markers that prevent masking/reseeding)
        are never deleted — only counted as kept.  Missing tables (legacy or
        partial DBs) contribute zero counts and are never created here; a table
        with unexpected columns protects all of its rows.
        """
        counts: dict[str, int] = {
            "wf_observations_deleted": 0,
            "wf_observations_deleted_applied": 0,
            "wf_observations_deleted_rejected": 0,
            "wf_observations_deleted_obsolete": 0,
            "wf_observations_kept_pending": 0,
            "wf_observations_kept_newer": 0,
            "wf_observations_kept_invalid": 0,
            "wf_orders_seen_deleted": 0,
            "wf_orders_seen_kept_protected": 0,
            "wf_orders_seen_kept_pending": 0,
            "wf_orders_seen_kept_newer": 0,
            "wf_orders_seen_kept_invalid": 0,
            "wf_sale_applied_kept": 0,
            "wf_order_accounts_kept": 0,
        }
        delete_obs_ids: list[int] = []
        delete_seen_keys: list[tuple[str, str]] = []
        tables = {
            str(row.get("name") or "")
            for row in db.query(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                "('wf_sale_observations', 'wf_orders_seen', 'wf_sale_applied', "
                "'wf_order_accounts')"
            )
        }
        for table, key in (
            ("wf_sale_applied", "wf_sale_applied_kept"),
            ("wf_order_accounts", "wf_order_accounts_kept"),
        ):
            if table in tables:
                counts[key] = self._retention_count(db.query_one(f"SELECT COUNT(*) AS n FROM {table}"))

        pending_pairs: set[tuple[Any, Any]] = set()
        pending_protects_all = False
        if "wf_sale_observations" in tables:
            if not self._retention_has_columns(db, "wf_sale_observations", _WF_PENDING_COLUMNS):
                # Cannot tell which orders have pending observations: keep every seen row.
                pending_protects_all = True
            else:
                pending_pairs = {
                    (row.get("account"), row.get("order_id"))
                    for row in db.query(
                        "SELECT account, order_id FROM wf_sale_observations WHERE state='pending'"
                    )
                }
            if not self._retention_has_columns(db, "wf_sale_observations", _WF_OBSERVATION_COLUMNS):
                counts["wf_observations_kept_invalid"] = self._retention_count(
                    db.query_one("SELECT COUNT(*) AS n FROM wf_sale_observations")
                )
            else:
                for row in db.query(
                    "SELECT id, state, confirmed_at, last_checked, order_json "
                    "FROM wf_sale_observations ORDER BY id"
                ):
                    state = row.get("state")
                    if state == "pending":
                        counts["wf_observations_kept_pending"] += 1
                        continue
                    if state not in ("applied", "rejected", "obsolete"):
                        counts["wf_observations_kept_invalid"] += 1
                        continue
                    if not self._retention_valid_order_json(row.get("order_json")):
                        counts["wf_observations_kept_invalid"] += 1
                        continue
                    column = "last_checked" if state == "obsolete" else "confirmed_at"
                    ts = row.get(column)
                    if not self._retention_valid_ts(ts):
                        counts["wf_observations_kept_invalid"] += 1
                        continue
                    if float(ts) >= cutoff:
                        counts["wf_observations_kept_newer"] += 1
                        continue
                    obs_id = row.get("id")
                    if isinstance(obs_id, bool) or not isinstance(obs_id, int):
                        counts["wf_observations_kept_invalid"] += 1
                        continue
                    delete_obs_ids.append(int(obs_id))
                    counts["wf_observations_deleted"] += 1
                    counts[f"wf_observations_deleted_{state}"] += 1

        if "wf_orders_seen" in tables:
            if pending_protects_all or not self._retention_has_columns(
                db, "wf_orders_seen", _WF_SEEN_COLUMNS
            ):
                counts["wf_orders_seen_kept_invalid"] = self._retention_count(
                    db.query_one("SELECT COUNT(*) AS n FROM wf_orders_seen")
                )
            else:
                for row in db.query(
                    "SELECT account, order_id, baseline_qty, state, last_seen, source "
                    "FROM wf_orders_seen"
                ):
                    state = row.get("state")
                    base = row.get("baseline_qty")
                    source = row.get("source")
                    account = row.get("account")
                    order_id = row.get("order_id")
                    if state not in ("active", "gone"):
                        counts["wf_orders_seen_kept_invalid"] += 1
                        continue
                    if isinstance(base, bool) or not isinstance(base, int) or base < 0:
                        counts["wf_orders_seen_kept_invalid"] += 1
                        continue
                    if state == "active":
                        counts["wf_orders_seen_kept_protected"] += 1
                        continue
                    if base > 0:
                        counts["wf_orders_seen_kept_protected"] += 1
                        continue
                    if source in _WF_TOMBSTONE_SOURCES:
                        counts["wf_orders_seen_kept_protected"] += 1
                        continue
                    if (
                        not isinstance(account, str)
                        or not account
                        or not isinstance(order_id, str)
                        or not order_id
                        or source not in _WF_NON_TOMBSTONE_SOURCES
                    ):
                        counts["wf_orders_seen_kept_invalid"] += 1
                        continue
                    if (account, order_id) in pending_pairs:
                        counts["wf_orders_seen_kept_pending"] += 1
                        continue
                    last_seen = row.get("last_seen")
                    if not self._retention_valid_ts(last_seen):
                        counts["wf_orders_seen_kept_invalid"] += 1
                        continue
                    if float(last_seen) >= cutoff:
                        counts["wf_orders_seen_kept_newer"] += 1
                        continue
                    delete_seen_keys.append((account, order_id))
                    counts["wf_orders_seen_deleted"] += 1
        return counts, delete_obs_ids, delete_seen_keys

    def _retention_plan(
        self, cutoff: float, meta: Mapping[str, Any], reader: Optional[Any] = None
    ) -> dict[str, Any]:
        """Counts and row ids for one prune (read-only; caller owns the transaction).

        Deletion policy (deliberately conservative):

        * ``ledger_events``: only ``resolved=1``, strictly older than the cutoff and
          without an idempotency ``dedupe`` key.  Unresolved rows of any age and
          resolved rows carrying a ``dedupe`` key are kept.  Events referenced by
          ``ledger_foundry_jobs.claimed_event_id`` are also kept, so a claimed job's
          link stays valid (the job/instance tables themselves are never touched).
        * ``ledger_plat``: only rows strictly older than the cutoff that are not
          referenced by wallet pending / any conflict-chain pending / the manual
          profile confirmation's unconfirmed ids and carry no ``dedupe`` key.  An
          invalid/suspicious wallet or overlay protects the whole journal.
        * ``ledger_balance``: old rows are removed except the newest old row (the
          balance anchor at the cutoff kept for report start math); all rows at
          or after the cutoff are kept.
        * ``wf_sale_observations`` / ``wf_orders_seen``: see
          :meth:`_retention_wf_plan` — only old terminal observations and old
          empty non-tombstone gone orders without a pending observation for the
          same pair; ``wf_sale_applied`` and ``wf_order_accounts`` are never
          deleted (only counted as kept).

        ``reader`` may be a private connection adapter (``query``/``query_one``);
        the default is the shared Database connection.
        """
        protected_ids, protect_all = self._retention_protected_plat_ids(meta)
        db = reader or self.db
        kept_unresolved = self._retention_count(db.query_one(
            "SELECT COUNT(*) AS n FROM ledger_events "
            "WHERE ts < ? AND (resolved IS NULL OR resolved != 1)",
            (cutoff,),
        ))
        kept_dedupe_events = self._retention_count(db.query_one(
            "SELECT COUNT(*) AS n FROM ledger_events "
            "WHERE ts < ? AND resolved = 1 AND dedupe IS NOT NULL",
            (cutoff,),
        ))
        kept_newer_events = self._retention_count(db.query_one(
            "SELECT COUNT(*) AS n FROM ledger_events WHERE ts IS NULL OR ts >= ?",
            (cutoff,),
        ))
        candidate_event_ids = [
            int(row["id"]) for row in db.query(
                "SELECT id FROM ledger_events WHERE ts < ? AND resolved = 1 "
                "AND dedupe IS NULL ORDER BY id",
                (cutoff,),
            )
        ]
        # Foundry job rows are never pruned; keep the claim events they point at
        # instead of leaving a dangling claimed_event_id.
        job_event_ids: set[int] = set()
        for row in db.query(
            "SELECT claimed_event_id FROM ledger_foundry_jobs "
            "WHERE claimed_event_id IS NOT NULL"
        ):
            raw_id = row.get("claimed_event_id")
            if isinstance(raw_id, bool):
                continue
            try:
                job_event_ids.add(int(raw_id))
            except (TypeError, ValueError):
                continue
        delete_event_ids = [i for i in candidate_event_ids if i not in job_event_ids]
        kept_job_events = len(candidate_event_ids) - len(delete_event_ids)
        delete_plat_ids: list[int] = []
        kept_pending_plat = 0
        kept_dedupe_plat = 0
        kept_invalid_wallet_plat = 0
        for row in db.query(
            "SELECT id, dedupe FROM ledger_plat WHERE ts < ? ORDER BY id", (cutoff,)
        ):
            row_id = int(row["id"])
            if protect_all:
                kept_invalid_wallet_plat += 1
            elif row_id in protected_ids:
                kept_pending_plat += 1
            elif row.get("dedupe") is not None:
                kept_dedupe_plat += 1
            else:
                delete_plat_ids.append(row_id)
        kept_newer_plat = self._retention_count(db.query_one(
            "SELECT COUNT(*) AS n FROM ledger_plat WHERE ts IS NULL OR ts >= ?",
            (cutoff,),
        ))
        old_balances = db.query(
            "SELECT id FROM ledger_balance WHERE ts < ? ORDER BY ts ASC, id ASC",
            (cutoff,),
        )
        keep_balance_id: Optional[int] = (
            int(old_balances[-1]["id"]) if old_balances else None
        )
        delete_balance_ids = [
            int(row["id"]) for row in old_balances
            if int(row["id"]) != keep_balance_id
        ]
        kept_newer_balance = self._retention_count(db.query_one(
            "SELECT COUNT(*) AS n FROM ledger_balance WHERE ts IS NULL OR ts >= ?",
            (cutoff,),
        ))
        wf_counts, wf_delete_obs_ids, wf_delete_seen_keys = self._retention_wf_plan(
            cutoff, db
        )
        counts = {
            "before_ts": cutoff,
            "events_deleted": len(delete_event_ids),
            "plat_deleted": len(delete_plat_ids),
            "balance_deleted": len(delete_balance_ids),
            "kept_unresolved": kept_unresolved,
            "kept_dedupe_events": kept_dedupe_events,
            "kept_job_events": kept_job_events,
            "kept_pending_plat": kept_pending_plat,
            "kept_dedupe_plat": kept_dedupe_plat,
            "kept_invalid_wallet_plat": kept_invalid_wallet_plat,
            "kept_balance_anchor": 1 if keep_balance_id is not None else 0,
            "kept_newer_events": kept_newer_events,
            "kept_newer_plat": kept_newer_plat,
            "kept_newer_balance": kept_newer_balance,
        }
        counts.update(wf_counts)
        counts["changed"] = bool(
            delete_event_ids
            or delete_plat_ids
            or delete_balance_ids
            or wf_delete_obs_ids
            or wf_delete_seen_keys
        )
        return {
            "counts": counts,
            "delete_event_ids": delete_event_ids,
            "delete_plat_ids": delete_plat_ids,
            "delete_balance_ids": delete_balance_ids,
            "delete_wf_obs_ids": wf_delete_obs_ids,
            "delete_wf_seen_keys": wf_delete_seen_keys,
        }

    def _retention_reader(self) -> Optional[_LedgerConnection]:
        """Private read-only connection (WAL snapshot); None for in-memory/missing files."""
        conn: Optional[sqlite3.Connection] = None
        try:
            path = Path(self.db.path)
            if str(path) == ":memory:" or not path.is_file():
                return None
            conn = sqlite3.connect(
                path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0
            )
            conn.row_factory = sqlite3.Row
            # One deferred READ transaction = one consistent WAL snapshot for
            # all preview queries; it never takes a write lock.
            conn.execute("BEGIN")
            return _LedgerConnection(conn)
        except (AttributeError, OSError, sqlite3.Error, TypeError, ValueError):
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            return None

    def _retention_writer(self) -> Optional[_LedgerConnection]:
        """Private writable connection for the prune TX (no shared Database RLock)."""
        try:
            path = Path(self.db.path)
            if str(path) == ":memory:" or not path.is_file():
                return None
            conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            return _LedgerConnection(conn)
        except (AttributeError, OSError, sqlite3.Error, TypeError, ValueError):
            return None

    def history_retention_stats(self, before_ts: Any) -> dict[str, Any]:
        """Dry-run counts of what ``prune_history(before_ts)`` would delete/keep.

        Read-only: rows, meta and the book epoch stay untouched.  For a
        file-backed book the scan runs on a PRIVATE read-only SQLite connection
        (WAL snapshot): no write transaction / BEGIN IMMEDIATE, and the shared
        Database lock is not held while the large tables are scanned.  The same
        cutoff validation as :meth:`prune_history` applies (positive epoch
        seconds, not in the future, at least :data:`RETENTION_MIN_AGE_SECONDS`
        old).  The in-memory fallback uses plain shared reads without an
        explicit transaction (never a write lock).  Counts include the
        conservative WFM evidence policy of :meth:`_retention_wf_plan`; missing
        ``wf_*`` tables (legacy/partial DB) report zero and are never created.
        """
        cutoff = self._retention_cutoff(before_ts)
        reader = self._retention_reader()
        try:
            if reader is None:
                plan = self._retention_plan(cutoff, self._meta())
                revision = self._revision()
            else:
                plan = self._retention_plan(cutoff, self._meta(reader), reader=reader)
                revision = self._revision(reader)
        finally:
            if reader is not None:
                reader.close()
        result = dict(plan["counts"])
        result["dry_run"] = True
        result["revision"] = revision
        return result

    def _delete_ids(
        self, executor: Any, table: str, ids: list[int], chunk_size: int = 500
    ) -> int:
        """Delete rows of one internal history table by id in bounded chunks."""
        total = 0
        for start in range(0, len(ids), chunk_size):
            chunk = ids[start:start + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            total += int(
                executor.execute(
                    f"DELETE FROM {table} WHERE id IN ({placeholders})", tuple(chunk)
                )
                or 0
            )
        return total

    def _delete_wf_seen_keys(
        self, executor: Any, keys: list[tuple[str, str]], chunk_size: int = 200
    ) -> int:
        """Delete ``wf_orders_seen`` rows by their composite primary key."""
        total = 0
        for start in range(0, len(keys), chunk_size):
            chunk = keys[start:start + chunk_size]
            where = " OR ".join("(account=? AND order_id=?)" for _ in chunk)
            params: list[Any] = []
            for account, order_id in chunk:
                params.extend((account, order_id))
            total += int(
                executor.execute(
                    f"DELETE FROM wf_orders_seen WHERE {where}", tuple(params)
                )
                or 0
            )
        return total

    @staticmethod
    def _retention_result(
        counts: Mapping[str, Any],
        cutoff: float,
        at: float,
        backup_path: Optional[str],
        changed: bool,
        new_revision: int,
        revision_before: int,
    ) -> dict[str, Any]:
        result = dict(counts)
        result.update({
            "before_ts": cutoff,
            "at": at,
            "backup": backup_path,
            "changed": changed,
            "revision": new_revision,
            "revision_before": revision_before,
            "dry_run": False,
        })
        return result

    def _retention_delete_rows(
        self,
        executor: Any,
        plan: Mapping[str, Any],
        counts: Mapping[str, Any],
    ) -> None:
        deleted = 0
        for table, key in (
            ("ledger_events", "delete_event_ids"),
            ("ledger_plat", "delete_plat_ids"),
            ("ledger_balance", "delete_balance_ids"),
        ):
            ids = plan[key]
            if ids:
                deleted += self._delete_ids(executor, table, ids)
        wf_obs_ids = plan["delete_wf_obs_ids"]
        if wf_obs_ids:
            deleted += self._delete_ids(executor, "wf_sale_observations", wf_obs_ids)
        wf_seen_keys = plan["delete_wf_seen_keys"]
        if wf_seen_keys:
            deleted += self._delete_wf_seen_keys(executor, wf_seen_keys)
        expected = (
            int(counts["events_deleted"])
            + int(counts["plat_deleted"])
            + int(counts["balance_deleted"])
            + int(counts["wf_observations_deleted"])
            + int(counts["wf_orders_seen_deleted"])
        )
        if deleted != expected:
            raise LedgerError("history retention deleted an unexpected number of rows")

    def prune_history(
        self, before_ts: Any, *, backup: Optional[Any] = None
    ) -> dict[str, Any]:
        """Manually delete old LedgerX history after an optional full DB backup.

        The backup (when ``backup`` is given) is written FIRST through
        :meth:`Database.backup`; a failed backup raises before any delete code
        runs, while a successful backup file stays on disk if the following
        DELETE transaction fails and rolls back.  All deletes, the epoch bump and
        ``ledger_meta.last_retention_v1`` happen in one transaction: an error
        rolls everything back (old epoch included).  Only rows described by
        ``_retention_plan`` are touched: unresolved events of any age, events and
        platinum rows with a ``dedupe`` key, events referenced by a foundry job's
        ``claimed_event_id``, every platinum id referenced by the
        wallet pending / conflict chain / profile confirmation, the newest old
        balance anchor and all newer rows stay.  In the WFM evidence tables only
        old terminal ``wf_sale_observations`` (``applied``/``rejected`` by
        ``confirmed_at``, ``obsolete`` by ``last_checked``; valid positive finite
        time strictly before the cutoff, valid ``order_json``) and old empty
        non-tombstone gone ``wf_orders_seen`` rows (integer ``baseline_qty=0``,
        known safe source, ``last_seen`` strictly before the cutoff, no pending
        observation for the exact account+order) are deleted.  Pending
        observations of any age, positive baselines, active rows, tombstone
        sources (own_delete/own_sold/confirmed_sale), unknown/malformed rows and
        pending-protected pairs stay; ``wf_sale_applied`` (idempotency journal)
        and ``wf_order_accounts`` (markers) are never deleted.  ``ledger_state``,
        ``ledger_upgrade_ranks``, ``ledger_foundry_jobs``,
        ``ledger_equipment_instances``, every other ``ledger_meta`` key (wallet_v1,
        confirmations, scalars), ``ledger_operations``, ``inventory_*``,
        config/catalog and ``PRAGMA user_version`` are never touched.  Nothing is
        written to ``ledger_events``.

        If nothing qualifies, the call is a successful no-op (counts 0,
        ``changed=False``) and the book epoch is NOT bumped; the informational
        ``last_retention_v1`` meta record is still refreshed.  When rows are
        deleted the shared book epoch becomes ``previous + 1`` in the same
        transaction, invalidating all open reconcile tokens.  Returns the
        counts with ``backup`` (path or ``None``), ``revision``,
        ``revision_before``, ``changed``, ``at`` and ``dry_run=False``.

        A file-backed book runs the DELETE transaction on a PRIVATE writable
        SQLite connection (WAL): the shared :class:`Database` connection and its
        RLock are not held during the prune, so UI ``status()``/queries and the
        1 Hz refresh keep reading the pre-commit snapshot while the deletes run.
        Only an in-memory book falls back to the shared connection transaction.
        """
        cutoff = self._retention_cutoff(before_ts)
        backup_path: Optional[str] = None
        if backup is not None:
            backup_path = str(self.db.backup(backup))
        at = float(self._clock())
        writer = self._retention_writer()
        if writer is not None:
            return self._prune_history_private(writer, cutoff, backup_path, at)
        return self._prune_history_shared(cutoff, backup_path, at)

    def _prune_history_private(
        self,
        writer: _LedgerConnection,
        cutoff: float,
        backup_path: Optional[str],
        at: float,
    ) -> dict[str, Any]:
        """Prune via a dedicated writer connection: shared-connection readers stay free."""
        try:
            writer.execute("BEGIN IMMEDIATE")
            try:
                plan = self._retention_plan(cutoff, self._meta(writer), reader=writer)
                counts = dict(plan["counts"])
                revision_before = self._revision(writer)
                changed = bool(counts.get("changed"))
                if changed:
                    self._retention_delete_rows(writer, plan, counts)
                    new_revision = self._bump_revision(writer)
                else:
                    new_revision = revision_before
                result = self._retention_result(
                    counts, cutoff, at, backup_path, changed, new_revision,
                    revision_before,
                )
                writer.execute(
                    "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
                    (RETENTION_META_KEY, json.dumps(result, ensure_ascii=False)),
                )
                writer.execute("COMMIT")
                return result
            except BaseException:
                try:
                    writer.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            writer.close()

    def _prune_history_shared(
        self, cutoff: float, backup_path: Optional[str], at: float
    ) -> dict[str, Any]:
        """In-memory fallback: the same atomic prune on the shared connection."""
        with self.db.transaction():
            plan = self._retention_plan(cutoff, self._meta())
            counts = dict(plan["counts"])
            revision_before = self._revision()
            changed = bool(counts.get("changed"))
            if changed:
                self._retention_delete_rows(self.db, plan, counts)
                new_revision = self._bump_revision(self.db)
            else:
                new_revision = revision_before
            result = self._retention_result(
                counts, cutoff, at, backup_path, changed, new_revision, revision_before
            )
            self.db.execute(
                "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
                (RETENTION_META_KEY, json.dumps(result, ensure_ascii=False)),
            )
        return result

    def last_retention_status(self) -> Optional[dict[str, Any]]:
        """Last recorded manual retention result (``ledger_meta.last_retention_v1``)."""
        raw = self._meta().get(RETENTION_META_KEY)
        if not isinstance(raw, Mapping):
            return None
        return dict(raw)

    def clear(self) -> None:
        """Full LedgerX reset: wipe every ``ledger_*`` table atomically.

        Removes state, events, meta (including ``wallet_v1``/anchors/pending),
        upgrade ranks, the platinum journal (``ledger_plat``) and the balance
        snapshot history (``ledger_balance``) plus the typed operation audit
        (``ledger_operations``), the per-order foundry jobs
        (``ledger_foundry_jobs``) and the per-instance equipment
        (``ledger_equipment_instances``).  Foreign tables — ``inventory_*``
        (the raw AlecaFrame archive), ``wf_*`` observations/pending sales — and
        the config/catalog are not touched, and ``PRAGMA user_version`` stays as
        is.  A failed DELETE rolls the whole clear back.

        Stage 9: the shared book epoch is NOT reset.  The clear itself is a
        successful book change, so its revision becomes ``previous + 1`` (in the
        same transaction).  Otherwise a stale token from before the clear could
        match the emptied book again.  On any error the epoch stays unchanged.
        """
        with self.db.transaction():
            previous = self._revision()
            for table in (
                "ledger_state",
                "ledger_events",
                "ledger_meta",
                "ledger_upgrade_ranks",
                "ledger_plat",
                "ledger_balance",
                "ledger_operations",
                "ledger_foundry_jobs",
                "ledger_equipment_instances",
            ):
                self.db.execute(f"DELETE FROM {table}")
            self.db.execute(
                f"INSERT OR REPLACE INTO {_REVISION_TABLE} (id, revision) VALUES (1, ?)",
                (previous + 1,),
            )
