"""Persistent, accumulating OCR inventory observations (stage 19A, core only).

This module owns two non-ledger tables: ``ocr_observations`` (accumulating
quantity evidence) and ``ocr_unknowns`` (a bounded queue of OCR texts that
matched no known/owned/catalog item, i.e. ``status`` ``unknown`` or
``ambiguous``).  Both are created lazily by :class:`OcrObservationStore` in
their own transactional ``CREATE TABLE IF NOT EXISTS`` + index statements: they
are deliberately *not* in ``core.db.RUNTIME_SCHEMA_STATEMENTS`` /
``SCHEMA_VERSION`` and are never joined into LedgerX.
``InventoryLedger.clear()`` and history retention only touch their own
``ledger_*`` / ``wf_*`` tables, so observations survive both.  The unknown
queue is completely separate from observations: it never contributes to
``summary`` / ``prefill_targets`` / ``auto_apply_targets`` /
``auto_add_targets`` and is only a manual-search hint for «Сверить стеки».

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
application: only clean rows observed in the just-ended monitor session are
eligible, their value needs at least ``min_sessions`` distinct sessions (never
just repeated frames) and must be plausible against the current ledger
quantity.  Conflict rows are never auto-applied: row-level ``last_session``
cannot prove which of their values was observed in the ending session.  The
method is read-only and never changes the summary/prefill/confirm semantics.

``auto_add_targets`` is the complementary read-only selection for reliable new
catalog items: a clean provisional OCR observation (never icon-only) that is
absent from the ledger, fresh for the ending session, seen in at least
``min_sessions`` distinct sessions and whose ref is in the catalog-backed
``allowed_refs`` becomes a ``ref -> qty`` add target.  Presence placeholders
only ever target qty 1; measured provisional readings keep their measured qty.
Unknown refs, single-session sightings, conflicts and icon-only evidence stay
manual (listed in ``summary()["new_items"]``).

Provisional sightings are single-channel.  OCR sources (``"ocr"`` and
``PRESENCE_SOURCE``) own the accumulator; provisional icon sightings
(``ICON_SOURCE`` / ``ICON_PRESENCE_SOURCE``) and any other non-OCR source may
populate a provisional row only while it has no OCR evidence.  They never add
sessions or conflicts to OCR evidence and are ignored once OCR evidence
exists.  The first OCR sighting replaces icon-only/other evidence and resets
its counters, so ``seen_sessions``, ``last_session`` and ``conflict`` of a
provisional OCR row describe OCR sessions only, regardless of arrival order.

Provisional new-item observations
---------------------------------
An observation may be flagged ``provisional=True``.  This is not a measured
quantity: it marks a sighting of a ref that was *not* in the LedgerX stack
rows (the monitor only emits it for catalog-backed ``prime_blueprint`` /
``prime_part`` candidates).  When no quantity/badge was readable the row is
recorded with ``qty=1`` and a presence source (``PRESENCE_SOURCE`` for OCR,
``ICON_PRESENCE_SOURCE`` for an icon-only sighting), a placeholder and never a
claim that the stack is one.  ``summary()["new_items"]`` lists such provisional
rows whose ref is absent from ``current_rows`` (and ``new_count`` is its
length); ``prefill_targets`` / ``auto_apply_targets`` never include them and
``changed`` / ``conflicts`` / ``unchanged_count`` stay quantity-only.  A
provisional row is quantity-neutral while flagged: a real quantity observation
(non-provisional) replaces it, and :meth:`confirm_applied` (after a manual
reconcile or a reliable automatic add, selected by :meth:`auto_add_targets`)
sets the applied qty, resets the counters and clears the flag.  That makes a
confirmed new ref an ordinary observation and prevents re-prompt loops.
"""
from __future__ import annotations

import math
import re
import time
from collections.abc import Iterable, Mapping
from typing import Any, Callable, NamedTuple, Optional

