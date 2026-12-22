"""Warframe.Market v2 client: a realistic (typical) online sell price.

Design (see docs/research/market-data.md §1, §7, §8 and docs/architecture.md §5.3):

* one endpoint only: ``GET https://api.warframe.market/v2/orders/item/{slug}/top``
  with ``Language: ru``, ``Platform: pc``, ``Crossplay: false|true`` and gzip;
* 0.3.15: the price is NOT ``sell[0]`` (the absolute cheapest order) but the
  *realistic* one — the most frequent per-item price among the 4 cheapest online
  sell orders (``realistic_order_index``).  A single bulk deal ("3 за 20" =
  6.67/шт) or a lone low outlier no longer sets the whole price; ``sell == []``
  means "no online sellers" and is negative-cached;
* in-memory cache + ``price_cache`` table (key ``(item_id, platform, crossplay)``),
  stale fallback on errors, single-flight per key, token/spacing rate limiter
  (<= 3 requests/second by default) and a background ``prefetch`` queue.

The client never logs inventory data, URLs with credentials or seller names.
Only the item slug is sent to the public Market API; no authentication is used.
"""
from __future__ import annotations

import inspect
import json
import logging
import queue
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Callable, Optional
from urllib.parse import quote as urlquote

import requests

from ..core.models import PriceQuote

log = logging.getLogger(__name__)

API_BASE = "https://api.warframe.market"
USER_AGENT = "HavvFrame/0.1 (Warframe relic reward HUD; +https://github.com/havvframe)"
PLATFORM = "pc"
TOP_PATH = "/v2/orders/item/{slug}/top"
DEFAULT_TTL = 45
DEFAULT_RATE_LIMIT_RPS = 3.0

#: 0.3.15: how many cheapest sell orders the «realistic price» heuristic looks at.
REALISTIC_WINDOW = 4

#: HTTP statuses worth retrying (rate limit / transient upstream errors).
RETRYABLE_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})

#: Columns of the runtime ``price_cache`` table, in canonical order.
_CACHE_COLUMNS: tuple[str, ...] = (
    "item_id",
    "platform",
    "crossplay",
    "min_price",
    "per_trade",
    "min_price_unit",
    "quantity",
    "seller",
    "seller_status",
    "seller_platform",
    "order_updated_at",
    "fetched_at",
    "source",
    "stale",
    "error",
    "raw_json",
)

_CREATE_CACHE_SQL = """
CREATE TABLE IF NOT EXISTS price_cache (
  item_id          TEXT NOT NULL,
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
  raw_json         TEXT,
  PRIMARY KEY (item_id, platform, crossplay),
  FOREIGN KEY (item_id) REFERENCES items(id) ON DELETE CASCADE
)
"""

_CREATE_CACHE_NEW_SQL = _CREATE_CACHE_SQL.replace(
    "CREATE TABLE IF NOT EXISTS price_cache (", "CREATE TABLE IF NOT EXISTS price_cache__new ("
)

_CREATE_CACHE_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_price_cache_fetched ON price_cache(fetched_at)"
)

_CACHE_INDEX_COLS: tuple[str, ...] = ("item_id", "platform", "crossplay")

_UPSERT_CACHE_SQL = """
INSERT INTO price_cache (
  item_id, platform, crossplay, min_price, per_trade, min_price_unit, quantity,
  seller, seller_status, seller_platform, order_updated_at, fetched_at,
  source, stale, error, raw_json
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(item_id, platform, crossplay) DO UPDATE SET
  min_price = excluded.min_price,
  per_trade = excluded.per_trade,
  min_price_unit = excluded.min_price_unit,
  quantity = excluded.quantity,
  seller = excluded.seller,
  seller_status = excluded.seller_status,
  seller_platform = excluded.seller_platform,
  order_updated_at = excluded.order_updated_at,
  fetched_at = excluded.fetched_at,
  source = excluded.source,
  stale = excluded.stale,
  error = excluded.error,
  raw_json = excluded.raw_json
"""

_SELECT_CACHE_SQL = """
SELECT min_price, per_trade, min_price_unit, quantity, seller_status,
       fetched_at, stale, error, source, raw_json
FROM price_cache
WHERE item_id = ? AND platform = ? AND crossplay = ?
"""

_INSERT_HISTORY_SQL = """
INSERT INTO price_history (item_id, fetched_at, min_price, per_trade, min_price_unit,
                           seller_status, source)
VALUES (?, ?, ?, ?, ?, ?, ?)
"""


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
class MarketError(Exception):
    """Base class for Market client errors."""


class MarketHttpError(MarketError):
    """Non-200 HTTP response from the Market API."""

    def __init__(self, status: int, message: Optional[str] = None) -> None:
        self.status = int(status)
        super().__init__(message or f"HTTP {status}")


class MarketResponseError(MarketError):
    """The API returned 200 but the payload was not usable."""


# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------
class RateLimiter:
    """Thread-safe spacing limiter: at most ``rate_limit_rps`` acquisitions/sec.

    Each caller reserves the next time slot; sleeping happens outside the lock.
    ``clock``/``sleep`` are injectable to make tests deterministic.
    """

    def __init__(
        self,
        rate_limit_rps: float = DEFAULT_RATE_LIMIT_RPS,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate_limit_rps <= 0:
            raise ValueError("rate_limit_rps must be > 0")
        self.rate_limit_rps = float(rate_limit_rps)
        self._interval = 1.0 / float(rate_limit_rps)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_slot = 0.0

    def acquire(self) -> float:
        """Block until the caller may issue a request; return the waited seconds."""
        with self._lock:
            now = self._clock()
            slot = max(now, self._next_slot)
            self._next_slot = slot + self._interval
        wait = slot - now
        if wait > 0:
            self._sleep(wait)
        return wait


# ---------------------------------------------------------------------------
# Database adapter (works with dev-core ``Database`` or a raw sqlite3 connection)
# ---------------------------------------------------------------------------
def _positional_arity(fn: Callable[..., Any]) -> tuple[int, bool]:
    """Return ``(number_of_positional_params, accepts_varargs)`` for a callable."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):  # builtins / C callables
        return (2, False)
    positional = 0
    varargs = False
    for p in sig.parameters.values():
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
            positional += 1
        elif p.kind is p.VAR_POSITIONAL:
            varargs = True
    return positional, varargs


class _DbStore:
    """Small thread-safe persistence helper for ``price_cache``/``price_history``.

    Accepts either a raw :class:`sqlite3.Connection` or a Database-like object
    exposing ``query(sql, params)`` / ``execute(sql, params)`` (the dev-core
    ``Database``). If the database is missing or a SQL statement fails, the
    client keeps working from memory (persistence is best-effort).
    """

    def __init__(self, db: Any) -> None:
        self._raw: Optional[sqlite3.Connection] = db if isinstance(db, sqlite3.Connection) else None
        self._db: Any = None if self._raw is not None else db
        self._lock = threading.RLock()
        self._schema_ready = False
        self._schema_failed = False
        self._in_raw_tx = False
        self._query_fn: Optional[Callable[..., Any]] = None
        self._execute_fn: Optional[Callable[..., Any]] = None
        if self._db is not None:
            q = getattr(self._db, "query", None)
            e = getattr(self._db, "execute", None)
            if callable(q):
                self._query_fn = q
            if callable(e):
                self._execute_fn = e

    # -- low level ---------------------------------------------------------
    @property
    def enabled(self) -> bool:
        if self._raw is not None:
            return True
        return self._query_fn is not None and self._execute_fn is not None and not self._schema_failed

    def _call(self, fn: Callable[..., Any], sql: str, params: Sequence[Any]) -> Any:
        positional, varargs = _positional_arity(fn)
        if positional >= 2:
            return fn(sql, tuple(params))
        if varargs or not positional:
            return fn(sql, *params)
        # One positional parameter: either the whole param tuple or a single value.
        if len(params) == 1:
            return fn(sql, params[0])
        return fn(sql, tuple(params))

    def _execute(self, sql: str, params: Sequence[Any] = ()) -> None:
        if self._raw is not None:
            self._raw.execute(sql, tuple(params))
            if not self._in_raw_tx:
                self._raw.commit()
            return
        if self._execute_fn is None:
            raise sqlite3.OperationalError("database is not writable")
        self._call(self._execute_fn, sql, params)

    def _query(self, sql: str, params: Sequence[Any] = ()) -> list[Any]:
        if self._raw is not None:
            cur = self._raw.execute(sql, tuple(params))
            return list(cur.fetchall())
        if self._query_fn is None:
            raise sqlite3.OperationalError("database is not queryable")
        return list(self._call(self._query_fn, sql, params) or [])

    @contextmanager
    def _transaction(self) -> Any:
        """Use the Database's transaction helper when available (atomic migration)."""
        if self._raw is not None:
            conn = self._raw
            outer = conn.in_transaction
            if not outer:
                conn.execute("BEGIN IMMEDIATE")
            self._in_raw_tx = True
            try:
                yield
            except BaseException:
                if not outer:
                    conn.rollback()
                raise
            else:
                if not outer:
                    conn.commit()
            finally:
                self._in_raw_tx = False
            return
        tx = getattr(self._db, "transaction", None)
        if callable(tx):
            with tx():
                yield
        else:
            yield

    # -- schema ------------------------------------------------------------
    def ensure_schema(self) -> bool:
        """Create/migrate ``price_cache`` to the composite (item_id, platform, crossplay) key.

        The shipped catalog schema has ``PRIMARY KEY (item_id)``. To key the cache by
        platform/crossplay without losing data we rebuild the table once, copying
        existing rows. Returns True when the table is ready.
        """
        if not self.enabled:
            return False
        with self._lock:
            if self._schema_ready:
                return True
            if self._schema_failed:
                return False
            try:
                self._migrate()
                self._schema_ready = True
                return True
            except Exception as exc:  # persistence must never break pricing
                self._schema_failed = True
                log.warning("price_cache schema setup failed (memory-only cache): %s", type(exc).__name__)
                return False

    def _migrate(self) -> None:
        rows = self._query("PRAGMA table_info(price_cache)")
        if not rows:
            self._execute(_CREATE_CACHE_SQL)
            try:
                self._execute(_CREATE_CACHE_INDEX_SQL)
            except Exception:
                pass
            return
        # PRAGMA table_info columns: cid, name, type, notnull, dflt_value, pk (1-based PK order)
        names: list[str] = [_col(r, 1, "name") for r in rows]
        pk_pairs: list[tuple[int, str]] = []
        for r in rows:
            pk_pos = int(_col(r, 5, "pk") or 0)
            if pk_pos > 0:
                pk_pairs.append((pk_pos, _col(r, 1, "name")))
        pk_pairs.sort()
        pk_cols = [name for _, name in pk_pairs]
        if pk_cols == list(_CACHE_INDEX_COLS):
            return
        select_exprs: list[str] = []
        for col in _CACHE_COLUMNS:
            if col in names:
                select_exprs.append(f'"{col}"')
            elif col == "platform":
                select_exprs.append("'pc'")
            elif col == "crossplay":
                select_exprs.append("0")
            else:
                select_exprs.append("NULL")
        cols_sql = ", ".join(f'"{c}"' for c in _CACHE_COLUMNS)
        select_sql = ", ".join(select_exprs)
        has_items = bool(
            self._query("SELECT name FROM sqlite_master WHERE type='table' AND name='items'")
        )
        create_sql = _CREATE_CACHE_NEW_SQL
        if not has_items:
            # A foreign-key reference to a missing ``items`` table would reject inserts.
            create_sql = create_sql.replace(
                ",\n  FOREIGN KEY (item_id) REFERENCES items(id) ON DELETE CASCADE", ""
            )
        with self._transaction():
            self._execute("DROP TABLE IF EXISTS price_cache__new")
            self._execute(create_sql)
            self._execute(
                f"INSERT OR REPLACE INTO price_cache__new ({cols_sql}) SELECT {select_sql} FROM price_cache"
            )
            self._execute("DROP TABLE price_cache")
            self._execute("ALTER TABLE price_cache__new RENAME TO price_cache")
        try:
            self._execute(_CREATE_CACHE_INDEX_SQL)
        except Exception:
            pass
        log.info("price_cache migrated to composite key (item_id, platform, crossplay)")

    # -- rows --------------------------------------------------------------
    def load(self, key: tuple[str, str, int]) -> Optional[PriceQuote]:
        if not self.ensure_schema():
            return None
        try:
            rows = self._query(_SELECT_CACHE_SQL, key)
        except Exception as exc:
            log.debug("price_cache read failed: %s", type(exc).__name__)
            return None
        if not rows:
            return None
        return _quote_from_row(key[0], rows[0])

    def save(self, quote: PriceQuote, *, key: tuple[str, str, int], raw: Mapping[str, Any]) -> None:
        if not self.ensure_schema():
            return
        order = raw.get("order") if isinstance(raw.get("order"), Mapping) else {}
        try:
            raw_json = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            raw_json = None
        available = bool(quote.available)
        params = (
            quote.item_id,
            key[1],
            key[2],
            int(quote.platinum) if available and quote.platinum is not None else None,
            int(quote.per_trade) if available else None,
            float(quote.unit_price) if available and quote.unit_price is not None else None,
            int(quote.quantity) if available and quote.quantity is not None else None,
            order.get("seller") if available else None,
            quote.seller_status if available else None,
            order.get("seller_platform") if available else None,
            order.get("order_updated_at") if available else None,
            int(quote.fetched_at) if quote.fetched_at is not None else int(time.time()),
            "top",
            1 if quote.stale else 0,
            quote.error,
            raw_json,
        )
        try:
            self._execute(_UPSERT_CACHE_SQL, params)
        except Exception as exc:
            log.debug("price_cache write failed: %s", type(exc).__name__)
            return
        if available:
            try:
                self._execute(
                    _INSERT_HISTORY_SQL,
                    (
                        quote.item_id,
                        int(quote.fetched_at) if quote.fetched_at is not None else int(time.time()),
                        int(quote.platinum) if quote.platinum is not None else None,
                        int(quote.per_trade),
                        float(quote.unit_price) if quote.unit_price is not None else None,
                        quote.seller_status,
                        "top",
                    ),
                )
            except Exception as exc:
                log.debug("price_history write failed: %s", type(exc).__name__)


def _quote_from_row(item_id: str, row: Any) -> PriceQuote:
    """Build a PriceQuote from a ``price_cache`` row (dict, sqlite3.Row or tuple)."""
    names = (
        "min_price",
        "per_trade",
        "min_price_unit",
        "quantity",
        "seller_status",
        "fetched_at",
        "stale",
        "error",
        "source",
        "raw_json",
    )
    if isinstance(row, Mapping):
        vals = [row.get(n) for n in names]
    else:
        vals = list(tuple(row)[:10])
        if len(vals) < 10:
            vals.extend([None] * (10 - len(vals)))
    (
        min_price,
        per_trade,
        min_price_unit,
        quantity,
        seller_status,
        fetched_at,
        stale,
        error,
        _source,
        _raw_json,
    ) = vals
    available = min_price is not None
    fetched = int(fetched_at) if fetched_at is not None else None
    stale_flag = bool(stale)
    # 0.3.15: re-derive the realistic price from the stored top sell list, so rows
    # cached by an older version already show the new price (no refetch needed).
    # 0.8.3: also replay when unavailable — a persisted arcane negative cache
    # (available=False, raw_json["arcane"]) must keep its arcane flags/slices so
    # that ``_slices_ok`` treats it as fresh until the TTL expires.
    replayed = _quote_from_raw_sell(item_id, _raw_json)
    if replayed is not None:
        return replace(replayed, fetched_at=fetched, stale=stale_flag, error=error)
    return PriceQuote(
        item_id=item_id,
        available=available,
        platinum=int(min_price) if available else None,
        per_trade=int(per_trade) if per_trade else 1,
        unit_price=float(min_price_unit) if available and min_price_unit is not None else None,
        seller_status=seller_status if available else None,
        quantity=int(quantity) if available and quantity is not None else None,
        fetched_at=fetched,
        stale=stale_flag,
        error=error,
    )


def _quote_from_raw_sell(item_id: str, raw_json: Any) -> Optional[PriceQuote]:
    """0.3.15: rebuild the quote from the stored ``sell`` list (raw_json of price_cache).

    ``raw_json`` is the PII-free snapshot saved by :meth:`MarketClient.save`
    (``sell`` = up to 5 slim orders with platinum/perTrade/quantity/status).  The
    same :func:`realistic_order_index` picks the order, so replays agree with a
    fresh fetch.  Returns None when there is no usable sell list (old/foreign row).
    """
    if not raw_json:
        return None
    try:
        raw = json.loads(raw_json) if isinstance(raw_json, (str, bytes, bytearray)) else raw_json
    except (TypeError, ValueError):
        return None
    if not isinstance(raw, Mapping):
        return None
    # 0.8.3: rank-aware arcane replay (raw_json["arcane"] written by _fetch_arcane).
    arcane_raw = raw.get("arcane")
    if isinstance(arcane_raw, Mapping):
        return _quote_from_raw_arcane(item_id, arcane_raw)
    sell = raw.get("sell")
    if not isinstance(sell, Sequence) or isinstance(sell, (str, bytes)) or not sell:
        return None
    pick = realistic_order_index(sell)
    order = sell[pick] if 0 <= pick < len(sell) else None
    if not isinstance(order, Mapping):
        return None
    got = _order_unit(order)
    if got is None:
        return None
    platinum, per_trade = got
    try:
        qty = int(order["quantity"]) if order.get("quantity") is not None else None
    except (TypeError, ValueError):
        qty = None
    status = order.get("status")
    return PriceQuote(
        item_id=item_id,
        available=True,
        platinum=platinum,
        per_trade=per_trade,
        unit_price=platinum / per_trade,
        seller_status=str(status) if status is not None else None,
        quantity=qty,
        fetched_at=None,
        stale=False,
        error=None,
    )


def _quote_from_raw_arcane(item_id: str, arcane_raw: Mapping[str, Any]) -> PriceQuote:
    """0.8.3: rebuild an arcane rank quote from ``raw_json["arcane"]``.

    Units are re-derived from the stored slim order lists with the same
    :func:`realistic_order_index` as a fresh fetch (not trusted from numbers).
    Empty both slices -> a valid negative-cache arcane quote (available=False,
    ``arcane=True`` and the fetched ``arcane_slices``).
    """
    mr_raw = arcane_raw.get("max_rank")
    try:
        mr = int(mr_raw) if mr_raw is not None else 5
    except (TypeError, ValueError):
        mr = 5
    if mr < 0:
        mr = 5
    slices: list[int] = []
    for value in arcane_raw.get("slices") or ():
        try:
            slices.append(int(value))
        except (TypeError, ValueError):
            continue
    sl = tuple(sorted(set(slices)))

    def _pick(orders: Any) -> tuple[Optional[float], Optional[Mapping[str, Any]]]:
        parsed = [o for o in (orders or ()) if isinstance(o, Mapping)]
        if not parsed:
            return None, None
        idx = realistic_order_index(parsed)
        order = parsed[idx] if 0 <= idx < len(parsed) else parsed[0]
        got = _order_unit(order)
        if got is None:
            return None, None
        return got[0] / got[1], order

    r0_unit, r0_order = _pick(arcane_raw.get("sell0"))
    mx_unit, mx_order = _pick(arcane_raw.get("sell_max"))
    base = r0_order or mx_order
    if base is None:
        return PriceQuote(
            item_id=item_id,
            available=False,
            arcane=True,
            max_rank=mr,
            arcane_slices=sl,
        )
    got = _order_unit(base) or (0, 1)
    platinum, per_trade = got
    try:
        qty = int(base["quantity"]) if base.get("quantity") is not None else None
    except (TypeError, ValueError):
        qty = None
    status = base.get("status")
    return PriceQuote(
        item_id=item_id,
        available=True,
        platinum=platinum,
        per_trade=per_trade,
        unit_price=platinum / per_trade,
        seller_status=str(status) if status is not None else None,
        quantity=qty,
        fetched_at=None,
        stale=False,
        error=None,
        arcane=True,
        max_rank=mr,
        rank0_unit=r0_unit,
        max_unit=mx_unit,
        arcane_slices=sl,
    )


# ---------------------------------------------------------------------------
# In-flight bookkeeping
# ---------------------------------------------------------------------------
@dataclass
class _Entry:
    quote: PriceQuote
    expires_at: float


class _Flight:
    __slots__ = ("event", "quote", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.quote: Optional[PriceQuote] = None
        self.error: Optional[BaseException] = None


#: F3: a flight / queued task is keyed by the cache key plus the needed arcane
#: slices, so callers needing different ``?rank=`` sets never share a result.
_FlightKey = tuple[tuple[str, str, int], tuple[int, ...]]


def _format_error(exc: BaseException) -> str:
    if isinstance(exc, MarketHttpError):
        return f"HTTP {exc.status}"
    if isinstance(exc, MarketResponseError):
        return f"bad response: {exc}"
    if isinstance(exc, requests.RequestException):
        return f"network error: {type(exc).__name__}"
    if isinstance(exc, MarketError):
        return str(exc) or type(exc).__name__
    return f"{type(exc).__name__}: {exc}"[:200]


# ---------------------------------------------------------------------------
# MarketClient
# ---------------------------------------------------------------------------
class MarketClient:
    """Cheapest online sell-order quotes from Warframe.Market v2.

    Parameters
    ----------
    db:
        Either a dev-core ``Database`` (duck-typed: ``query(sql, params)`` /
        ``execute(sql, params)``) or a raw :class:`sqlite3.Connection`, or None
        for a memory-only cache. The ``price_cache`` table is created/migrated
        lazily to the composite key ``(item_id, platform, crossplay)``. The
        shipped asset database itself is never modified (only the runtime copy).
    catalog:
        Object with ``get_item(item_id)`` and/or ``get_item_by_slug(slug)``
        (dev-core ``Catalog``). Only used to fill in an omitted slug/id.
    crossplay:
        ``False`` = same selection as the anonymous warframe.market site (PC only);
        ``True`` = include console/mobile sellers.
    ttl:
        Quote freshness in seconds (default 45; research recommends 30-60).
    rate_limit_rps:
        Outgoing request limit (default 3.0 req/s as documented by Market).

    Thread-safety: all public methods may be called from any thread. HTTP calls
    are serialized; cache state is guarded by a lock; at most one fetch per
    cache key (and, for arcanes, per needed slice set) is in flight.
    """

    def __init__(
        self,
        db: Any,
        catalog: Any,
        crossplay: bool = False,
        ttl: float = DEFAULT_TTL,
        rate_limit_rps: float = DEFAULT_RATE_LIMIT_RPS,
        *,
        platform: str = PLATFORM,
        user_agent: str = USER_AGENT,
        base_url: str = API_BASE,
        timeout: float = 15.0,
        max_retries: int = 2,
        backoff_base: float = 0.5,
        max_backoff: float = 8.0,
        failure_ttl: float = 30.0,
        session: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        prefetch_workers: int = 1,
    ) -> None:
        if ttl <= 0:
            raise ValueError("ttl must be > 0")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        self.crossplay = bool(crossplay)
        self.ttl = float(ttl)
        self.rate_limit_rps = float(rate_limit_rps)
        self.platform = str(platform or PLATFORM).lower()
        self.user_agent = user_agent
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.max_retries = int(max_retries)
        self.backoff_base = float(backoff_base)
        self.max_backoff = float(max_backoff)
        self.failure_ttl = float(failure_ttl)
        self._catalog = catalog
        self._sleep = sleep
        self._clock = clock
        self._wall = wall_clock
        self._limiter = RateLimiter(rate_limit_rps, clock=clock, sleep=sleep)
        self._session = session if session is not None else requests.Session()
        self._own_session = session is None
        self._http_lock = threading.Lock()
        self._write_lock = threading.Lock()  # F3: orders cache/DB quote writes
        self._store = _DbStore(db)

        self._state_lock = threading.RLock()
        self._mem: dict[tuple[str, str, int], _Entry] = {}
        self._flights: dict[_FlightKey, _Flight] = {}
        self._failures: dict[tuple[str, str, int], tuple[float, str]] = {}
        # 0.8.3: item_id -> (is_arcane, max_rank); filled lazily from the catalog.
        self._meta_cache: dict[str, tuple[bool, int]] = {}

        self._queue: "queue.Queue[Optional[tuple[_FlightKey, str, str, bool, Optional[tuple[int, ...]]]]]" = queue.Queue()
        self._queued: set[_FlightKey] = set()
        self._worker: Optional[threading.Thread] = None
        self._worker_lock = threading.Lock()
        self._prefetch_workers = max(1, int(prefetch_workers))
        self._closed = False

    # -- public properties -------------------------------------------------
    @property
    def platform_key(self) -> str:
        return self.platform

    @property
    def limiter(self) -> "RateLimiter":
        """Shared request limiter (the icon cache reuses it: total <= rate_limit_rps)."""
        return self._limiter

    def __enter__(self) -> "MarketClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Stop the prefetch worker and close the HTTP session (idempotent)."""
        with self._worker_lock:
            if self._closed:
                return
            self._closed = True
            worker = self._worker
            self._worker = None
        if worker is not None:
            self._queue.put(None)
            worker.join(timeout=2.0)
        if self._own_session:
            try:
                self._session.close()
            except Exception:
                pass

    def set_crossplay(self, crossplay: bool) -> None:
        """Switch the Crossplay header; caches are keyed per crossplay flag."""
        self.crossplay = bool(crossplay)

    def clear_cache(self) -> None:
        """Drop the in-memory cache (the persisted price_cache is kept)."""
        with self._state_lock:
            self._mem.clear()
            self._failures.clear()
            self._meta_cache.clear()

    # -- item resolution ---------------------------------------------------
    def _catalog_lookup(self, *, item_id: Optional[str] = None, slug: Optional[str] = None) -> dict[str, Any]:
        cat = self._catalog
        if cat is None:
            return {}
        if item_id:
            for name in ("get_item", "get_item_by_id"):
                fn = getattr(cat, name, None)
                if callable(fn):
                    try:
                        row = fn(item_id)
                    except Exception:
                        row = None
                    if row:
                        return _as_dict(row)
        if slug:
            fn = getattr(cat, "get_item_by_slug", None)
            if callable(fn):
                try:
                    row = fn(slug)
                except Exception:
                    row = None
                if row:
                    return _as_dict(row)
        return {}

    def _resolve_item(self, item: Any) -> tuple[Optional[str], Optional[str]]:
        """Return ``(item_id, slug)`` from a catalog dict, an id or a slug."""
        item_id: Optional[str] = None
        slug: Optional[str] = None
        if isinstance(item, Mapping):
            raw_id = item.get("id") or item.get("item_id")
            raw_slug = item.get("slug")
            item_id = str(raw_id) if raw_id else None
            slug = str(raw_slug) if raw_slug else None
            if item_id and not slug:
                row = self._catalog_lookup(item_id=item_id)
                slug = row.get("slug") or None
            elif slug and not item_id:
                row = self._catalog_lookup(slug=slug)
                item_id = (row.get("id") or row.get("item_id")) or None
        elif isinstance(item, str):
            row = self._catalog_lookup(item_id=item)
            if row:
                item_id = str(row.get("id") or row.get("item_id") or item)
                slug = str(row.get("slug")) if row.get("slug") else None
            else:
                row = self._catalog_lookup(slug=item)
                if row:
                    item_id = str(row.get("id") or row.get("item_id")) if (row.get("id") or row.get("item_id")) else None
                    slug = str(row.get("slug") or item)
                else:
                    item_id = item
                    slug = None
        else:
            # Tolerant fallback for sqlite3.Row and similar mappings.
            try:
                d = dict(item)
                return self._resolve_item(d)
            except Exception:
                return (None, None)
        return (item_id or None, slug or None)

    # -- arcane metadata ---------------------------------------------------
    def _arcane_meta(self, item_id: str) -> tuple[bool, int]:
        """0.8.3: ``(is_arcane, max_rank)`` for an item id, cached per client.

        Arcane = catalog row whose ``game_ref`` contains ``CosmeticEnhancers``
        and whose ``category`` is not ``mod``.  No catalog / unknown item ->
        ``(False, 5)``: the ordinary (non-arcane) path, unchanged since 0.8.2.
        """
        with self._state_lock:
            hit = self._meta_cache.get(item_id)
        if hit is not None:
            return hit
        row = self._catalog_lookup(item_id=item_id)
        out = (is_arcane_row(row), arcane_max_rank(row)) if row else (False, 5)
        with self._state_lock:
            self._meta_cache[item_id] = out
        return out

    # -- quoting -----------------------------------------------------------
    def get_quote(self, item: Any, force: bool = False, *, ranks: Optional[Iterable[Any]] = None) -> PriceQuote:
        """Return the cheapest online sell-order quote for ``item``.

        ``item`` is a catalog dict (``id``/``slug``), an item id or a slug.
        Fresh cache hits return immediately; ``force=True`` bypasses freshness
        (but still coalesces with an in-flight request for the same key and, for
        arcanes, the same needed slice set).
        Errors never raise: they produce a stale cached quote when possible, or
        an unavailable quote with ``error`` set.

        0.8.3: for arcane items ``ranks`` selects which ``?rank=`` slices are
        needed for the displayed copies (``None`` = both rank 0 and max rank).
        A fresh cached quote missing a needed slice is refetched, so 0.8.2 rows
        (``raw_json`` without ``"arcane"``) are transparently re-queried.
        F3: a flight is keyed by the needed slice set too, so a caller never
        waits on a fetch that lacks its slices; such a caller fetches its own.
        """
        item_id, slug = self._resolve_item(item)
        if not item_id:
            return PriceQuote(
                item_id="",
                available=False,
                fetched_at=int(time.time()),
                error="invalid item: no item_id",
            )
        if not slug:
            return PriceQuote(
                item_id=item_id,
                available=False,
                fetched_at=int(time.time()),
                error="no market slug",
            )

        key = (item_id, self.platform, 1 if self.crossplay else 0)
        now_wall = self._wall()
        is_arc, max_rank = self._arcane_meta(item_id)
        needed: tuple[int, ...] = _needed_slices(ranks, max_rank) if is_arc else ()
        # F3: only callers that need the same arcane slices may share a flight.
        flight_key = (key, needed)

        with self._state_lock:
            entry = self._mem.get(key)
            if entry is not None and entry.expires_at > now_wall and not force:
                if not is_arc or _slices_ok(entry.quote, needed):
                    return replace(entry.quote)
            if not force:
                failure = self._failures.get(key)
                if failure is not None and failure[0] > now_wall:
                    stale = self._stale_from_memory_locked(key, failure[1])
                    if stale is not None:
                        return replace(stale)
                    # No memory entry: fall back to the persisted last-good quote
                    # (or a plain error quote) without hitting the API again.
                    return self._stale_or_error(key, item_id, failure[1])
            flight = self._flights.get(flight_key)
            leader = flight is None
            if leader:
                flight = _Flight()
                self._flights[flight_key] = flight

        if not leader:
            # Another thread is already fetching this key: wait for its result.
            flight.event.wait(timeout=self.timeout + self.max_backoff * (self.max_retries + 1) + 5.0)
            if flight.quote is not None:
                return replace(flight.quote)
            return self._stale_or_error(key, item_id, _format_error(flight.error) if flight.error else "request failed")

        quote: Optional[PriceQuote] = None
        try:
            if is_arc:
                quote, raw = self._fetch_arcane(slug, item_id, max_rank, needed)
            else:
                quote, raw = self._fetch(slug, item_id)
        except Exception as exc:  # noqa: BLE001 - public API must not raise
            err = _format_error(exc)
            log.info("quote failed for %s: %s", slug, err)
            with self._state_lock:
                self._failures[key] = (self._wall() + self.failure_ttl, err)
            quote = self._stale_or_error(key, item_id, err)
        else:
            self._commit_quote(key, quote, raw, is_arc)
        finally:
            with self._state_lock:
                flight.quote = quote
                flight.error = None
                self._flights.pop(flight_key, None)
                flight.event.set()
        return replace(quote)

    def _commit_quote(
        self, key: tuple[str, str, int], quote: PriceQuote, raw: Mapping[str, Any], is_arc: bool
    ) -> None:
        """F3: cache + persist a fetched quote without downgrading a fuller one.

        A narrow arcane fetch (e.g. ``ranks=[0]``) can finish after a wider one
        (``ranks=[0, 5]``).  ``peek_quote``/``cached_quote`` do not know the
        requested ranks, so replacing a fresh full quote with a partial one
        would bring the formula estimate back.  Writers are serialized so the
        in-memory entry and the persisted row keep the same (fuller) version.
        """
        with self._write_lock:
            with self._state_lock:
                self._failures.pop(key, None)
                entry = self._mem.get(key)
                wider_in_memory = (
                    entry is not None
                    and entry.expires_at > self._wall()
                    and _supersedes(entry.quote, quote)
                )
            if wider_in_memory:
                return
            if is_arc and not _is_full_arcane(quote):
                # A fresh wider quote may exist only in the DB (cold memory).
                persisted: Optional[PriceQuote] = None
                try:
                    persisted = self._store.load(key)
                except Exception as exc:  # pragma: no cover - defensive
                    log.debug("price_cache read failed: %s", type(exc).__name__)
                if (
                    persisted is not None
                    and persisted.fetched_at is not None
                    and persisted.fetched_at + self.ttl > self._wall()
                    and _supersedes(persisted, quote)
                ):
                    with self._state_lock:
                        self._mem[key] = _Entry(
                            quote=persisted, expires_at=persisted.fetched_at + self.ttl
                        )
                    return
            with self._state_lock:
                self._mem[key] = _Entry(quote=quote, expires_at=self._wall() + self.ttl)
            try:
                self._store.save(quote, key=key, raw=raw)
            except Exception as exc:  # pragma: no cover - defensive
                log.debug("price_cache save failed: %s", type(exc).__name__)

    def peek_quote(self, item_id: str, *, crossplay: Optional[bool] = None) -> Optional[PriceQuote]:
        """Memory-only cache lookup: no DB, no network — for frequent UI polling.

        Returns a copy of the in-memory quote (``stale=True`` when expired) or
        ``None`` when this item is not in memory.  Unlike :meth:`cached_quote`
        it never touches SQLite, so timers can call it for hundreds of items.
        """
        key = (
            str(item_id),
            self.platform,
            1 if (self.crossplay if crossplay is None else bool(crossplay)) else 0,
        )
        with self._state_lock:
            entry = self._mem.get(key)
        if entry is None:
            return None
        out = replace(entry.quote)
        if entry.expires_at <= self._wall():
            out.stale = True
        return out

    def warm_cache_from_store(self, limit: int = 5000) -> int:
        """Load persisted ``price_cache`` rows into memory (once per call).

        The UI polls hundreds of cached quotes (Relics: 250 rows × 6 rewards);
        after warming, :meth:`peek_quote`/`cached_quote` answer from memory and do
        not hit SQLite per item.  Best-effort; returns the number loaded.
        """
        sql = (
            "SELECT item_id, platform, crossplay, min_price, per_trade, min_price_unit, "
            "quantity, seller_status, fetched_at, stale, error, source, raw_json "
            "FROM price_cache LIMIT ?"
        )
        try:
            rows = self._store._query(sql, (int(limit),))
        except Exception:
            return 0
        loaded = 0
        want_cross = 1 if self.crossplay else 0
        with self._state_lock:
            for r in rows:
                try:
                    get = r.get if isinstance(r, Mapping) else (lambda k, r=r: r[k])
                    item_id = get("item_id")
                    if not item_id or get("platform") != self.platform:
                        continue
                    try:
                        if int(get("crossplay") or 0) != want_cross:
                            continue
                    except (TypeError, ValueError):
                        continue
                    key = (str(item_id), self.platform, want_cross)
                    if key in self._mem:
                        continue
                    quote = _quote_from_row(str(item_id), r)
                    expires = (quote.fetched_at or 0) + self.ttl
                    self._mem[key] = _Entry(quote=quote, expires_at=expires)
                    loaded += 1
                except Exception:
                    continue
        return loaded

    def cached_quote(
        self, item_id: str, *, crossplay: Optional[bool] = None, include_stale: bool = True
    ) -> Optional[PriceQuote]:
        """Return the last known quote for ``item_id`` without any network call.

        Expired entries are returned with ``stale=True`` (unless
        ``include_stale=False``). Returns None when nothing is cached.
        """
        key = (
            str(item_id),
            self.platform,
            1 if (self.crossplay if crossplay is None else bool(crossplay)) else 0,
        )
        now_wall = self._wall()
        with self._state_lock:
            entry = self._mem.get(key)
        if entry is None:
            persisted = self._store.load(key)
            if persisted is None:
                return None
            expires_at = (persisted.fetched_at or 0) + self.ttl
            entry = _Entry(quote=persisted, expires_at=expires_at)
            with self._state_lock:
                self._mem.setdefault(key, entry)
        fresh = entry.expires_at > now_wall
        if not fresh and not include_stale:
            return None
        out = replace(entry.quote)
        if not fresh:
            out.stale = True
        return out

    # -- prefetch ----------------------------------------------------------
    def prefetch(self, items: Iterable[Any], force: bool = False) -> int:
        """Queue background refreshes for ``items``; returns how many were queued.

        Items already fresh in cache (for the needed slices), already queued, or
        currently being fetched for the same needed slice set are skipped.  F3:
        a queued/in-flight fetch for a different arcane slice set does not
        swallow this request — it is queued separately under its own slice key.
        The worker uses the same rate limiter as :meth:`get_quote`, so total
        request throughput stays <= rate_limit_rps.

        0.8.3: an item may carry ``"ranks": [0, 5, ...]`` (the ranks of the
        inventory copies shown); only the needed ``?rank=`` slices are fetched.
        Without ``ranks`` an arcane fetches both slices (rank 0 and max rank).
        Duplicate item ids in one call are merged (union of their ranks).
        """
        if self._closed:
            return 0
        queued = 0
        now_wall = self._wall()
        merged = self._merge_prefetch_items(items)
        for item_id, slug, ranks in merged:
            is_arc, max_rank = self._arcane_meta(item_id)
            needed: Optional[tuple[int, ...]] = _needed_slices(ranks, max_rank) if is_arc else None
            key = (item_id, self.platform, 1 if self.crossplay else 0)
            flight_key = (key, needed or ())
            with self._state_lock:
                entry = self._mem.get(key)
                if not force and entry is not None and entry.expires_at > now_wall:
                    if not is_arc or _slices_ok(entry.quote, needed or ()):
                        continue
                if flight_key in self._queued or flight_key in self._flights:
                    continue
                self._queued.add(flight_key)
            self._queue.put((flight_key, slug, item_id, force, needed))
            queued += 1
        if queued:
            self._ensure_worker()
        return queued

    def _merge_prefetch_items(self, items: Iterable[Any]) -> list[tuple[str, str, Optional[list[Any]]]]:
        """Resolve prefetch entries and merge duplicate item ids (0.8.3).

        Returns ``(item_id, slug, ranks)`` in first-seen order; ``ranks`` is
        ``None`` when any occurrence had no ``ranks`` (= all needed slices).
        """
        merged: dict[str, tuple[str, Optional[list[Any]]]] = {}
        order: list[str] = []
        for item in items or ():
            item_id, slug = self._resolve_item(item)
            if not item_id or not slug:
                continue
            raw_ranks = item.get("ranks") if isinstance(item, Mapping) else None
            if raw_ranks is None:
                ranks: Optional[list[Any]] = None
            elif isinstance(raw_ranks, (str, bytes)):
                ranks = [raw_ranks]
            else:
                try:
                    ranks = list(raw_ranks)
                except TypeError:
                    ranks = [raw_ranks]
            cur = merged.get(item_id)
            if cur is None:
                merged[item_id] = (slug, ranks)
                order.append(item_id)
                continue
            prev_slug, prev_ranks = cur
            if prev_ranks is None or ranks is None:
                new_ranks: Optional[list[Any]] = None
            else:
                new_ranks = prev_ranks + ranks
            merged[item_id] = (slug or prev_slug, new_ranks)
        return [(item_id, merged[item_id][0], merged[item_id][1]) for item_id in order]

    def wait_prefetch(self, timeout: Optional[float] = None) -> bool:
        """Block until the prefetch queue is drained. Returns False on timeout."""
        if self._worker is None:
            return True
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._queue.all_tasks_done:
            while self._queue.unfinished_tasks:
                if deadline is None:
                    self._queue.all_tasks_done.wait()
                else:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    self._queue.all_tasks_done.wait(remaining)
        return True

    def _ensure_worker(self) -> None:
        with self._worker_lock:
            if self._closed or self._worker is not None:
                return
            worker = threading.Thread(
                target=self._prefetch_loop,
                name="havvframe-market-prefetch",
                daemon=True,
            )
            self._worker = worker
            worker.start()

    def _prefetch_loop(self) -> None:
        while True:
            task = self._queue.get()
            try:
                if task is None:
                    return
                flight_key, slug, item_id, force, ranks = task
                with self._state_lock:
                    self._queued.discard(flight_key)
                try:
                    self.get_quote({"id": item_id, "slug": slug}, force=force, ranks=ranks)
                except Exception as exc:  # pragma: no cover - defensive
                    log.debug("prefetch failed for %s: %s", slug, _format_error(exc))
            finally:
                self._queue.task_done()

    # -- stale / error fallbacks ------------------------------------------
    def _stale_from_memory_locked(
        self, key: tuple[str, str, int], error: Optional[str] = None
    ) -> Optional[PriceQuote]:
        entry = self._mem.get(key)
        if entry is None:
            return None
        return replace(entry.quote, stale=True, error=error)

    def _stale_or_error(self, key: tuple[str, str, int], item_id: str, error: str) -> PriceQuote:
        """Last good quote (memory, then DB) marked stale, else unavailable+error."""
        with self._state_lock:
            entry = self._mem.get(key)
            if entry is not None:
                return replace(entry.quote, stale=True, error=error)
        persisted = self._store.load(key)
        if persisted is not None:
            stale = replace(persisted, stale=True, error=error)
            with self._state_lock:
                self._mem.setdefault(key, _Entry(quote=stale, expires_at=0.0))
            return stale
        return PriceQuote(
            item_id=item_id,
            available=False,
            fetched_at=None,
            stale=False,
            error=error,
        )

    # -- HTTP --------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "Language": "ru",
            "Platform": self.platform,
            "Crossplay": "true" if self.crossplay else "false",
        }

    def _fetch(self, slug: str, item_id: str) -> tuple[PriceQuote, dict[str, Any]]:
        """Non-arcane path (unchanged since 0.8.2): one GET of the plain ``/top``."""
        url = f"{self.base_url}{TOP_PATH.format(slug=urlquote(slug, safe=''))}"
        return self._fetch_json(url, slug, lambda payload: self._parse_top(payload, item_id))

    def _fetch_json(self, url: str, slug: str, parse: Callable[[Any], Any]) -> Any:
        """Shared HTTP loop: limiter -> GET -> 200: parse -> retry/backoff.

        0.8.3: extracted from the former ``_fetch`` without changing its
        behaviour: the same limiter / ``_http_lock`` / headers / retries
        (including a malformed 200 payload being retried) / backoff, and the
        same non-retryable ``MarketHttpError`` raise.  ``parse(payload)`` may
        raise :class:`MarketResponseError` to trigger a retry.
        """
        headers = self._headers()
        attempts = self.max_retries + 1
        last_error: Optional[BaseException] = None
        for attempt in range(attempts):
            self._limiter.acquire()
            retry_after: Optional[float] = None
            try:
                with self._http_lock:
                    response = self._session.get(url, headers=headers, timeout=self.timeout)
                status = int(getattr(response, "status_code", 0) or 0)
            except requests.RequestException as exc:
                last_error = exc
            except Exception as exc:  # e.g. fake session / transport bug
                last_error = exc
            else:
                if status == 200:
                    try:
                        payload = response.json()
                    except Exception as exc:  # invalid JSON
                        last_error = MarketResponseError("invalid JSON")
                        _ = exc
                    else:
                        try:
                            return parse(payload)
                        except MarketResponseError as exc:
                            # Truncated/mangled responses are transient too: retry with backoff.
                            last_error = exc
                elif status in RETRYABLE_STATUSES:
                    last_error = MarketHttpError(status)
                    retry_after = _parse_retry_after(getattr(response, "headers", None))
                else:
                    raise MarketHttpError(status)
            if attempt < attempts - 1:
                delay = self.backoff_base * (2 ** attempt)
                if retry_after is not None:
                    delay = retry_after
                delay = max(0.0, min(delay, self.max_backoff))
                log.debug("market retry %d/%d for %s after %s", attempt + 1, attempts - 1, slug, _format_error(last_error) if last_error else "error")
                if delay > 0:
                    self._sleep(delay)
        if last_error is None:  # pragma: no cover - loop always sets it
            last_error = MarketError("request failed")
        raise last_error

    def _parse_slice(self, payload: Any) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """0.8.3: parse a ``/top?rank=N`` response: ``(chosen | None, slim_sell, slim_buy)``."""
        if not isinstance(payload, Mapping):
            raise MarketResponseError("payload is not an object")
        if payload.get("error"):
            raise MarketResponseError("API error")
        data = payload.get("data")
        if not isinstance(data, Mapping):
            raise MarketResponseError("missing data")
        if "sell" not in data:
            raise MarketResponseError("missing sell list")
        sell = data.get("sell") or []
        if not isinstance(sell, Sequence) or isinstance(sell, (str, bytes)):
            raise MarketResponseError("malformed sell list")
        chosen, slim = _slice_choice(sell)
        buy = data.get("buy")
        if not isinstance(buy, Sequence) or isinstance(buy, (str, bytes)):
            buy = []
        buy_slim = [_slim_order(o) for o in buy[:5] if isinstance(o, Mapping)]
        return chosen, slim, buy_slim

    def _fetch_arcane(
        self,
        slug: str,
        item_id: str,
        max_rank: int,
        slices: Sequence[int],
    ) -> tuple[PriceQuote, dict[str, Any]]:
        """0.8.3: rank-aware arcane quote from one or two ``/top?rank=`` requests.

        Every slice goes through :meth:`_fetch_json` (same limiter/lock/retries).
        An empty ``sell`` with 200 is a valid empty slice; a 400 for a slice
        (``app.field.unsupportedValue``, e.g. stale ``max_rank``) is treated as
        an empty slice too.  Other slice errors are recorded in
        ``raw["arcane"]["errors"]``; only when every slice failed is the last
        error raised (so ``get_quote`` can fall back to stale / error).
        """
        now = int(self._wall())
        base = f"{self.base_url}{TOP_PATH.format(slug=urlquote(slug, safe=''))}"
        chosen: dict[int, Optional[dict[str, Any]]] = {}
        slims: dict[int, list[dict[str, Any]]] = {}
        buys: list[dict[str, Any]] = []
        errors: dict[str, Optional[str]] = {}
        any_ok = False
        last_error: Optional[BaseException] = None
        for raw_rank in slices:
            r = int(raw_rank)
            url = base + f"?rank={r}"
            try:
                ch, slim, buy_slim = self._fetch_json(
                    url, slug, lambda payload: self._parse_slice(payload)
                )
            except MarketHttpError as exc:
                errors[str(r)] = f"HTTP {exc.status}"
                if exc.status == 400:
                    # app.field.unsupportedValue: no such rank for this item.
                    any_ok = True
                    log.info("arcane slice rank=%s unsupported for %s (HTTP 400)", r, slug)
                    continue
                last_error = exc
                log.info("arcane slice rank=%s failed for %s: HTTP %s", r, slug, exc.status)
                continue
            except Exception as exc:  # network / bad payload after retries
                errors[str(r)] = _format_error(exc)
                last_error = exc
                log.info("arcane slice rank=%s failed for %s: %s", r, slug, errors[str(r)])
                continue
            any_ok = True
            errors[str(r)] = None
            chosen[r] = ch
            slims[r] = slim
            if r == 0:
                buys = buy_slim
        if not any_ok and last_error is not None:
            raise last_error
        r0 = chosen.get(0)
        mx = chosen.get(max_rank) if max_rank != 0 else r0
        base_ch = r0 or mx
        slice_tuple = tuple(sorted(int(x) for x in slices))
        quote = PriceQuote(
            item_id=item_id,
            available=bool(base_ch),
            platinum=(base_ch or {}).get("platinum"),
            per_trade=(base_ch or {}).get("per_trade", 1),
            unit_price=(base_ch or {}).get("unit"),
            seller_status=(base_ch or {}).get("status"),
            quantity=(base_ch or {}).get("quantity"),
            fetched_at=now,
            stale=False,
            error=None,
            arcane=True,
            max_rank=max_rank,
            rank0_unit=(r0 or {}).get("unit"),
            max_unit=(mx or {}).get("unit"),
            arcane_slices=slice_tuple,
        )
        raw = {
            "platform": self.platform,
            "crossplay": self.crossplay,
            "fetched_at": now,
            "sell": slims.get(0, []),
            "buy": buys,
            "order": {},
            "arcane": {
                "max_rank": max_rank,
                "slices": list(slice_tuple),
                "sell0": slims.get(0, []),
                "sell_max": slims.get(max_rank, []),
                "errors": errors,
            },
        }
        return quote, raw

    def _parse_top(self, payload: Any, item_id: str) -> tuple[PriceQuote, dict[str, Any]]:
        if not isinstance(payload, Mapping):
            raise MarketResponseError("payload is not an object")
        api_error = payload.get("error")
        if api_error:
            raise MarketResponseError("API error")
        data = payload.get("data")
        if not isinstance(data, Mapping):
            raise MarketResponseError("missing data")
        if "sell" not in data:
            raise MarketResponseError("missing sell list")
        sell = data.get("sell") or []
        if not isinstance(sell, Sequence) or isinstance(sell, (str, bytes)):
            raise MarketResponseError("malformed sell list")
        buy = data.get("buy")
        if not isinstance(buy, Sequence) or isinstance(buy, (str, bytes)):
            buy = []
        now = int(self._wall())
        raw: dict[str, Any] = {
            "platform": self.platform,
            "crossplay": self.crossplay,
            "fetched_at": now,
            "sell": [_slim_order(o) for o in sell[:5] if isinstance(o, Mapping)],
            "buy": [_slim_order(o) for o in buy[:5] if isinstance(o, Mapping)],
            "order": {},
        }
        if not sell:
            # No online sellers: a valid, negative-cacheable answer (not an error).
            return (
                PriceQuote(
                    item_id=item_id,
                    available=False,
                    per_trade=1,
                    fetched_at=now,
                    stale=False,
                    error=None,
                ),
                raw,
            )
        # 0.3.15: realistic price — the typical per-item price among the 4 cheapest
        # orders, not necessarily the absolute cheapest order (sell[0]).
        pick = realistic_order_index(sell)
        order = sell[pick] if 0 <= pick < len(sell) else sell[0]
        if not isinstance(order, Mapping):
            raise MarketResponseError("malformed sell order")
        try:
            platinum = int(order["platinum"])
            per_trade = int(order.get("perTrade") or 1)
        except (KeyError, TypeError, ValueError) as exc:
            raise MarketResponseError("malformed platinum/perTrade") from exc
        if per_trade <= 0:
            per_trade = 1
        user = order.get("user") if isinstance(order.get("user"), Mapping) else {}
        quantity: Optional[int]
        try:
            quantity = int(order["quantity"]) if order.get("quantity") is not None else None
        except (TypeError, ValueError):
            quantity = None
        status = user.get("status")
        status = str(status) if status is not None else None
        raw["order"] = {
            "seller": user.get("ingameName"),
            "seller_platform": user.get("platform"),
            "order_updated_at": order.get("updatedAt"),
        }
        quote = PriceQuote(
            item_id=item_id,
            available=True,
            platinum=platinum,
            per_trade=per_trade,
            unit_price=platinum / per_trade,
            seller_status=status,
            quantity=quantity,
            fetched_at=now,
            stale=False,
            error=None,
        )
        return quote, raw


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _order_unit(order: Mapping[str, Any]) -> Optional[tuple[int, int]]:
    """``(platinum, perTrade)`` of a sell order, or None when it is malformed."""
    try:
        platinum = int(order["platinum"])
        per_trade = int(order.get("perTrade") or 1)
    except (KeyError, TypeError, ValueError):
        return None
    if platinum <= 0:
        return None
    if per_trade <= 0:
        per_trade = 1
    return platinum, per_trade


def realistic_order_index(orders: Sequence[Any]) -> int:
    """Pick the *realistic* sell order among the cheapest ones (0.3.15).

    Old behaviour (``sell[0]``): the absolute cheapest order set the price, so one
    bulk deal or a single low outlier distorted it.  Live 2026-12-20: «Мистическая
    Ярость» showed 20 (it is "20 за 3 шт" = 6.67/шт) while the market really asks
    8 плат. per item (three orders at 8).

    Rule: take the up-to-4 cheapest orders (per-item price = ``platinum / perTrade``),
    group by that per-item price and choose the most frequent one ("mode", e.g.
    [8, 8, 20, 9] -> 8); a tie between two equally frequent prices -> the cheaper;
    all four different -> the second cheapest (a robust typical value, not the
    outlier minimum); a single order -> itself.  Among ALL orders with the chosen
    per-item price prefer one with ``perTrade == 1`` (the price reads as a plain
    per-item price, no "за N шт."), then the smallest bundle.  Returns the index
    into ``orders`` (0 when nothing can be parsed).
    """
    parsed: list[tuple[int, float, int, int]] = []  # (index, unit, platinum, per_trade)
    for i, o in enumerate(orders or ()):
        if not isinstance(o, Mapping):
            continue
        got = _order_unit(o)
        if got is None:
            continue
        platinum, per_trade = got
        parsed.append((i, round(platinum / per_trade, 2), platinum, per_trade))
    if not parsed:
        return 0
    parsed.sort(key=lambda t: (t[1], t[0]))  # unit price ascending, stable
    window = parsed[:REALISTIC_WINDOW]
    counts = Counter(t[1] for t in window)
    best_count = max(counts.values())
    if best_count >= 2:
        # most frequent unit price; equal frequency -> the cheaper one
        chosen_unit = min(u for u, c in counts.items() if c == best_count)
    elif len(window) >= 2:
        chosen_unit = window[1][1]  # all different: second cheapest
    else:
        chosen_unit = window[0][1]
    # Prefer a plain single-item order with that price, then the smallest bundle.
    same = [t for t in parsed if t[1] == chosen_unit]
    same.sort(key=lambda t: (0 if t[3] == 1 else 1, t[3], t[2], t[0]))
    return same[0][0]


def _as_dict(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return row
    if isinstance(row, Mapping):
        return dict(row)
    try:
        return dict(row)
    except Exception:
        return {}


def _col(row: Any, index: int, name: str) -> Any:
    """Column access that works for both dict rows (dev-core Database) and tuples."""
    if isinstance(row, Mapping):
        return row.get(name)
    return row[index]


def _slim_order(order: Mapping[str, Any]) -> dict[str, Any]:
    """Public, PII-free projection of an order for the raw_json cache snapshot."""
    user = order.get("user") if isinstance(order.get("user"), Mapping) else {}
    return {
        "platinum": order.get("platinum"),
        "perTrade": order.get("perTrade"),
        "quantity": order.get("quantity"),
        "rank": order.get("rank"),  # 0.8.3: needed to replay rank-aware arcane quotes
        "updatedAt": order.get("updatedAt"),
        "status": user.get("status"),
        "platform": user.get("platform"),
        "crossplay": user.get("crossplay"),
    }


def is_arcane_row(row: Mapping[str, Any]) -> bool:
    """0.8.3: an arcane catalog row (same predicate as ui/data.py ``_ARCANES_WHERE``)."""
    return (
        "CosmeticEnhancers" in str(row.get("game_ref") or "")
        and str(row.get("category") or "") != "mod"
    )


def arcane_max_rank(row: Mapping[str, Any]) -> int:
    """0.8.3: arcane max rank from the catalog row; ``None``/bad -> 5 (safe default)."""
    try:
        mr = row.get("max_rank")
        return int(mr) if mr is not None else 5
    except (TypeError, ValueError):
        return 5


def _slice_choice(
    sell: Sequence[Any],
) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    """0.8.3: pick the typical order of one ``?rank=`` sell slice.

    Returns ``(chosen | None, slim_orders)``: ``chosen`` is the base order
    dict (platinum / per_trade / unit / quantity / status), ``None`` when the
    slice is empty or has no parsable order.  ``realistic_order_index`` sees
    only orders of this one rank (the caller fetched ``?rank=N``).
    """
    orders = [o for o in (sell or ()) if isinstance(o, Mapping)]
    slim = [_slim_order(o) for o in orders[:5]]
    if not orders:
        return None, slim
    idx = realistic_order_index(orders)
    order = orders[idx] if 0 <= idx < len(orders) else orders[0]
    got = _order_unit(order)
    if got is None:
        return None, slim
    platinum, per_trade = got
    user = order.get("user") if isinstance(order.get("user"), Mapping) else {}
    try:
        qty: Optional[int] = int(order["quantity"]) if order.get("quantity") is not None else None
    except (TypeError, ValueError):
        qty = None
    status = user.get("status")
    return (
        {
            "platinum": platinum,
            "per_trade": per_trade,
            "unit": platinum / per_trade,
            "quantity": qty,
            "status": str(status) if status is not None else None,
        },
        slim,
    )


def _needed_slices(ranks: Any, max_rank: int) -> tuple[int, ...]:
    """0.8.3: which ``?rank=`` slices are needed for the displayed copy ranks.

    ``None`` -> both (0 and max_rank); ``[0]`` -> (0,); ``[5]`` on a max_rank=5
    item -> (5,); ``[0, 5]`` -> (0, 5); intermediate ranks map to rank 0
    (their price is the owner's formula ``rank0 * need[r]``); empty -> (0,).
    """
    if ranks is None:
        return tuple(sorted({0, max_rank})) if max_rank > 0 else (0,)
    if isinstance(ranks, (str, bytes)) or not isinstance(ranks, Iterable):
        ranks = (ranks,)
    out: set[int] = set()
    for raw in ranks:
        try:
            r = int(raw)
        except (TypeError, ValueError):
            continue
        out.add(max_rank if r >= max_rank else 0)
    return tuple(sorted(out)) or (0,)


def _slices_ok(q: Any, needed: Sequence[int]) -> bool:
    """0.8.3: True when ``q`` is an arcane quote that already has all needed slices."""
    return bool(getattr(q, "arcane", False)) and set(needed) <= set(
        getattr(q, "arcane_slices", ()) or ()
    )


def _supersedes(old: Any, new: Any) -> bool:
    """F3: True when ``old`` is an arcane quote with every slice of ``new`` plus more.

    Both quotes must be arcane with the same ``max_rank``.  Used to keep a fresh
    fuller cached quote from being replaced by a narrower in-flight result
    (e.g. ``(0, 5)`` by ``(0,)``).
    """
    if not (getattr(old, "arcane", False) and getattr(new, "arcane", False)):
        return False
    if getattr(old, "max_rank", None) != getattr(new, "max_rank", None):
        return False
    old_slices = set(getattr(old, "arcane_slices", ()) or ())
    new_slices = set(getattr(new, "arcane_slices", ()) or ())
    return old_slices > new_slices


def _is_full_arcane(q: Any) -> bool:
    """F3: True when an arcane quote already covers both rank-0 and max-rank slices."""
    if not getattr(q, "arcane", False):
        return False
    max_rank = getattr(q, "max_rank", None)
    full = {0, int(max_rank) if max_rank is not None else 5}
    return full <= set(getattr(q, "arcane_slices", ()) or ())


def _parse_retry_after(headers: Any) -> Optional[float]:
    if headers is None:
        return None
    try:
        raw = headers.get("Retry-After")
    except Exception:
        return None
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    return min(value, 10.0)
