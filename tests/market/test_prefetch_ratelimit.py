"""Rate limiting, single-flight coalescing and background prefetch."""
from __future__ import annotations

import threading
import time

from conftest import FakeResponse, FakeSession, FakeTime, order, top_payload

from havvframe.market.client import MarketClient, RateLimiter

ITEM = {"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"}


def test_rate_limiter_spaces_acquisitions():
    clock = FakeTime()
    limiter = RateLimiter(2.0, clock=clock.clock, sleep=clock.sleep)
    waits = [limiter.acquire() for _ in range(3)]
    assert waits == [0.0, 0.5, 0.5]
    assert clock.sleeps == [0.5, 0.5]
    assert limiter.acquire() == 0.5


def test_rate_limiter_rejects_nonpositive_rate():
    for bad in (0, -1):
        try:
            RateLimiter(bad)
        except ValueError:
            pass
        else:  # pragma: no cover
            raise AssertionError("expected ValueError")


def test_client_requests_respect_rate_limit(make_client, fake_time):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=[order(2)])),
            FakeResponse(200, top_payload(sell=[order(1)])),
            FakeResponse(200, top_payload(sell=[order(2)])),
        ]
    )
    client = make_client(session, rate_limit_rps=2.0, crossplay=False)
    client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    client.get_quote({"id": "id-bronco", "slug": "bronco_prime_receiver"})
    client.get_quote({"id": "id-lex", "slug": "lex_prime_blueprint"})
    assert len(session.calls) == 3
    # 2 rps -> after the first immediate request every further request waits 0.5 s.
    assert fake_time.sleeps.count(0.5) == 2


def test_rate_limit_bound_is_respected_with_real_clock(catalog, tmp_path):
    """Integration-style check with the real clock: 3 requests never exceed 2 rps."""
    import sqlite3

    from conftest import create_old_db

    db = sqlite3.connect(str(create_old_db(tmp_path / "real.sqlite")), check_same_thread=False)
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(2)]))])
    client = MarketClient(db, catalog, rate_limit_rps=3.0, session=session, max_retries=0)
    try:
        items = [
            {"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"},
            {"id": "id-bronco", "slug": "bronco_prime_receiver"},
            {"id": "id-lex", "slug": "lex_prime_blueprint"},
        ]
        started = time.monotonic()
        for item in items:
            assert client.get_quote(item).available
        elapsed = time.monotonic() - started
        # 3 requests at 3 rps need at least 2 intervals (~0.667 s).
        assert elapsed >= 0.6, elapsed
        assert elapsed < 5.0, elapsed
    finally:
        client.close()
        db.close()


def test_single_flight_coalesces_concurrent_requests(make_client):
    started = threading.Event()
    release = threading.Event()

    def slow_response(url, headers, timeout):
        started.set()
        assert release.wait(5.0)
        return FakeResponse(200, top_payload(sell=[order(2)]))

    session = FakeSession([slow_response])
    client = make_client(session)

    results: list = []
    errors: list = []

    def worker():
        try:
            results.append(client.get_quote(ITEM))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=worker)
    t1.start()
    assert started.wait(2.0)
    others = [threading.Thread(target=worker) for _ in range(4)]
    for t in others:
        t.start()
    time.sleep(0.15)  # let waiters pile up on the in-flight key
    assert len(session.calls) == 1
    release.set()
    t1.join(5.0)
    for t in others:
        t.join(5.0)

    assert not errors
    assert len(results) == 5
    assert all(r.available and r.platinum == 2 for r in results)
    assert len(session.calls) == 1  # single-flight: one HTTP request for 5 callers


def test_single_flight_force_joins_inflight_request(make_client):
    started = threading.Event()
    release = threading.Event()

    def slow_response(url, headers, timeout):
        started.set()
        assert release.wait(5.0)
        return FakeResponse(200, top_payload(sell=[order(2)]))

    session = FakeSession([slow_response])
    client = make_client(session)
    out: list = []
    t = threading.Thread(target=lambda: out.append(client.get_quote(ITEM)))
    t.start()
    assert started.wait(2.0)
    # A forced call while the first fetch is in flight coalesces instead of firing twice.
    forced: list = []
    t2 = threading.Thread(target=lambda: forced.append(client.get_quote(ITEM, force=True)))
    t2.start()
    time.sleep(0.1)
    release.set()
    t.join(5.0)
    t2.join(5.0)
    assert len(session.calls) == 1
    assert out[0].platinum == 2 and forced[0].platinum == 2


def test_prefetch_fills_cache_in_background(catalog, tmp_path, fake_time):
    import sqlite3

    from conftest import create_old_db

    db = sqlite3.connect(str(create_old_db(tmp_path / "pf.sqlite")), check_same_thread=False)
    items = [
        {"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"},
        {"id": "id-bronco", "slug": "bronco_prime_receiver"},
        {"id": "id-lex", "slug": "lex_prime_blueprint"},
    ]
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=[order(2)])),
            FakeResponse(200, top_payload(sell=[order(1)])),
            FakeResponse(200, top_payload(sell=[order(2)])),
        ]
    )
    client = MarketClient(
        db, catalog, ttl=45, rate_limit_rps=1000, session=session,
        sleep=fake_time.sleep, clock=fake_time.clock, wall_clock=fake_time.wall_clock,
        backoff_base=0.0, failure_ttl=0.0,
    )
    try:
        assert client.cached_quote("id-gyre") is None
        assert client.prefetch(items) == 3
        assert client.wait_prefetch(timeout=5.0) is True
        assert len(session.calls) == 3
        assert client.cached_quote("id-gyre").platinum == 2
        assert client.cached_quote("id-bronco").platinum == 1
        assert client.cached_quote("id-lex").platinum == 2
        # Fresh items are skipped; force re-queues them.
        assert client.prefetch(items) == 0
        assert client.prefetch(items, force=True) == 3
        assert client.wait_prefetch(timeout=5.0) is True
        assert len(session.calls) == 6
    finally:
        client.close()


def test_prefetch_skips_unknown_items_and_handles_errors(catalog, tmp_path, fake_time):
    import sqlite3

    from conftest import create_old_db

    db = sqlite3.connect(str(create_old_db(tmp_path / "pf2.sqlite")), check_same_thread=False)
    session = FakeSession([FakeResponse(404), FakeResponse(200, top_payload(sell=[order(5)]))])
    client = MarketClient(
        db, catalog, ttl=45, rate_limit_rps=1000, session=session,
        sleep=fake_time.sleep, clock=fake_time.clock, wall_clock=fake_time.wall_clock,
        backoff_base=0.0, failure_ttl=0.0,
    )
    try:
        # Unknown / slug-less items are ignored; a failing item does not kill the worker.
        queued = client.prefetch(
            [{"id": "id-noslug"}, {"id": "missing"}, {"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"}]
        )
        assert queued == 1
        assert client.wait_prefetch(timeout=5.0) is True
        assert client.cached_quote("id-gyre") is None  # 404 -> error, nothing cached

        session.queue(FakeResponse(200, top_payload(sell=[order(5)])))
        assert client.prefetch([ITEM]) == 1
        assert client.wait_prefetch(timeout=5.0) is True
        assert client.cached_quote("id-gyre").platinum == 5
    finally:
        client.close()


def test_close_is_idempotent_and_stops_worker(make_client):
    client = make_client(FakeSession([]))
    client.close()
    client.close()
    assert client.prefetch([ITEM]) == 0
