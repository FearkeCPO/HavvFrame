"""Persistent, accumulating OCR inventory observations (stage 19A, core only).

This module owns exactly one non-ledger table, ``ocr_observations``.  It is
created lazily by :class:`OcrObservationStore` in its own transactional
``CREATE TABLE IF NOT EXISTS`` + index statements: it is deliberately *not* in
``core.db.RUNTIME_SCHEMA_STATEMENTS`` / ``SCHEMA_VERSION`` and is never joined
into LedgerX.  ``InventoryLedger.clear()`` and history retention only touch
their own ``ledger_*`` / ``wf_*`` tables, so observations survive both.

Rows are keyed by ``(section, ref, rank)``; ``rank=None`` is stored as ``-1``
and decoded back to ``None``.  The primary observation is ``qty`` with
``seen_count`` / ``seen_sessions``.  A different qty is kept as the single
alternate ``alt_qty`` with its own counters.  There is no per-frame deletion:
not seeing a row in the current frame or session leaves its counters/metadata
untouched (``unseen`` is never treated as zero).

Accumulation rules (``record_observation`` / ``record_observations``):

* new key -> primary qty, seen_count=seen_sessions=1, first_seen=last_seen=ts,
  no alternate, conflict=0, last_session=session_id, raw_name/source;
* qty == primary -> seen_count += 1, seen_sessions += 1 only when a non-empty
  ``session_id`` differs from the stored ``last_session``; last_seen,
  last_session, raw_name and source are refreshed;
* qty == alt_qty -> alt_count += 1, alt_sessions += 1 only for a new non-empty
  session; conflict=1; primary qty/counts are kept; row last_seen/last_session/
  raw_name/source are refreshed;
* any other qty -> it becomes alt_qty with alt_count=alt_sessions=1 (an existing
  alternate's history is replaced: only two values are modelled - the typical
  OCR case), conflict=1; the primary side is kept;
* whenever alt_count > seen_count the primary and alternate (qty/counts and
  sessions) are swapped, so the majority value becomes primary without losing
  the other side's history.  ``conflict`` stays 1 after a swap and is cleared
  only by an explicit :meth:`OcrObservationStore.confirm_applied`.

``conflict=1`` rows are always surfaced in ``summary()["conflicts"]`` and are
never part of ``changed`` / ``prefill_targets``: OCR alternatives are not
silently applied.  A caller should pass one stable non-empty ``session_id``
for every frame of an inventory-open session; switching ``last_session`` back
and forth between ids is counted as a session change by design.

``auto_apply_targets`` is the separate, conservative selection for automatic
application: a value needs at least ``min_sessions`` distinct sessions (never
just repeated frames), must be plausible against the current ledger quantity,
and a conflicting row may contribute at most one qualifying candidate.  The
method is read-only and never changes the summary/prefill/confirm semantics.
"""
from __future__ import annotations

import math
import time
from collections.abc import Iterable, Mapping
from typing import Any, Callable, NamedTuple, Optional

