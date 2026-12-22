"""Shared fixtures for market tests: fake HTTP, fake clock, catalog and DB."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import pytest


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------
class FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        payload: Any = None,
        *,
        headers: Optional[dict[str, str]] = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        if self._payload is None:
            raise ValueError("no JSON payload")
        return self._payload


class FakeSession:
    """Requests-like session returning scripted responses; records every call."""

    def __init__(self, responses: Iterable[Any] | None = None) -> None:
        self.responses: list[Any] = list(responses or [])
        self._last: Any = None
        self.calls: list[dict[str, Any]] = []
        self.closed = False
        self._lock = threading.Lock()

    def queue(self, *responses: Any) -> None:
        self.responses.extend(responses)

    def get(self, url: str, headers: Optional[dict] = None, timeout: Any = None) -> Any:
        with self._lock:
            self.calls.append({"url": url, "headers": dict(headers or {}), "timeout": timeout})
            if self.responses:
                nxt = self.responses.pop(0)
                self._last = nxt
            elif self._last is not None:
                nxt = self._last  # repeat the last scripted response
            else:
                raise AssertionError(f"unexpected HTTP call: {url}")
        if isinstance(nxt, BaseException):
            raise nxt
        if callable(nxt) and not isinstance(nxt, FakeResponse):
            return nxt(url, headers, timeout)
        return nxt

    def post(self, url: str, json: Any = None, headers: Optional[dict] = None, timeout: Any = None) -> Any:
        with self._lock:
            self.calls.append(
                {"method": "POST", "url": url, "json": json, "headers": dict(headers or {}), "timeout": timeout}
            )
            if self.responses:
                nxt = self.responses.pop(0)
                self._last = nxt
            elif self._last is not None:
                nxt = self._last
            else:
                raise AssertionError(f"unexpected HTTP call: {url}")
        if isinstance(nxt, BaseException):
            raise nxt
        if callable(nxt) and not isinstance(nxt, FakeResponse):
            return nxt(url, headers, timeout)
        return nxt

    def patch(self, url: str, json: Any = None, headers: Optional[dict] = None, timeout: Any = None) -> Any:
        return self._record("PATCH", url, json, headers, timeout)

    def delete(self, url: str, headers: Optional[dict] = None, timeout: Any = None) -> Any:
        return self._record("DELETE", url, None, headers, timeout)

    def _record(self, method: str, url: str, json: Any, headers: Optional[dict], timeout: Any) -> Any:
        with self._lock:
            self.calls.append(
                {"method": method, "url": url, "json": json, "headers": dict(headers or {}), "timeout": timeout}
            )
            if self.responses:
                nxt = self.responses.pop(0)
                self._last = nxt
            elif self._last is not None:
                nxt = self._last
            else:
                raise AssertionError(f"unexpected HTTP call: {url}")
        if isinstance(nxt, BaseException):
            raise nxt
        if callable(nxt) and not isinstance(nxt, FakeResponse):
            return nxt(url, headers, timeout)
        return nxt

    def close(self) -> None:
        self.closed = True


class FakeTime:
    """Controllable monotonic clock + wall clock; sleep advances both."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.mono = start
        self.wall = 1_800_000_000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.mono

    def wall_clock(self) -> float:
        return self.wall

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(float(seconds))
        self.mono += float(seconds)
        self.wall += float(seconds)


class FakeCatalog:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {
            "id-gyre": {"id": "id-gyre", "slug": "gyre_prime_systems_blueprint", "ru_name": "Джайра Прайм: Система (Чертеж)"},
            "id-bronco": {"id": "id-bronco", "slug": "bronco_prime_receiver", "ru_name": "Бронко Прайм: Приёмник"},
            "id-lex": {"id": "id-lex", "slug": "lex_prime_blueprint", "ru_name": "Лекс Прайм (Чертеж)"},
            "id-star": {"id": "id-star", "slug": "ayatan_amber_star", "ru_name": "Аятан: Янтарная звезда"},
            "id-empty": {"id": "id-empty", "slug": "meso_n4_relic", "ru_name": "Мезо N4 Реликвия"},
            "id-noslug": {"id": "id-noslug", "slug": None, "ru_name": "Нечто"},
            # 0.8.3: arcane fixtures (game_ref with CosmeticEnhancers, not a mod)
            "id-strike": {
                "id": "id-strike",
                "slug": "arcane_strike",
                "ru_name": "Мистический Удар",
                "game_ref": "/Lotus/Upgrades/CosmeticEnhancers/Offensive/MeleeSpeedOnHit",
                "category": "other",
                "max_rank": 5,
            },
            "id-precision": {
                "id": "id-precision",
                "slug": "arcane_precision",
                "ru_name": "Мистическая Точность",
                "game_ref": "/Lotus/Upgrades/CosmeticEnhancers/Offensive/GolemArcanePistolDamageOnHeadshot",
                "category": "other",
                "max_rank": 5,
            },
            "id-hunt": {
                "id": "id-hunt",
                "slug": "exodia_hunt",
                "ru_name": "Охота Эксодии",
                "game_ref": "/Lotus/Upgrades/CosmeticEnhancers/Offensive/GroundSlamPull",
                "category": "other",
                "max_rank": 3,
            },
            "id-broken-rank": {
                "id": "id-broken-rank",
                "slug": "arcane_broken_rank",
                "ru_name": "Мистик без max_rank",
                "game_ref": "/Lotus/Upgrades/CosmeticEnhancers/Test/NoMaxRank",
                "category": "other",
                "max_rank": None,
            },
        }
        self.by_slug = {v["slug"]: v for v in self.items.values() if v.get("slug")}

    def get_item(self, item_id: str) -> Optional[dict]:
        return self.items.get(item_id)

    def get_item_by_slug(self, slug: str) -> Optional[dict]:
        return self.by_slug.get(slug)


