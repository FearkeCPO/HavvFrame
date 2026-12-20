"""price_cache persistence, composite-key migration and DB-backed stale fallback."""
from __future__ import annotations

import json
import sqlite3

from conftest import FakeResponse, FakeSession, create_old_db, order, top_payload

from havvframe.market.client import MarketClient

ITEM = {"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"}


def _table_info(db, table="price_cache"):
    rows = db.query(f"PRAGMA table_info({table})")
    return {r["name"]: r for r in rows}


def _pk_names(db, table="price_cache"):
    info = _table_info(db, table)
    return [name for name, _ in sorted(((n, r["pk"]) for n, r in info.items()), key=lambda x: x[1]) if _]


def test_lazy_migration_to_composite_key_preserves_rows(db, catalog, fake_time):
    # Seed a row in the old-style table (PK item_id only).
    db.execute(
        """INSERT INTO price_cache (item_id, platform, crossplay, min_price, per_trade, min_price_unit,
                                    quantity, seller_status, fetched_at, source, stale, error, raw_json)
           VALUES (?, 'pc', 0, 7, 1, 7.0, 3, 'ingame', 1799999000, 'top', 0, NULL, '{}')""",
        ("id-bronco",),
    )
    assert _pk_names(db) == ["item_id"]  # shipped schema before migration

    session = FakeSession([FakeResponse(200, top_payload(sell=[order(2)]))])
    client = MarketClient(
        db, catalog, ttl=45, rate_limit_rps=1000, session=session,
        sleep=fake_time.sleep, clock=fake_time.clock, wall_clock=fake_time.wall_clock,
        backoff_base=0.0,
    )
    q = client.get_quote(ITEM)
    assert q.available and q.platinum == 2

    assert _pk_names(db) == ["item_id", "platform", "crossplay"]
    # The pre-existing row survived the table rebuild.
    rows = db.query("SELECT * FROM price_cache WHERE item_id = 'id-bronco'")
    assert len(rows) == 1
    assert rows[0]["min_price"] == 7
    # The new row was written, and the index exists.
    rows = db.query("SELECT * FROM price_cache WHERE item_id = 'id-gyre'")
    assert len(rows) == 1 and rows[0]["min_price"] == 2 and rows[0]["min_price_unit"] == 2.0
    assert bool(db.query("SELECT name FROM sqlite_master WHERE type='index' AND name='idx_price_cache_fetched'"))


def test_migration_is_idempotent_across_clients(db, catalog, fake_time):
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(2)]))])
    c1 = MarketClient(db, catalog, rate_limit_rps=1000, session=session, clock=fake_time.clock,
                      sleep=fake_time.sleep, wall_clock=fake_time.wall_clock, backoff_base=0.0)
    c1.get_quote(ITEM)
    session2 = FakeSession([FakeResponse(200, top_payload(sell=[order(3)]))])
    c2 = MarketClient(db, catalog, rate_limit_rps=1000, session=session2, clock=fake_time.clock,
                      sleep=fake_time.sleep, wall_clock=fake_time.wall_clock, backoff_base=0.0)
    # Force a fresh fetch so c2 writes and exercises ensure_schema again.
    fake_time.wall += 100
    q = c2.get_quote(ITEM)
    assert q.available and q.platinum == 3
    assert _pk_names(db) == ["item_id", "platform", "crossplay"]
    assert len(db.query("SELECT * FROM price_cache WHERE item_id='id-gyre'")) == 1


def test_composite_key_keeps_crossplay_variants_separate(db, catalog, fake_time):
    session_false = FakeSession([FakeResponse(200, top_payload(sell=[order(15)]))])
    session_true = FakeSession([FakeResponse(200, top_payload(sell=[order(10)]))])
    kw = dict(clock=fake_time.clock, sleep=fake_time.sleep, wall_clock=fake_time.wall_clock,
              backoff_base=0.0, rate_limit_rps=1000)
    c_false = MarketClient(db, catalog, crossplay=False, session=session_false, **kw)
    c_true = MarketClient(db, catalog, crossplay=True, session=session_true, **kw)

    assert c_false.get_quote(ITEM).platinum == 15
    assert c_true.get_quote(ITEM).platinum == 10

    rows = db.query("SELECT * FROM price_cache WHERE item_id='id-gyre' ORDER BY crossplay")
    assert len(rows) == 2
    assert [(r["crossplay"], r["min_price"]) for r in rows] == [(0, 15), (1, 10)]

    # A new client (empty memory) reads the right variant back from the DB.
    c_new = MarketClient(db, catalog, crossplay=True, session=FakeSession([]), **kw)
    cached = c_new.cached_quote("id-gyre")
    assert cached is not None and cached.platinum == 10 and cached.available
    c_new_false = MarketClient(db, catalog, crossplay=False, session=FakeSession([]), **kw)
    assert c_new_false.cached_quote("id-gyre").platinum == 15