_TABLE = "ocr_observations"
_INDEX = "ocr_observations_section_last_seen"
_MAX_QTY = 2_147_483_647
_MAX_RANK = 2**63 - 1
_NO_RANK = -1
_COLUMNS = (
    "section",
    "ref",
    "rank",
    "qty",
    "seen_count",
    "seen_sessions",
    "alt_qty",
    "alt_count",
    "alt_sessions",
    "conflict",
    "first_seen",
    "last_seen",
    "last_session",
    "raw_name",
    "source",
)
_SELECT = ", ".join(_COLUMNS)
_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS ocr_observations (
    section TEXT NOT NULL,
    ref TEXT NOT NULL,
    rank INTEGER NOT NULL DEFAULT -1,
    qty INTEGER NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 1,
    seen_sessions INTEGER NOT NULL DEFAULT 1,
    alt_qty INTEGER,
    alt_count INTEGER NOT NULL DEFAULT 0,
    alt_sessions INTEGER NOT NULL DEFAULT 0,
    conflict INTEGER NOT NULL DEFAULT 0,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    last_session TEXT NOT NULL DEFAULT '',
    raw_name TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'ocr',
    PRIMARY KEY (section, ref, rank)
)
"""
_CREATE_INDEX = (
    "CREATE INDEX IF NOT EXISTS {index} "
    "ON ocr_observations(section, last_seen)"
).format(index=_INDEX)
_INSERT = (
    "INSERT INTO ocr_observations ({columns}) VALUES ({marks})".format(
        columns=_SELECT, marks=", ".join("?" for _ in _COLUMNS)
    )
)
_SELECT_ONE = (
    "SELECT {columns} FROM ocr_observations WHERE section=? AND ref=? AND rank=?"
).format(columns=_SELECT)
_UPDATE = (
    "UPDATE ocr_observations SET qty=?, seen_count=?, seen_sessions=?, alt_qty=?, "
    "alt_count=?, alt_sessions=?, conflict=?, last_seen=?, last_session=?, "
    "raw_name=?, source=? WHERE section=? AND ref=? AND rank=?"
)
_CONFIRM_WITH_TS = (
    "UPDATE ocr_observations SET qty=?, seen_count=1, seen_sessions=1, "
    "alt_qty=NULL, alt_count=0, alt_sessions=0, conflict=0, last_session='', "
    "last_seen=? WHERE section=? AND ref=?"
)
_CONFIRM_KEEP_TS = (
    "UPDATE ocr_observations SET qty=?, seen_count=1, seen_sessions=1, "
    "alt_qty=NULL, alt_count=0, alt_sessions=0, conflict=0, last_session='' "
    "WHERE section=? AND ref=?"
)


class _Record(NamedTuple):
    """One strictly validated observation ready for the accumulator."""

    section: str
    ref: str
    qty: int
    rank: int
    raw_name: str
    source: str


def _require_nonempty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("%s: expected a non-empty string" % name)
    return value


def _require_str(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError("%s: expected a string" % name)
    return value


def _require_qty(value: Any, name: str = "qty") -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 1
        or value > _MAX_QTY
    ):
        raise ValueError("%s: expected an integer in 1..%d" % (name, _MAX_QTY))
    return int(value)


def _require_rank(value: Any, name: str = "rank") -> int:
    """Validate None / a non-bool non-negative int; return the stored integer."""
    if value is None:
        return _NO_RANK
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
        or value > _MAX_RANK
    ):
        raise ValueError("%s: expected None or a non-negative integer" % name)
    return int(value)


def _require_ts(value: Any, name: str = "ts") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s: expected a finite positive number" % name)
    try:
        result = float(value)
    except (OverflowError, ValueError):
        raise ValueError("%s: expected a finite positive number" % name) from None
    if not math.isfinite(result) or result <= 0:
        raise ValueError("%s: expected a finite positive number" % name)
    return result


def _decode(row: Mapping[str, Any]) -> dict[str, Any]:
    """Copy a SQLite row and expose the sentinel rank as ``None``."""
    result = dict(row)
    if result.get("rank") == _NO_RANK:
        result["rank"] = None
    return result


class OcrObservationStore:
    """Persistent accumulator for autonomous OCR inventory observations.

    The store uses the shared :class:`havvframe.core.db.Database` only for its
    own table and never reads or writes LedgerX / ``inventory_*`` data.
    ``db`` errors (``DatabaseError``, ``sqlite3.Error``, ...) propagate to the
    caller; no operation swallows a database failure.  Every mutating call is
    one ``db.transaction()`` and validates all of its input before writing.
    """

    def __init__(
        self, db: Any, *, clock: Optional[Callable[[], float]] = None
    ) -> None:
        self.db = db
        self._clock = clock or time.time
        self.ensure_schema()

    # ------------------------------------------------------------------ schema
    def ensure_schema(self) -> None:
        """Create the observation table/index if missing (idempotent, own tx)."""
        with self.db.transaction():
            self.db.execute(_CREATE_TABLE)
            self.db.execute(_CREATE_INDEX)

    # ------------------------------------------------------------------ helpers
    def _resolve_ts(self, ts: Any) -> float:
        raw = self._clock() if ts is None else ts
        return _require_ts(raw, "ts" if ts is not None else "clock()")

    @staticmethod
    def _clean_batch_item(obs: Any, index: int, default_source: str) -> _Record:
        if not isinstance(obs, Mapping):
            raise ValueError("observations[%d]: expected a mapping" % index)
        for key in ("section", "ref", "qty"):
            if key not in obs:
                raise ValueError("observations[%d]: missing %r" % (index, key))
        return _Record(
            section=_require_nonempty_str(
                obs["section"], "observations[%d].section" % index
            ),
            ref=_require_nonempty_str(obs["ref"], "observations[%d].ref" % index),
            qty=_require_qty(obs["qty"], "observations[%d].qty" % index),
            rank=_require_rank(obs.get("rank"), "observations[%d].rank" % index),
            raw_name=_require_str(
                obs.get("raw_name", ""), "observations[%d].raw_name" % index
            ),
            source=_require_str(
                obs.get("source", default_source), "observations[%d].source" % index
            ),
        )

    def _apply_observation(
        self, record: _Record, *, ts: float, session_id: str
    ) -> None:
        """Accumulate one validated record inside the caller's transaction."""
        row = self.db.query_one(
            "SELECT * FROM ocr_observations WHERE section=? AND ref=? AND rank=?",
            (record.section, record.ref, record.rank),
        )
        if row is None:
            self.db.execute(
                _INSERT,
                (
                    record.section,
                    record.ref,
                    record.rank,
                    record.qty,
                    1,
                    1,
                    None,
                    0,
                    0,
                    0,
                    ts,
                    ts,
                    session_id,
                    record.raw_name,
                    record.source,
                ),
            )
            return

        primary = int(row["qty"])
        seen_count = int(row["seen_count"])
        seen_sessions = int(row["seen_sessions"])
        alt_qty = None if row["alt_qty"] is None else int(row["alt_qty"])
        alt_count = int(row["alt_count"])
        alt_sessions = int(row["alt_sessions"])
        conflict = int(row["conflict"])
        new_session = session_id != "" and session_id != row["last_session"]

        if record.qty == primary:
            seen_count += 1
            if new_session:
                seen_sessions += 1
        elif alt_qty is not None and record.qty == alt_qty:
            alt_count += 1
            if new_session:
                alt_sessions += 1
            conflict = 1
        else:
            # A different value replaces the single alternate slot (simple
            # two-value model); the primary side and its history stay intact.
            alt_qty = record.qty
            alt_count = 1
            alt_sessions = 1
            conflict = 1

        if alt_qty is not None and alt_count > seen_count:
            primary, alt_qty = alt_qty, primary
            seen_count, alt_count = alt_count, seen_count
            seen_sessions, alt_sessions = alt_sessions, seen_sessions

        self.db.execute(
            _UPDATE,
            (
                primary,
                seen_count,
                seen_sessions,
                alt_qty,
                alt_count,
                alt_sessions,
                conflict,
                ts,
                session_id,
                record.raw_name,
                record.source,
                record.section,
                record.ref,
                record.rank,
            ),
        )

    # ------------------------------------------------------------------ writes
    def record_observation(
        self,
        section: str,
        ref: str,
        qty: int,
        *,
        rank: Optional[int] = None,
        ts: Any = None,
        session_id: str = "",
        raw_name: str = "",
        source: str = "ocr",
    ) -> dict[str, Any]:
        """Upsert/accumulate one observation and return its decoded row.

        ``ts`` defaults to the injected clock; explicit timestamps must be
        finite positive numbers.  Validation happens before the write; all
        other arguments follow the accumulation rules in the module docstring.
        """
        record = _Record(
            _require_nonempty_str(section, "section"),
            _require_nonempty_str(ref, "ref"),
            _require_qty(qty, "qty"),
            _require_rank(rank, "rank"),
            _require_str(raw_name, "raw_name"),
            _require_str(source, "source"),
        )
        session_id = _require_str(session_id, "session_id")
        timestamp = self._resolve_ts(ts)
        with self.db.transaction():
            self._apply_observation(record, ts=timestamp, session_id=session_id)
            row = self.db.query_one(
                _SELECT_ONE, (record.section, record.ref, record.rank)
            )
        if row is None:
            raise RuntimeError("ocr observation disappeared after write")
        return _decode(row)

    def record_observations(
        self,
        observations: Iterable[Mapping[str, Any]],
        *,
        ts: Any = None,
        session_id: str = "",
        source: str = "ocr",
    ) -> int:
        """Eventually upsert many observations in ONE transaction; return count.

        Each mapping needs ``section``, ``ref``, ``qty`` and may override
        ``rank`` (default None), ``raw_name`` (default "") and ``source``
        (default: this call's ``source`` argument).  Extra keys are ignored.
        Every item is validated before the transaction starts; later items with
        the same key accumulate on top of earlier ones in the same batch.
        """
        _require_str(session_id, "session_id")
        _require_str(source, "source")
        timestamp = self._resolve_ts(ts)
        try:
            items = list(observations)
        except TypeError:
            raise ValueError("observations: expected an iterable of mappings") from None
        clean = [
            self._clean_batch_item(obs, index, source)
            for index, obs in enumerate(items)
        ]
        if not clean:
            return 0
        with self.db.transaction():
            for record in clean:
                self._apply_observation(record, ts=timestamp, session_id=session_id)
        return len(clean)

    def confirm_applied(
        self,
        targets: Mapping[str, int],
        *,
        section: str = "stack",
        ts: Any = None,
    ) -> int:
        """Apply a user-confirmed reconcile result to existing observations.

        ``targets`` is a mapping ``ref -> positive non-bool int`` (bounded like
        qty).  All input is validated first; unknown refs are ignored.  In one
        transaction every observation row of each target ref in ``section``
        (all ranks of that ref) gets the applied primary qty, its seen/alt
        counters reset (seen=1/1, alt=None/0/0), conflict=0, last_session="",
        and last_seen=ts only when ``ts`` is provided.  first_seen, raw_name and
        source are kept as observation history.  Returns the updated row count.
        """
        section = _require_nonempty_str(section, "section")
        if not isinstance(targets, Mapping):
            raise ValueError("targets: expected a mapping ref -> positive int")
        clean: list[tuple[str, int]] = []
        for ref, value in targets.items():
            clean.append(
                (
                    _require_nonempty_str(ref, "targets ref"),
                    _require_qty(value, "targets qty"),
                )
            )
        timestamp = None if ts is None else _require_ts(ts, "ts")
        if not clean:
            return 0
        updated = 0
        with self.db.transaction():
            for ref, qty in clean:
                if timestamp is None:
                    updated += self.db.execute(
                        _CONFIRM_KEEP_TS, (qty, section, ref)
                    )
                else:
                    updated += self.db.execute(
                        _CONFIRM_WITH_TS, (qty, timestamp, section, ref)
                    )
        return updated

    def clear(self, section: Optional[str] = None) -> int:
        """Delete observations (all, or one section); test/reset helper only.

        Returns the number of deleted rows.  It touches only this store's
        table and is not wired to any UI.
        """
        if section is None:
            sql, params = "DELETE FROM ocr_observations", ()
        else:
            section = _require_nonempty_str(section, "section")
            sql, params = "DELETE FROM ocr_observations WHERE section=?", (section,)
        with self.db.transaction():
            return self.db.execute(sql, params)

    # ------------------------------------------------------------------ reads
    def observations(self, section: Optional[str] = None) -> list[dict[str, Any]]:
        """Decoded rows (``rank`` None for -1), sorted section/ref/rank."""
        if section is not None:
            section = _require_nonempty_str(section, "section")
            rows = self.db.query(
                "SELECT {columns} FROM ocr_observations WHERE section=? "
                "ORDER BY section, ref, rank".format(columns=_SELECT),
                (section,),
            )
        else:
            rows = self.db.query(
                "SELECT {columns} FROM ocr_observations "
                "ORDER BY section, ref, rank".format(columns=_SELECT)
            )
        return [_decode(row) for row in rows]

    def summary(
        self,
        current_rows: Optional[Mapping[str, Any]] = None,
        *,
        section: str = "stack",
    ) -> dict[str, Any]:
        """Summarise observations of ``section`` against current ledger rows.

        ``current_rows`` is an optional mapping ``ref -> current ledger qty``
        (positive non-bool ints); invalid entries/values count as absent (no
        crash), as does a non-mapping argument.  With ``current_rows=None``
        the totals/conflicts still work, but changed/unchanged/absent are empty
        and changed rows carry ``current_qty=None``.

        ``changed`` contains non-conflict rows whose ref is in current_rows
        and whose primary ``qty`` differs from the current qty; every summary
        row holds all decoded columns, ``observed_qty`` (same as ``qty``) and
        ``current_qty`` (None when absent).  ``conflicts`` contains every row
        with conflict=1 (never in changed).  ``absent`` is the de-duplicated,
        stable list of observed refs missing from current_rows (including
        conflict rows); ``unchanged_count`` counts non-conflict rows that
        match.  ``last_seen`` is the max timestamp of the section or None.
        """
        section = _require_nonempty_str(section, "section")
        rows = self.observations(section)
        current: Optional[dict[str, int]] = None
        if current_rows is not None:
            current = {}
            if isinstance(current_rows, Mapping):
                for ref, value in current_rows.items():
                    if (
                        isinstance(ref, str)
                        and ref.strip() != ""
                        and isinstance(value, int)
                        and not isinstance(value, bool)
                        and value > 0
                    ):
                        current[ref] = int(value)

        changed: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        absent: list[str] = []
        absent_seen: set[str] = set()
        unchanged_count = 0
        last_seen: Optional[float] = None
        for row in rows:
            seen = row["last_seen"]
            if last_seen is None or seen > last_seen:
                last_seen = seen
            has_current = current is not None and row["ref"] in current
            current_qty = current[row["ref"]] if has_current else None
            if (
                current is not None
                and not has_current
                and row["ref"] not in absent_seen
            ):
                absent_seen.add(row["ref"])
                absent.append(row["ref"])
            entry = dict(row)
            entry["observed_qty"] = row["qty"]
            entry["current_qty"] = current_qty
            if row["conflict"] == 1:
                conflicts.append(entry)
                continue
            if not has_current:
                continue
            if row["qty"] != current_qty:
                changed.append(entry)
            else:
                unchanged_count += 1
        return {
            "section": section,
            "total": len(rows),
            "conflict_count": len(conflicts),
            "changed_count": len(changed),
            "changed": changed,
            "conflicts": conflicts,
            "unchanged_count": unchanged_count,
            "absent_count": len(absent),
            "absent": absent,
            "last_seen": last_seen,
        }

    def prefill_targets(
        self,
        current_rows: Optional[Mapping[str, Any]],
        *,
        section: str = "stack",
    ) -> dict[str, int]:
        """Return ``ref -> observed primary qty`` for safe reconcile prefill.

        Only non-conflict observations whose ref is in valid ``current_rows``
        and whose qty differs from the current qty are included: never
        conflicts, alternates, unchanged or absent rows.  If several changed
        ranks of one ref exist in a section, the last in ``(ref, rank)`` order
        wins because the contract is one qty per ref (current stack use has
        rank=None only).
        """
        targets: dict[str, int] = {}
        for row in self.summary(current_rows, section=section)["changed"]:
            targets[row["ref"]] = row["qty"]
        return targets

    @staticmethod
    def _auto_qty(value: Any, max_qty: int) -> Optional[int]:
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        if value < 1 or value > max_qty:
            return None
        return int(value)

    @staticmethod
    def _auto_sessions(value: Any) -> Optional[int]:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return int(value)

    def auto_apply_targets(
        self,
        current_rows: Mapping[str, Any],
        *,
        section: str = "stack",
        min_sessions: int = 2,
        max_ratio: float = 3.0,
        margin: int = 10,
        max_qty: int = 1_000_000,
    ) -> dict[str, int]:
        """Return conservative ``ref -> qty`` targets for automatic application.

        Read-only: observation rows are never modified and existing
        :meth:`summary` / :meth:`prefill_targets` / :meth:`confirm_applied`
        semantics are unchanged.  Only refs present in ``current_rows`` with a
        strict positive int value (bool/float/str/zero/negative are ignored,
        as is a non-mapping argument) are eligible; absent refs are never added.

        A clean row (``conflict == 0``) contributes its primary ``qty`` when it
        differs from the current quantity, is a positive int within
        ``1..max_qty``, and ``seen_sessions >= min_sessions`` (repeated frames of
        one session are not enough; ``seen_count`` is deliberately ignored).
        For a conflicting row (``conflict == 1``) the primary qty and
        ``alt_qty`` are considered separately with the same validity and
        session threshold (primary via ``seen_sessions``, alternate via
        ``alt_sessions``); candidates are de-duplicated and the row is used
        only when exactly one distinct candidate qualifies.  A conflicting row
        with zero or several qualifying candidates never contributes.

        Plausibility guard (inclusive at the boundary): with current ``c`` and
        candidate ``n`` the target is allowed only when
        ``max(n, c) <= max_ratio * min(n, c) + margin``.  The default
        ``3.0`` / ``10`` therefore accepts 2->9, 8->9 and 4998->5000 but rejects
        outliers such as 2->201 and 100->5.  The same rule applies to primary
        and alternate candidates.  ``max_qty`` bounds candidates only; a valid
        positive current quantity may be larger.  One target per ref is
        returned in deterministic ref order; several ranks of the same ref are
        merged and skipped if they disagree on the candidate value.
        """
        section = _require_nonempty_str(section, "section")
        if (
            isinstance(min_sessions, bool)
            or not isinstance(min_sessions, int)
            or min_sessions < 1
        ):
            raise ValueError("min_sessions: expected a positive integer")
        try:
            ratio = float(max_ratio)
        except (OverflowError, TypeError, ValueError):
            ratio = float("nan")
        if (
            isinstance(max_ratio, bool)
            or not isinstance(max_ratio, (int, float))
            or not math.isfinite(ratio)
            or ratio <= 0
        ):
            raise ValueError("max_ratio: expected a positive finite number")
        if isinstance(margin, bool) or not isinstance(margin, int) or margin < 0:
            raise ValueError("margin: expected a non-negative integer")
        if isinstance(max_qty, bool) or not isinstance(max_qty, int) or max_qty < 1:
            raise ValueError("max_qty: expected a positive integer")
        if not isinstance(current_rows, Mapping):
            return {}

        current: dict[str, int] = {}
        for ref, value in current_rows.items():
            if (
                isinstance(ref, str)
                and ref.strip() != ""
                and isinstance(value, int)
                and not isinstance(value, bool)
                and value > 0
            ):
                current[ref] = int(value)
        if not current:
            return {}

        def plausible(candidate: int, existing: int) -> bool:
            low = min(candidate, existing)
            high = max(candidate, existing)
            return bool(high <= ratio * low + margin)

        candidates_by_ref: dict[str, set[int]] = {}
        for row in self.observations(section):
            ref = row.get("ref")
            if not isinstance(ref, str) or ref not in current:
                continue
            existing = current[ref]
            conflict = row.get("conflict")
            if isinstance(conflict, bool) or conflict not in (0, 1):
                continue
            row_candidates: set[int] = set()
            primary = self._auto_qty(row.get("qty"), max_qty)
            primary_sessions = self._auto_sessions(row.get("seen_sessions"))
            if (
                primary is not None
                and primary_sessions is not None
                and primary_sessions >= min_sessions
                and primary != existing
                and plausible(primary, existing)
            ):
                row_candidates.add(primary)
            if conflict == 1:
                alt_raw = row.get("alt_qty")
                alt = None if alt_raw is None else self._auto_qty(alt_raw, max_qty)
                alt_sessions = self._auto_sessions(row.get("alt_sessions"))
                if (
                    alt is not None
                    and alt_sessions is not None
                    and alt_sessions >= min_sessions
                    and alt != existing
                    and plausible(alt, existing)
                ):
                    row_candidates.add(alt)
            if row_candidates:
                candidates_by_ref.setdefault(ref, set()).update(row_candidates)

        out: dict[str, int] = {}
        for ref in sorted(candidates_by_ref):
            candidates = candidates_by_ref[ref]
            if len(candidates) == 1:
                out[ref] = next(iter(candidates))
        return out