_TABLE = "ocr_observations"
_INDEX = "ocr_observations_section_last_seen"
_META_TABLE = "ocr_observation_meta"
_EVIDENCE_MIGRATION_KEY = "provisional_evidence"
_EVIDENCE_MIGRATION_VERSION = "2"
#: ``source`` marker of a presence-only observation (qty=1 is a placeholder).
PRESENCE_SOURCE = "ocr_presence"
#: ``source`` marker of a sighting identified only by its icon (never auto-added).
ICON_SOURCE = "icon"
#: ``source`` marker of an icon-only sighting without a readable quantity.
ICON_PRESENCE_SOURCE = "icon_presence"
#: ``source`` of provisional evidence recorded before source tagging (untrusted).
LEGACY_SOURCE = "legacy_untrusted"
#: Sources that count as OCR evidence for provisional new items.
_OCR_SOURCES = frozenset({"ocr", PRESENCE_SOURCE})
#: Presence-only sources: qty=1 is a placeholder and the row is provisional.
_PRESENCE_SOURCES = frozenset({PRESENCE_SOURCE, ICON_PRESENCE_SOURCE})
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
    "provisional",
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
    provisional INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (section, ref, rank)
)
"""
_CREATE_INDEX = (
    "CREATE INDEX IF NOT EXISTS {index} "
    "ON ocr_observations(section, last_seen)"
).format(index=_INDEX)
_CREATE_META_TABLE = (
    "CREATE TABLE IF NOT EXISTS {table} ("
    "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
).format(table=_META_TABLE)
_SELECT_MIGRATION = "SELECT value FROM {table} WHERE key=?".format(
    table=_META_TABLE
)
_SAVE_MIGRATION = (
    "INSERT OR REPLACE INTO {table} (key, value) VALUES (?, ?)"
).format(table=_META_TABLE)
# Pre-tagging icon sightings were stored under OCR sources, so their session
# counters cannot prove OCR evidence: requalify them as untrusted non-OCR.
_INVALIDATE_LEGACY_PROVISIONAL = (
    "UPDATE ocr_observations SET source=?, seen_count=1, seen_sessions=1, "
    "alt_qty=NULL, alt_count=0, alt_sessions=0, conflict=0, last_session='' "
    "WHERE provisional=1"
)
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
    "alt_qty=NULL, alt_count=0, alt_sessions=0, conflict=0, provisional=0, "
    "last_session='', last_seen=? WHERE section=? AND ref=?"
)
_CONFIRM_KEEP_TS = (
    "UPDATE ocr_observations SET qty=?, seen_count=1, seen_sessions=1, "
    "alt_qty=NULL, alt_count=0, alt_sessions=0, conflict=0, provisional=0, "
    "last_session='' WHERE section=? AND ref=?"
)
# Replace a provisional placeholder with new evidence, resetting its history.
_REPLACE_PROVISIONAL = (
    "UPDATE ocr_observations SET qty=?, seen_count=1, seen_sessions=1, "
    "alt_qty=NULL, alt_count=0, alt_sessions=0, conflict=0, provisional=?, "
    "last_seen=?, last_session=?, raw_name=?, source=? "
    "WHERE section=? AND ref=? AND rank=?"
)
_DELETE_PROVISIONAL = (
    "DELETE FROM ocr_observations WHERE section=? AND ref=? AND provisional=1"
)

#: Maximum number of distinct OCR texts kept in the unknown/ambiguous queue.
UNKNOWN_QUEUE_LIMIT = 50
#: Cell statuses that describe a text which could not be matched reliably.
UNKNOWN_STATUSES = ("unknown", "ambiguous")
_UNKNOWN_INDEX = "ocr_unknowns_section_last_seen"
_UNKNOWN_COLUMNS = (
    "section",
    "text_key",
    "raw_text",
    "status",
    "seen_count",
    "session_count",
    "first_seen",
    "last_seen",
    "last_session",
)
_SELECT_UNKNOWN = ", ".join(_UNKNOWN_COLUMNS)
_CREATE_UNKNOWN_TABLE = """
CREATE TABLE IF NOT EXISTS ocr_unknowns (
    section TEXT NOT NULL,
    text_key TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'unknown',
    seen_count INTEGER NOT NULL DEFAULT 1,
    session_count INTEGER NOT NULL DEFAULT 1,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    last_session TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (section, text_key)
)
"""
_CREATE_UNKNOWN_INDEX = (
    "CREATE INDEX IF NOT EXISTS {index} "
    "ON ocr_unknowns(section, last_seen)"
).format(index=_UNKNOWN_INDEX)
_INSERT_UNKNOWN = (
    "INSERT INTO ocr_unknowns ({columns}) VALUES ({marks})".format(
        columns=_SELECT_UNKNOWN, marks=", ".join("?" for _ in _UNKNOWN_COLUMNS)
    )
)
_UPDATE_UNKNOWN = (
    "UPDATE ocr_unknowns SET raw_text=?, status=?, seen_count=?, session_count=?, "
    "last_seen=?, last_session=? WHERE section=? AND text_key=?"
)
_UNKNOWN_MIN_LEN = 3
_UNKNOWN_MIN_LETTERS = 3
_UNKNOWN_MAX_TEXT = 200
_WS_RE = re.compile(r"\s+")


class _Record(NamedTuple):
    """One strictly validated observation ready for the accumulator."""

    section: str
    ref: str
    qty: int
    rank: int
    raw_name: str
    source: str
    provisional: bool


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


def _resolve_provisional(
    qty: int, source: str, value: Any, name: str = "provisional"
) -> bool:
    """Validate the flag; a presence-only source implies it (qty=1 only)."""
    if not isinstance(value, bool):
        raise ValueError("%s: expected a bool" % name)
    if source in _PRESENCE_SOURCES:
        if qty != 1:
            raise ValueError(
                "%s: source %r is presence-only and requires qty=1" % (name, source)
            )
        return True
    return value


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


def normalize_unknown_text(value: Any) -> str:
    """Collapse OCR whitespace and bound the stored hint length."""
    if not isinstance(value, str):
        return ""
    text = _WS_RE.sub(" ", value).strip()
    if len(text) > _UNKNOWN_MAX_TEXT:
        text = text[:_UNKNOWN_MAX_TEXT].rstrip()
    return text


def is_meaningful_unknown_text(text: Any) -> bool:
    """Reject empty, numeric and short/punctuation-only OCR noise."""
    if not isinstance(text, str) or len(text) < _UNKNOWN_MIN_LEN:
        return False
    letters = [ch.casefold() for ch in text if ch.isalpha()]
    if len(letters) < _UNKNOWN_MIN_LETTERS or len(set(letters)) < 2:
        return False
    return True


def _unknown_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit: expected a positive integer")
    return min(limit, UNKNOWN_QUEUE_LIMIT)


def _unknown_field(cell: Any, name: str, default: Any = "") -> Any:
    if isinstance(cell, Mapping):
        return cell.get(name, default)
    return getattr(cell, name, default)


def collect_unknown_ocr_texts(
    cells: Any, *, limit: int = UNKNOWN_QUEUE_LIMIT
) -> list[dict[str, str]]:
    """Return unique meaningful ``unknown``/``ambiguous`` OCR hints.

    Only cells with one of those two statuses are considered; ``name`` is used
    when the scanner parsed one, otherwise the raw ``text``.  Empty, numeric,
    punctuation-only and short noise are skipped.  The result is de-duplicated
    by ``casefold()`` text, preserves first-seen order and is capped at
    ``limit`` (never above :data:`UNKNOWN_QUEUE_LIMIT`).  When the same text is
    seen both ways, ``ambiguous`` wins as the more informative status.
    """
    limit_n = _unknown_limit(limit)
    if isinstance(cells, (str, bytes, Mapping)):
        return []
    try:
        items = list(cells)
    except TypeError:
        return []
    out: list[dict[str, str]] = []
    by_key: dict[str, dict[str, str]] = {}
    for cell in items:
        status = str(_unknown_field(cell, "status", "") or "").strip().lower()
        if status not in UNKNOWN_STATUSES:
            continue
        name = _unknown_field(cell, "name", "")
        raw = _unknown_field(cell, "text", "")
        candidate = name if isinstance(name, str) and name.strip() else raw
        text = normalize_unknown_text(
            candidate if isinstance(candidate, str) else str(candidate or "")
        )
        if not is_meaningful_unknown_text(text):
            continue
        key = text.casefold()
        existing = by_key.get(key)
        if existing is not None:
            if status == "ambiguous":
                existing["status"] = "ambiguous"
            continue
        if len(out) >= limit_n:
            break
        entry = {"text": text, "status": status}
        by_key[key] = entry
        out.append(entry)
    return out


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
            self.db.execute(_CREATE_UNKNOWN_TABLE)
            self.db.execute(_CREATE_UNKNOWN_INDEX)
            # Older tables predate the provisional-new-item column: add it in
            # place (existing rows become ordinary, non-provisional evidence).
            columns = {
                str(row.get("name") or "")
                for row in self.db.query("PRAGMA table_info(ocr_observations)")
                if isinstance(row, Mapping)
            }
            if "provisional" not in columns:
                self.db.execute(
                    "ALTER TABLE ocr_observations ADD COLUMN "
                    "provisional INTEGER NOT NULL DEFAULT 0"
                )
            self._migrate_legacy_provisional_evidence()

    def _migrate_legacy_provisional_evidence(self) -> None:
        """One-time invalidation of provisional rows written before source tagging.

        Older versions stored icon-only sightings under the OCR sources, so
        their ``seen_sessions`` / ``conflict`` cannot prove OCR evidence.
        Every provisional row present on the first open after this migration
        is requalified as untrusted non-OCR evidence with reset counters; the
        meta marker makes the update run once per database.  Non-provisional
        (owned) observations are never touched.
        """
        self.db.execute(_CREATE_META_TABLE)
        marker = self.db.query_one(
            _SELECT_MIGRATION, (_EVIDENCE_MIGRATION_KEY,)
        )
        if (
            marker is not None
            and str(marker.get("value") or "") == _EVIDENCE_MIGRATION_VERSION
        ):
            return
        self.db.execute(_INVALIDATE_LEGACY_PROVISIONAL, (LEGACY_SOURCE,))
        self.db.execute(
            _SAVE_MIGRATION,
            (_EVIDENCE_MIGRATION_KEY, _EVIDENCE_MIGRATION_VERSION),
        )

    # ------------------------------------------------------------------ helpers
    def _resolve_ts(self, ts: Any) -> float:
        raw = self._clock() if ts is None else ts
        return _require_ts(raw, "ts" if ts is not None else "clock()")

    @staticmethod
    def _clean_batch_item(
        obs: Any, index: int, default_source: str, default_provisional: bool
    ) -> _Record:
        if not isinstance(obs, Mapping):
            raise ValueError("observations[%d]: expected a mapping" % index)
        for key in ("section", "ref", "qty"):
            if key not in obs:
                raise ValueError("observations[%d]: missing %r" % (index, key))
        qty = _require_qty(obs["qty"], "observations[%d].qty" % index)
        source = _require_str(
            obs.get("source", default_source), "observations[%d].source" % index
        )
        provisional = _resolve_provisional(
            qty,
            source,
            obs.get("provisional", default_provisional),
            "observations[%d].provisional" % index,
        )
        return _Record(
            section=_require_nonempty_str(
                obs["section"], "observations[%d].section" % index
            ),
            ref=_require_nonempty_str(obs["ref"], "observations[%d].ref" % index),
            qty=qty,
            rank=_require_rank(obs.get("rank"), "observations[%d].rank" % index),
            raw_name=_require_str(
                obs.get("raw_name", ""), "observations[%d].raw_name" % index
            ),
            source=source,
            provisional=provisional,
        )

    def _replace_provisional(
        self,
        record: _Record,
        *,
        ts: float,
        session_id: str,
        provisional: bool,
    ) -> None:
        """Replace a provisional row's evidence, resetting its counters."""
        self.db.execute(
            _REPLACE_PROVISIONAL,
            (
                record.qty,
                1 if provisional else 0,
                ts,
                session_id,
                record.raw_name,
                record.source,
                record.section,
                record.ref,
                record.rank,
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
                    1 if record.provisional else 0,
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
        provisional = int(row["provisional"] or 0)
        existing_source = str(row["source"] or "")
        existing_ocr = existing_source in _OCR_SOURCES
        record_ocr = record.source in _OCR_SOURCES
        # A presence-only row carries a qty placeholder, not a measurement.
        existing_placeholder = provisional == 1 and existing_source in _PRESENCE_SOURCES
        record_placeholder = record.source in _PRESENCE_SOURCES
        if record.provisional:
            if provisional == 0:
                if record_placeholder:
                    # Presence adds no quantity evidence to an ordinary row: do
                    # not touch qty, alternates, counts or timestamps.
                    return
                # A measured new-item observation on a normal row follows the
                # ordinary accumulation rules (it does not become provisional).
            elif record_ocr != existing_ocr:
                if record_ocr:
                    # First OCR sighting of an icon/other-only row: OCR becomes
                    # the authoritative evidence and its counters start at one.
                    self._replace_provisional(
                        record, ts=ts, session_id=session_id, provisional=True
                    )
                    return
                # Icon/other evidence never pollutes OCR evidence: no sessions,
                # no conflict and no display overwrite once OCR was seen.
                return
            elif existing_placeholder and record_placeholder:
                pass  # placeholder seen again: only count frames/sessions
            elif existing_placeholder and not record_placeholder:
                self._replace_provisional(
                    record, ts=ts, session_id=session_id, provisional=True
                )
                return
            elif record_placeholder and not existing_placeholder:
                # A measured provisional reading is stronger than a later
                # no-quantity sighting; never downgrade it to the placeholder.
                return
        elif provisional == 1:
            # The ref is observed as an owned row now: this real quantity
            # observation replaces the provisional new-item evidence.
            self._replace_provisional(
                record, ts=ts, session_id=session_id, provisional=False
            )
            return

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
        provisional: bool = False,
    ) -> dict[str, Any]:
        """Upsert/accumulate one observation and return its decoded row.

        ``ts`` defaults to the injected clock; explicit timestamps must be
        finite positive numbers.  Validation happens before the write; all
        other arguments follow the accumulation rules in the module docstring.
        ``provisional=True`` flags a new-item sighting (not a measured qty);
        a presence-only source (``PRESENCE_SOURCE`` / ``ICON_PRESENCE_SOURCE``)
        implies ``provisional=True`` with the placeholder ``qty=1`` (other qty
        values are rejected).
        """
        qty_value = _require_qty(qty, "qty")
        source_value = _require_str(source, "source")
        record = _Record(
            _require_nonempty_str(section, "section"),
            _require_nonempty_str(ref, "ref"),
            qty_value,
            _require_rank(rank, "rank"),
            _require_str(raw_name, "raw_name"),
            source_value,
            _resolve_provisional(qty_value, source_value, provisional, "provisional"),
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
        provisional: bool = False,
    ) -> int:
        """Eventually upsert many observations in ONE transaction; return count.

        Each mapping needs ``section``, ``ref``, ``qty`` and may override
        ``rank`` (default None), ``raw_name`` (default "") and ``source``
        (default: this call's ``source`` argument).  Extra keys are ignored.
        Every item is validated before the transaction starts; later items with
        the same key accumulate on top of earlier ones in the same batch.
        ``provisional`` (default: this call's argument) flags a provisional
        new-item sighting; a presence-only source (``PRESENCE_SOURCE`` /
        ``ICON_PRESENCE_SOURCE``) is always provisional and must carry the
        placeholder ``qty=1``.
        """
        _require_str(session_id, "session_id")
        _require_str(source, "source")
        if not isinstance(provisional, bool):
            raise ValueError("provisional: expected a bool")
        timestamp = self._resolve_ts(ts)
        try:
            items = list(observations)
        except TypeError:
            raise ValueError("observations: expected an iterable of mappings") from None
        clean = [
            self._clean_batch_item(obs, index, source, provisional)
            for index, obs in enumerate(items)
        ]
        if not clean:
            return 0
        with self.db.transaction():
            for record in clean:
                self._apply_observation(record, ts=timestamp, session_id=session_id)
        return len(clean)

    def record_unknown_cells(
        self,
        cells: Any,
        *,
        section: str = "stack",
        ts: Any = None,
        session_id: str = "",
    ) -> int:
        """Persist meaningful unknown/ambiguous OCR texts for manual mapping.

        ``cells`` may be :class:`ScannedCell` objects or mappings with
        ``status``/``name``/``text`` (see :func:`collect_unknown_ocr_texts`).
        Duplicate texts (``casefold()`` key) inside one call are counted once.
        A repeat increments ``seen_count`` and, for a new non-empty
        ``session_id``, ``session_count``; ``first_seen`` is kept, the latest
        ``raw_text``/``status``/``last_seen``/``last_session`` are stored and
        ``ambiguous`` always wins over ``unknown``.  The section is bounded to
        :data:`UNKNOWN_QUEUE_LIMIT` newest rows (oldest ``last_seen`` dropped).
        These rows never become observations and never reach quantity/auto-add
        selection.  One transaction; invalid input raises before any write.
        Returns the number of unique incoming texts.
        """
        section = _require_nonempty_str(section, "section")
        session_id = _require_str(session_id, "session_id")
        timestamp = self._resolve_ts(ts)
        items = collect_unknown_ocr_texts(cells, limit=UNKNOWN_QUEUE_LIMIT)
        if not items:
            return 0
        with self.db.transaction():
            for item in items:
                text = item["text"]
                key = text.casefold()
                row = self.db.query_one(
                    "SELECT * FROM ocr_unknowns WHERE section=? AND text_key=?",
                    (section, key),
                )
                if row is None:
                    self.db.execute(
                        _INSERT_UNKNOWN,
                        (
                            section,
                            key,
                            text,
                            item["status"],
                            1,
                            1,
                            timestamp,
                            timestamp,
                            session_id,
                        ),
                    )
                    continue
                new_session = (
                    session_id != ""
                    and session_id != str(row.get("last_session") or "")
                )
                status = (
                    "ambiguous"
                    if "ambiguous"
                    in (str(row.get("status") or ""), item["status"])
                    else "unknown"
                )
                self.db.execute(
                    _UPDATE_UNKNOWN,
                    (
                        text,
                        status,
                        int(row.get("seen_count") or 0) + 1,
                        int(row.get("session_count") or 0) + (1 if new_session else 0),
                        timestamp,
                        session_id,
                        section,
                        key,
                    ),
                )
            self._trim_unknowns(section)
        return len(items)

    def _trim_unknowns(self, section: str) -> None:
        """Keep only the newest UNKNOWN_QUEUE_LIMIT rows of ``section``."""
        keys = [
            str(row.get("text_key") or "")
            for row in self.db.query(
                "SELECT text_key FROM ocr_unknowns WHERE section=? "
                "ORDER BY last_seen DESC, text_key ASC",
                (section,),
            )
        ]
        for key in keys[UNKNOWN_QUEUE_LIMIT:]:
            self.db.execute(
                "DELETE FROM ocr_unknowns WHERE section=? AND text_key=?",
                (section, key),
            )

    def dismiss_unknowns(
        self, texts: Iterable[str], *, section: str = "stack"
    ) -> int:
        """Delete queued hints the user mapped/dismissed; returns rows deleted.

        Input texts are normalized like the queue key (whitespace collapsed,
        ``casefold()``); only the unknown queue is touched.
        """
        section = _require_nonempty_str(section, "section")
        if isinstance(texts, (str, bytes, Mapping)):
            raise ValueError("texts: expected an iterable of strings")
        try:
            items = list(texts)
        except TypeError:
            raise ValueError("texts: expected an iterable of strings") from None
        clean: list[str] = []
        for index, text in enumerate(items):
            clean.append(
                normalize_unknown_text(
                    _require_nonempty_str(text, "texts[%d]" % index)
                ).casefold()
            )
        if not clean:
            return 0
        deleted = 0
        with self.db.transaction():
            for key in clean:
                deleted += self.db.execute(
                    "DELETE FROM ocr_unknowns WHERE section=? AND text_key=?",
                    (section, key),
                )
        return deleted

    def confirm_applied(
        self,
        targets: Mapping[str, int],
        *,
        section: str = "stack",
        ts: Any = None,
    ) -> int:
        """Apply a successfully reconciled result to existing observations.

        ``targets`` is a mapping ``ref -> positive non-bool int`` (bounded like
        qty).  All input is validated first; unknown refs are ignored.  In one
        transaction every observation row of each target ref in ``section``
        (all ranks of that ref) gets the applied primary qty, its seen/alt
        counters reset (seen=1/1, alt=None/0/0), conflict=0, ``provisional=0``,
        last_session="", and last_seen=ts only when ``ts`` is provided.
        first_seen, raw_name and source are kept as observation history.  For a
        new ref this is the confirmation step (manual reconcile or reliable
        automatic add): a provisional qty=1 placeholder (or any provisional
        new-item row) becomes an ordinary observation with the qty that was
        actually applied.  Returns the updated row count.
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

    def dismiss_provisional(
        self, refs: Iterable[str], *, section: str = "stack"
    ) -> int:
        """Drop provisional new-item sightings the user explicitly declined.

        Used after a successful manual stack reconcile when a new draft row was
        left at 0 / removed: the provisional observation is deleted so the same
        new-item suggestion does not return on every dialog open.  Only
        ``provisional=1`` rows of ``section`` are touched; ordinary quantity
        observations (including absent/conflict rows) are never deleted.
        Invalid input raises before any write; one transaction; returns the
        number of deleted rows.
        """
        section = _require_nonempty_str(section, "section")
        if isinstance(refs, (str, bytes, Mapping)):
            raise ValueError("refs: expected an iterable of ref strings")
        try:
            items = list(refs)
        except TypeError:
            raise ValueError("refs: expected an iterable of ref strings") from None
        clean: list[str] = []
        for index, ref in enumerate(items):
            clean.append(_require_nonempty_str(ref, "refs[%d]" % index))
        if not clean:
            return 0
        deleted = 0
        with self.db.transaction():
            for ref in clean:
                deleted += self.db.execute(
                    _DELETE_PROVISIONAL, (section, ref)
                )
        return deleted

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

    def unknowns(
        self, section: Optional[str] = None, *, limit: int = UNKNOWN_QUEUE_LIMIT
    ) -> list[dict[str, Any]]:
        """Decoded queued OCR hints, newest first, capped at the queue limit."""
        limit_n = _unknown_limit(limit)
        if section is not None:
            section = _require_nonempty_str(section, "section")
            rows = self.db.query(
                "SELECT {columns} FROM ocr_unknowns WHERE section=? "
                "ORDER BY last_seen DESC, text_key ASC LIMIT ?".format(
                    columns=_SELECT_UNKNOWN
                ),
                (section, limit_n),
            )
        else:
            rows = self.db.query(
                "SELECT {columns} FROM ocr_unknowns "
                "ORDER BY last_seen DESC, text_key ASC LIMIT ?".format(
                    columns=_SELECT_UNKNOWN
                ),
                (limit_n,),
            )
        return [dict(row) for row in rows]

    def unknown_count(self, section: Optional[str] = None) -> int:
        """Number of queued unknown/ambiguous OCR hints (bounded queue)."""
        if section is None:
            row = self.db.query_one("SELECT COUNT(*) AS n FROM ocr_unknowns")
        else:
            section = _require_nonempty_str(section, "section")
            row = self.db.query_one(
                "SELECT COUNT(*) AS n FROM ocr_unknowns WHERE section=?", (section,)
            )
        return int((row or {}).get("n") or 0)

    def clear_unknowns(self, section: Optional[str] = None) -> int:
        """Delete queued OCR hints (all, or one section); reset/test helper."""
        if section is None:
            sql, params = "DELETE FROM ocr_unknowns", ()
        else:
            section = _require_nonempty_str(section, "section")
            sql, params = "DELETE FROM ocr_unknowns WHERE section=?", (section,)
        with self.db.transaction():
            return self.db.execute(sql, params)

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

        Provisional rows (new-item sightings) are quantity-neutral: they are
        never in ``changed`` / ``conflicts`` / ``unchanged_count`` (so they
        cannot reach ``prefill_targets``).  A provisional row whose ref is
        missing from ``current_rows`` is listed in ``new_items`` (same decoded
        row, plus ``observed_qty`` and ``current_qty=None``; one entry per ref,
        first in ``(ref, rank)`` order); ``new_count`` is its length.  With
        ``current_rows=None`` new_items/new_count are empty, like absent.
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
        new_items: list[dict[str, Any]] = []
        new_seen: set[str] = set()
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
            if row["provisional"] == 1:
                if (
                    current is not None
                    and not has_current
                    and row["ref"] not in new_seen
                ):
                    new_seen.add(row["ref"])
                    new_items.append(entry)
                # Never quantity evidence while provisional: no changed /
                # conflicts / unchanged contribution.
                continue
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
            "new_count": len(new_items),
            "new_items": new_items,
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
        session_id: str,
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

        Only clean rows (``conflict == 0``) whose ``last_session`` is the
        required non-empty ending monitor ``session_id`` are eligible: an old
        row is never applied by a later close.  For a clean row only the
        primary ``qty`` contributes, when it differs from the current quantity,
        is a positive int within ``1..max_qty``, and
        ``seen_sessions >= min_sessions`` (repeated frames of one session are
        not enough; ``seen_count`` is deliberately ignored).  Conflicts
        (``conflict == 1``) are never auto-applied or consulted, even when the
        row's ``last_session`` is current: that column is also refreshed by
        alternate observations and cannot prove the primary was just seen.
        Conflicts remain available to manual reconcile flows.

        Plausibility guard (inclusive at the boundary): with current ``c`` and
        candidate ``n`` the target is allowed only when
        ``max(n, c) <= max_ratio * min(n, c) + margin``.  The default
        ``3.0`` / ``10`` therefore accepts 2->9, 8->9 and 4998->5000 but rejects
        outliers such as 2->201 and 100->5.  ``max_qty`` bounds candidates
        only; a valid positive current quantity may be larger.  One target per
        ref is returned in deterministic ref order; several ranks of the same
        ref are merged and skipped if they disagree on the candidate value.
        Provisional new-item rows (``provisional == 1``) are never consulted:
        a qty=1 presence placeholder must never lower an existing stack row.
        Reliable additions of absent catalog refs are selected separately by
        :meth:`auto_add_targets`.
        """
        section = _require_nonempty_str(section, "section")
        session_id = _require_nonempty_str(session_id, "session_id")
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
            if isinstance(conflict, bool) or conflict != 0:
                continue
            if row.get("provisional") == 1:
                continue
            if row.get("last_session") != session_id:
                continue
            primary = self._auto_qty(row.get("qty"), max_qty)
            primary_sessions = self._auto_sessions(row.get("seen_sessions"))
            if (
                primary is not None
                and primary_sessions is not None
                and primary_sessions >= min_sessions
                and primary != existing
                and plausible(primary, existing)
            ):
                candidates_by_ref.setdefault(ref, set()).add(primary)

        out: dict[str, int] = {}
        for ref in sorted(candidates_by_ref):
            candidates = candidates_by_ref[ref]
            if len(candidates) == 1:
                out[ref] = next(iter(candidates))
        return out

    def auto_add_targets(
        self,
        current_rows: Mapping[str, Any],
        *,
        session_id: str,
        allowed_refs: Iterable[str],
        section: str = "stack",
        min_sessions: int = 2,
        max_qty: int = 1_000_000,
    ) -> dict[str, int]:
        """Return ``ref -> qty`` add targets for reliable new catalog items.

        Read-only counterpart of :meth:`auto_apply_targets` for refs that are
        *absent* from ``current_rows``.  Only provisional new-item rows with a
        clean history (``conflict == 0``), the ending ``session_id`` as
        ``last_session``, at least ``min_sessions`` distinct sessions and a ref
        present in ``allowed_refs`` are eligible.  The catalog universe comes
        from the caller: unknown/unmatched, ambiguous and non-catalog refs are
        refused.

        Only OCR evidence is considered: ``source == "ocr"`` (a measured
        provisional reading) or ``source == PRESENCE_SOURCE`` (the qty=1
        placeholder).  Icon-only sightings (``ICON_SOURCE`` /
        ``ICON_PRESENCE_SOURCE``) and other non-OCR sources never increment
        the OCR ``seen_sessions`` counter, never set its ``conflict`` and are
        never auto-added; the first OCR sighting replaces non-OCR evidence and
        resets the counters, while later non-OCR sightings are ignored.  They
        stay available to the manual reconcile flow.  A presence placeholder
        always targets qty 1; a measured reading keeps its exact positive
        primary qty (never downgraded to 1) and is skipped above ``max_qty``.
        Refs already in ``current_rows`` and non-provisional observations
        (however clean) are never returned.  Invalid
        ``current_rows`` entries and non-mapping arguments are treated as an
        empty ledger; invalid/blank entries of ``allowed_refs`` are ignored and
        a non-iterable value permits nothing.  Several ranks of one ref must
        agree on the qty, otherwise the ref is skipped.  One target per ref is
        returned in deterministic ref order.
        """
        section = _require_nonempty_str(section, "section")
        session_id = _require_nonempty_str(session_id, "session_id")
        if (
            isinstance(min_sessions, bool)
            or not isinstance(min_sessions, int)
            or min_sessions < 1
        ):
            raise ValueError("min_sessions: expected a positive integer")
        if isinstance(max_qty, bool) or not isinstance(max_qty, int) or max_qty < 1:
            raise ValueError("max_qty: expected a positive integer")

        allowed: set[str] = set()
        if not isinstance(allowed_refs, (str, bytes, Mapping)):
            try:
                raw_allowed = list(allowed_refs)
            except TypeError:
                raw_allowed = []
            for ref in raw_allowed:
                if isinstance(ref, str) and ref.strip():
                    allowed.add(ref)
        if not allowed:
            return {}

        current: set[str] = set()
        if isinstance(current_rows, Mapping):
            for ref, value in current_rows.items():
                if (
                    isinstance(ref, str)
                    and ref.strip() != ""
                    and isinstance(value, int)
                    and not isinstance(value, bool)
                    and value > 0
                ):
                    current.add(ref)

        candidates_by_ref: dict[str, set[int]] = {}
        for row in self.observations(section):
            ref = row.get("ref")
            if not isinstance(ref, str) or ref not in allowed or ref in current:
                continue
            conflict = row.get("conflict")
            if isinstance(conflict, bool) or conflict != 0:
                continue
            if row.get("provisional") != 1:
                continue
            source = row.get("source")
            if source not in _OCR_SOURCES:
                continue
            if row.get("last_session") != session_id:
                continue
            seen_sessions = self._auto_sessions(row.get("seen_sessions"))
            if seen_sessions is None or seen_sessions < min_sessions:
                continue
            primary = self._auto_qty(row.get("qty"), max_qty)
            if primary is None:
                continue
            if source == PRESENCE_SOURCE and primary != 1:
                continue  # defensive: the store only writes qty=1 placeholders
            candidates_by_ref.setdefault(ref, set()).add(primary)

        out: dict[str, int] = {}
        for ref in sorted(candidates_by_ref):
            candidates = candidates_by_ref[ref]
            if len(candidates) == 1:
                out[ref] = next(iter(candidates))
        return out