def test_negative_cache_row_is_persisted_and_read_back(db, catalog, fake_time):
    session = FakeSession([FakeResponse(200, top_payload(sell=[]))])
    kw = dict(clock=fake_time.clock, sleep=fake_time.sleep, wall_clock=fake_time.wall_clock, rate_limit_rps=1000)
    client = MarketClient(db, catalog, ttl=45, session=session, **kw)
    q = client.get_quote({"id": "id-empty", "slug": "meso_n4_relic"})
    assert q.available is False and q.error is None
    rows = db.query("SELECT * FROM price_cache WHERE item_id='id-empty'")
    assert len(rows) == 1
    assert rows[0]["min_price"] is None and rows[0]["fetched_at"] is not None

    # Fresh client / empty memory: DB row is a valid cache hit (no HTTP, no error).
    fresh = MarketClient(db, catalog, ttl=45, session=FakeSession([]), **kw)
    cached = fresh.cached_quote("id-empty")
    assert cached is not None
    assert cached.available is False and cached.error is None and cached.stale is False


def test_db_stale_fallback_when_memory_is_empty(db, catalog, fake_time):
    kw = dict(clock=fake_time.clock, sleep=fake_time.sleep, wall_clock=fake_time.wall_clock,
              backoff_base=0.0, rate_limit_rps=1000)
    seed = MarketClient(db, catalog, ttl=45, session=FakeSession([FakeResponse(200, top_payload(sell=[order(6, quantity=2)]))]), **kw)
    fresh = seed.get_quote(ITEM)
    assert fresh.platinum == 6

    # Simulate a new app session: empty memory, expired DB row, API down.
    fake_time.wall += 120
    failing = FakeSession([FakeResponse(503)])
    client = MarketClient(db, catalog, ttl=45, max_retries=1, session=failing, **kw)
    stale = client.get_quote(ITEM)
    assert stale.available is True
    assert stale.stale is True
    assert stale.platinum == 6
    assert stale.quantity == 2
    assert stale.error == "HTTP 503"
    assert stale.fetched_at == fresh.fetched_at


def test_price_history_appended_on_success_only(db, catalog, fake_time):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=[order(2)])),
            FakeResponse(200, top_payload(sell=[])),
        ]
    )
    kw = dict(clock=fake_time.clock, sleep=fake_time.sleep, wall_clock=fake_time.wall_clock,
              backoff_base=0.0, rate_limit_rps=1000)
    client = MarketClient(db, catalog, session=session, **kw)
    client.get_quote(ITEM)
    client.get_quote({"id": "id-empty", "slug": "meso_n4_relic"})
    hist = db.query("SELECT * FROM price_history ORDER BY id")
    assert len(hist) == 1
    assert hist[0]["item_id"] == "id-gyre" and hist[0]["min_price"] == 2


def test_raw_sqlite_connection_is_supported(tmp_path, catalog, fake_time):
    path = create_old_db(tmp_path / "raw.sqlite")
    conn = sqlite3.connect(str(path))
    try:
        session = FakeSession([FakeResponse(200, top_payload(sell=[order(4, per_trade=2, quantity=5)]))])
        client = MarketClient(conn, catalog, ttl=45, rate_limit_rps=1000, session=session,
                              sleep=fake_time.sleep, clock=fake_time.clock,
                              wall_clock=fake_time.wall_clock, backoff_base=0.0)
        q = client.get_quote(ITEM)
        assert q.available and q.platinum == 4 and q.per_trade == 2 and q.unit_price == 2.0
        pk = [r[1] for r in sorted(conn.execute("PRAGMA table_info(price_cache)").fetchall(), key=lambda r: r[5]) if r[5]]
        assert pk == ["item_id", "platform", "crossplay"]
        row = conn.execute("SELECT min_price, seller_status, raw_json FROM price_cache WHERE item_id='id-gyre'").fetchone()
        assert row[0] == 4 and row[1] == "ingame"
        # raw_json holds only the public, PII-free order projection (no user id/slug/avatar).
        assert "user-secret-id" not in (row[2] or "")
        assert "sellername" not in (row[2] or "")
        assert "avatar" not in (row[2] or "")
    finally:
        conn.close()