MISSING = object()


class DictDatabase:
    """Mimics dev-core ``Database``: dict rows, query/execute(sql, params), transaction()."""

    def __init__(self, path: Path) -> None:
        self.connection = sqlite3.connect(str(path), check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._tx_depth = 0

    def query(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        with self._lock:
            cur = self.connection.execute(sql, tuple(params) if not isinstance(params, dict) else params)
            return [dict(r) for r in cur.fetchall()]

    def query_one(self, sql: str, params: Any = ()) -> Optional[dict[str, Any]]:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: Any = ()) -> int:
        with self._lock:
            cur = self.connection.execute(sql, tuple(params) if not isinstance(params, dict) else params)
            if self._tx_depth == 0:
                self.connection.commit()
            return cur.rowcount

    @contextmanager
    def transaction(self):
        with self._lock:
            if self._tx_depth == 0:
                self.connection.execute("BEGIN IMMEDIATE")
            self._tx_depth += 1
            try:
                yield self
            except BaseException:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    self.connection.rollback()
                raise
            else:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    self.connection.commit()

    def close(self) -> None:
        self.connection.close()


# ---------------------------------------------------------------------------
# Schema helpers
# ---------------------------------------------------------------------------
OLD_PRICE_CACHE_DDL = """
CREATE TABLE IF NOT EXISTS price_cache (
  item_id          TEXT PRIMARY KEY,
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
);
CREATE INDEX IF NOT EXISTS idx_price_cache_fetched ON price_cache(fetched_at);
CREATE TABLE IF NOT EXISTS price_history (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id      TEXT NOT NULL,
  fetched_at   INTEGER NOT NULL,
  min_price    INTEGER,
  per_trade    INTEGER,
  min_price_unit REAL,
  seller_status TEXT,
  source       TEXT
);
"""


def create_old_db(path: Path, *, row: Optional[dict[str, Any]] = None) -> Path:
    """Create a temp DB with the *shipped* price_cache schema (PK item_id only)."""
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(
            """
            CREATE TABLE items (
              id TEXT PRIMARY KEY,
              slug TEXT UNIQUE,
              ru_name TEXT NOT NULL DEFAULT ''
            );
            """
            + OLD_PRICE_CACHE_DDL
        )
        for item in (
            ("id-gyre", "gyre_prime_systems_blueprint"),
            ("id-bronco", "bronco_prime_receiver"),
            ("id-lex", "lex_prime_blueprint"),
            ("id-star", "ayatan_amber_star"),
            ("id-empty", "meso_n4_relic"),
        ):
            conn.execute("INSERT INTO items (id, slug, ru_name) VALUES (?, ?, '')", item)
        if row:
            cols = list(row)
            conn.execute(
                f"INSERT INTO price_cache ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                tuple(row[c] for c in cols),
            )
        conn.commit()
    finally:
        conn.close()
    return path


def top_payload(
    *,
    sell: Optional[list[dict[str, Any]]] = None,
    buy: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    return {"apiVersion": "0.25.0", "data": {"sell": sell or [], "buy": buy or []}, "error": None}


def order(
    platinum: int,
    per_trade: int = 1,
    quantity: int = 1,
    *,
    status: str = "ingame",
    platform: str = "pc",
    ingame_name: str = "SellerOne",
    updated_at: str = "2026-12-19T23:00:00Z",
    rank: Optional[int] = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": "order-" + str(platinum) + "-" + str(per_trade),
        "type": "sell",
        "platinum": platinum,
        "quantity": quantity,
        "perTrade": per_trade,
        "visible": True,
        "createdAt": "2026-12-01T00:00:00Z",
        "updatedAt": updated_at,
        "itemId": "id-gyre",
        "user": {
            "id": "user-secret-id",
            "ingameName": ingame_name,
            "slug": "sellername",
            "reputation": 10,
            "platform": platform,
            "crossplay": True,
            "locale": "ru",
            "status": status,
            "activity": {"type": "UNKNOWN", "details": "unknown"},
            "lastSeen": "2026-12-19T23:00:00Z",
        },
    }
    # 0.8.3: arcane orders carry their rank; non-arcane orders have no rank field.
    if rank is not None:
        out["rank"] = rank
    return out


# ---------------------------------------------------------------------------
# Pytest fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
def catalog() -> FakeCatalog:
    return FakeCatalog()


@pytest.fixture
def fake_time() -> FakeTime:
    return FakeTime()


@pytest.fixture
def old_db_path(tmp_path: Path) -> Path:
    return create_old_db(tmp_path / "market.sqlite")


@pytest.fixture
def db(old_db_path: Path):
    """An isolated temp SQLite DB (dev-core Database-like wrapper)."""
    database = DictDatabase(old_db_path)
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def raw_db(old_db_path: Path):
    """The same DB exposed as a raw sqlite3.Connection."""
    conn = sqlite3.connect(str(old_db_path))
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture
def make_client(catalog: FakeCatalog, db, fake_time: FakeTime):
    from havvframe.market.client import MarketClient

    def _make(session: FakeSession, *, db_obj: Any = MISSING, **kwargs: Any) -> MarketClient:
        params: dict[str, Any] = dict(
            crossplay=False,
            ttl=45,
            rate_limit_rps=1_000.0,  # no artificial delay unless a test overrides it
            session=session,
            sleep=fake_time.sleep,
            clock=fake_time.clock,
            wall_clock=fake_time.wall_clock,
            backoff_base=0.0,
        )
        params.update(kwargs)
        return MarketClient(db if db_obj is MISSING else db_obj, catalog, **params)

    return _make