def test_db_without_items_table_migrates_without_foreign_key(tmp_path, catalog, fake_time):
    """Ad-hoc DBs may not have the catalog items table — caching must still work."""
    path = tmp_path / "nofk.sqlite"
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE price_cache (
          item_id TEXT PRIMARY KEY, platform TEXT NOT NULL DEFAULT 'pc',
          crossplay INTEGER NOT NULL DEFAULT 0, min_price INTEGER, per_trade INTEGER,
          min_price_unit REAL, quantity INTEGER, seller TEXT, seller_status TEXT,
          seller_platform TEXT, order_updated_at TEXT, fetched_at INTEGER NOT NULL,
          source TEXT NOT NULL DEFAULT 'top', stale INTEGER NOT NULL DEFAULT 0,
          error TEXT, raw_json TEXT
        );
        """
    )
    conn.commit()
    conn.close()
    db = sqlite3.connect(str(path))
    try:
        client = MarketClient(db, catalog, ttl=45, rate_limit_rps=1000,
                              session=FakeSession([FakeResponse(200, top_payload(sell=[order(2)]))]),
                              sleep=fake_time.sleep, clock=fake_time.clock,
                              wall_clock=fake_time.wall_clock, backoff_base=0.0)
        q = client.get_quote(ITEM)
        assert q.available
        assert db.execute("SELECT min_price FROM price_cache WHERE item_id='id-gyre'").fetchone()[0] == 2
    finally:
        db.close()


def test_persistence_failure_never_breaks_quotes(catalog, fake_time):
    class BrokenDB:
        def query(self, sql, params=()):
            raise sqlite3.OperationalError("database is locked")

        def execute(self, sql, params=()):
            raise sqlite3.OperationalError("database is locked")

    client = MarketClient(
        BrokenDB(), catalog, ttl=45, rate_limit_rps=1000,
        session=FakeSession([FakeResponse(200, top_payload(sell=[order(2)]))]),
        sleep=fake_time.sleep, clock=fake_time.clock, wall_clock=fake_time.wall_clock, backoff_base=0.0,
    )
    q = client.get_quote(ITEM)
    assert q.available is True and q.platinum == 2
    # Memory cache still works.
    assert client.get_quote(ITEM).platinum == 2


def test_cached_row_replays_realistic_price_from_raw_sell(db, catalog, fake_time):
    """0.3.15: rows cached by an older version show the realistic price immediately.

    The stored raw_json (top sell orders) is replayed with the same mode-of-4 rule,
    so no refetch is needed: old min_price=20 (20 за 3 шт) -> 8 (single-item price).
    """
    raw = {
        "platform": "pc",
        "crossplay": 0,
        "fetched_at": 1799999000,
        "sell": [
            {"platinum": 20, "perTrade": 3, "quantity": 3, "status": "ingame"},
            {"platinum": 7, "perTrade": 1, "quantity": 19, "status": "online"},
            {"platinum": 8, "perTrade": 1, "quantity": 7, "status": "ingame"},
            {"platinum": 8, "perTrade": 1, "quantity": 2, "status": "ingame"},
            {"platinum": 8, "perTrade": 1, "quantity": 1, "status": "ingame"},
        ],
        "order": {},
    }
    db.execute(
        """INSERT INTO price_cache (item_id, platform, crossplay, min_price, per_trade, min_price_unit,
                                    quantity, seller_status, fetched_at, source, stale, error, raw_json)
           VALUES ('id-fury', 'pc', 0, 20, 3, 6.666666666666667, 3, 'ingame', 1799999000, 'top', 0, NULL, ?)""",
        (json.dumps(raw),),
    )
    client = MarketClient(
        db, catalog, ttl=45, rate_limit_rps=1000, session=FakeSession([]),
        sleep=fake_time.sleep, clock=fake_time.clock, wall_clock=fake_time.wall_clock,
        backoff_base=0.0,
    )
    q = client.cached_quote("id-fury")
    assert q is not None and q.available
    assert q.platinum == 8 and q.per_trade == 1 and q.unit_price == 8.0
    assert q.quantity == 7 and q.seller_status == "ingame"
    assert q.stale is True  # the row is old -> shown as a cached price

    # warm path (warm_cache_from_store) must agree
    client2 = MarketClient(
        db, catalog, ttl=45, rate_limit_rps=1000, session=FakeSession([]),
        sleep=fake_time.sleep, clock=fake_time.clock, wall_clock=fake_time.wall_clock,
        backoff_base=0.0,
    )
    assert client2.warm_cache_from_store() >= 1
    peek = client2.peek_quote("id-fury")
    assert peek is not None and peek.platinum == 8 and peek.per_trade == 1


def test_cached_row_without_raw_sell_keeps_stored_values(db, catalog, fake_time):
    """A row without a usable raw sell list falls back to the stored columns."""
    db.execute(
        """INSERT INTO price_cache (item_id, platform, crossplay, min_price, per_trade, min_price_unit,
                                    quantity, seller_status, fetched_at, source, stale, error, raw_json)
           VALUES ('id-plain', 'pc', 0, 7, 1, 7.0, 3, 'ingame', 1799999000, 'top', 0, NULL, '{}')""",
    )
    client = MarketClient(
        db, catalog, ttl=45, rate_limit_rps=1000, session=FakeSession([]),
        sleep=fake_time.sleep, clock=fake_time.clock, wall_clock=fake_time.wall_clock,
        backoff_base=0.0,
    )
    q = client.cached_quote("id-plain")
    assert q is not None and q.platinum == 7 and q.per_trade == 1 and q.unit_price == 7.0
