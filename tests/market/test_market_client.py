"""Unit tests for MarketClient: parsing, headers, retries, stale fallback, errors."""
from __future__ import annotations

import requests

from conftest import FakeResponse, FakeSession, order, top_payload

from havvframe.market.client import MarketClient


def test_sell_first_order_per_trade_one(make_client):
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(2, 1, 1, status="ingame"), order(2, 1, 2)]))])
    client = make_client(session)

    q = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})

    assert q.item_id == "id-gyre"
    assert q.available is True
    assert q.platinum == 2
    assert q.per_trade == 1
    assert q.unit_price == 2.0
    assert q.seller_status == "ingame"
    assert q.quantity == 1
    assert q.stale is False
    assert q.error is None
    assert q.fetched_at == int(client._wall())


def test_bulk_per_trade_divides_unit_price(make_client):
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(10, per_trade=5, quantity=25, status="online")]))])
    client = make_client(session)

    q = client.get_quote({"id": "id-star", "slug": "ayatan_amber_star"})

    assert q.available is True
    assert q.platinum == 10  # price of one trade bundle
    assert q.per_trade == 5
    assert q.unit_price == 2.0  # platinum per item
    assert q.seller_status == "online"
    assert q.quantity == 25


def test_missing_per_trade_defaults_to_one(make_client):
    payload = top_payload()
    payload["data"]["sell"] = [{"platinum": 7, "quantity": 3, "user": {"status": "ingame"}}]
    client = make_client(FakeSession([FakeResponse(200, payload)]))
    q = client.get_quote({"id": "id-lex", "slug": "lex_prime_blueprint"})
    assert q.available is True
    assert q.platinum == 7
    assert q.per_trade == 1
    assert q.unit_price == 7.0
    assert q.quantity == 3


def test_empty_sell_is_available_false_and_negative_cached(make_client):
    session = FakeSession([FakeResponse(200, top_payload(sell=[]))])
    client = make_client(session)

    q1 = client.get_quote({"id": "id-empty", "slug": "meso_n4_relic"})
    q2 = client.get_quote({"id": "id-empty", "slug": "meso_n4_relic"})

    assert q1.available is False
    assert q1.platinum is None
    assert q1.unit_price is None
    assert q1.error is None
    assert q1.fetched_at is not None
    assert q2.available is False
    assert len(session.calls) == 1  # negative cache: no second request within TTL
    assert session.calls[0]["url"].endswith("/v2/orders/item/meso_n4_relic/top")


def test_request_url_and_headers(make_client):
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(2)]))])
    client = make_client(session)

    client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})

    call = session.calls[0]
    assert call["url"] == "https://api.warframe.market/v2/orders/item/gyre_prime_systems_blueprint/top"
    headers = {k.lower(): v for k, v in call["headers"].items()}
    assert headers["language"] == "ru"
    assert headers["platform"] == "pc"
    assert headers["crossplay"] == "false"
    assert headers["accept-encoding"] == "gzip"
    assert "HavvFrame" in headers["user-agent"] and len(headers["user-agent"]) > 15
    assert not any(k in headers for k in ("authorization", "cookie"))
    assert call["timeout"] == 15.0


def test_crossplay_header_and_key(make_client):
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(10, status="ingame")]))])
    client = make_client(session, crossplay=True)
    q = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    assert session.calls[0]["headers"]["Crossplay"] == "true"
    assert q.platinum == 10


def test_resolves_slug_from_catalog(make_client, catalog):
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(2)]))])
    client = make_client(session)
    q = client.get_quote({"id": "id-lex"})  # no slug in the item dict
    assert q.available is True
    assert session.calls[0]["url"].endswith("/lex_prime_blueprint/top")


def test_accepts_item_id_and_slug_strings(make_client):
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(2)]))])
    client = make_client(session)
    assert client.get_quote("id-lex").available is True
    assert session.calls[0]["url"].endswith("/lex_prime_blueprint/top")


def test_missing_slug_returns_error_without_http(make_client):
    session = FakeSession([])
    client = make_client(session)
    q = client.get_quote({"id": "id-noslug"})
    assert q.available is False
    assert "slug" in (q.error or "")
    assert session.calls == []


def test_invalid_item_returns_error_without_raise(make_client):
    client = make_client(FakeSession([]))
    q = client.get_quote({})
    assert q.available is False
    assert q.error
    assert q.item_id == ""


def test_429_then_success_retries_with_backoff(make_client, fake_time):
    session = FakeSession(
        [
            FakeResponse(429, text="slow down"),
            FakeResponse(429, text="slow down"),
            FakeResponse(200, top_payload(sell=[order(2)])),
        ]
    )
    client = make_client(session, max_retries=2, backoff_base=0.5)

    q = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})

    assert q.available is True and q.platinum == 2
    assert len(session.calls) == 3
    assert 0.5 in fake_time.sleeps
    assert 1.0 in fake_time.sleeps


def test_retry_after_header_is_respected(make_client, fake_time):
    session = FakeSession(
        [
            FakeResponse(429, headers={"Retry-After": "3"}),
            FakeResponse(200, top_payload(sell=[order(2)])),
        ]
    )
    client = make_client(session, max_retries=1, backoff_base=0.1)
    assert client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"}).available
    assert 3.0 in fake_time.sleeps


def test_429_exhausted_returns_error_and_backs_off(make_client, fake_time):
    session = FakeSession([FakeResponse(429)])
    client = make_client(session, max_retries=2, backoff_base=0.5, failure_ttl=30.0)

    q1 = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    assert q1.available is False
    assert q1.stale is False
    assert q1.error == "HTTP 429"
    assert len(session.calls) == 3

    # Within failure_ttl a non-forced call must not hammer the API again.
    q2 = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    assert q2.error == "HTTP 429"
    assert len(session.calls) == 3

    fake_time.wall += 31.0
    session.queue(FakeResponse(200, top_payload(sell=[order(4)])))
    q3 = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    assert q3.available is True and q3.platinum == 4
    assert len(session.calls) == 4


def test_500_retries_and_404_does_not(make_client, fake_time):
    session = FakeSession([FakeResponse(503), FakeResponse(200, top_payload(sell=[order(3)]))])
    client = make_client(session, max_retries=2)
    assert client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"}).platinum == 3
    assert len(session.calls) == 2

    session2 = FakeSession([FakeResponse(404)])
    client2 = make_client(session2, max_retries=2, db_obj=None)
    q = client2.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    assert q.available is False
    assert q.error == "HTTP 404"
    assert len(session2.calls) == 1  # non-retryable


def test_network_error_retries_then_error(make_client):
    session = FakeSession(
        [
            requests.ConnectionError("boom"),
            requests.Timeout("slow"),
            requests.ConnectionError("boom"),
        ]
    )
    client = make_client(session, max_retries=2)
    q = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    assert q.available is False
    assert q.error.startswith("network error")
    assert len(session.calls) == 3


def test_invalid_json_and_api_error(make_client):
    session = FakeSession([FakeResponse(200, ValueError("not json")), FakeResponse(200, ValueError("not json")), FakeResponse(200, ValueError("not json"))])
    client = make_client(session, max_retries=2)
    q = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    assert q.available is False
    assert q.error == "bad response: invalid JSON"
    assert len(session.calls) == 3

    err_session = FakeSession([FakeResponse(200, {"apiVersion": "0.25.0", "data": None, "error": "boom"})])
    client2 = make_client(err_session, max_retries=0, db_obj=None)
    q2 = client2.get_quote({"id": "id-lex", "slug": "lex_prime_blueprint"})
    assert q2.available is False
    assert q2.error and "bad response" in q2.error


def test_malformed_payload_is_retried_then_succeeds(make_client):
    session = FakeSession(
        [
            FakeResponse(200, {"apiVersion": "0.25.0", "data": {"sell": [{"platinum": "x"}]}, "error": None}),
            FakeResponse(200, top_payload(sell=[order(3)])),
        ]
    )
    client = make_client(session, max_retries=1, backoff_base=0.25)
    q = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    assert q.available is True and q.platinum == 3
    assert len(session.calls) == 2


def test_missing_data_or_malformed_order_is_error(make_client):
    bad_payloads = [
        {"apiVersion": "0.25.0", "data": {}, "error": None},
        {"apiVersion": "0.25.0", "data": {"sell": [{"platinum": "x"}]}, "error": None},
        {"apiVersion": "0.25.0", "data": {"sell": "nope"}, "error": None},
    ]
    for payload in bad_payloads:
        session = FakeSession([FakeResponse(200, payload)])
        client = make_client(session, max_retries=0, db_obj=None)
        q = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
        assert q.available is False, payload
        assert q.error and q.error.startswith("bad response"), payload


def test_stale_from_memory_after_ttl_on_error(make_client, fake_time):
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(2, quantity=4)]))])
    client = make_client(session, ttl=45, max_retries=1, failure_ttl=30.0, backoff_base=0.0)

    fresh = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    assert fresh.stale is False

    fake_time.wall += 46.0  # TTL elapsed
    session.queue(FakeResponse(429))
    stale = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    assert stale.available is True
    assert stale.stale is True
    assert stale.platinum == 2
    assert stale.quantity == 4
    assert stale.error == "HTTP 429"
    assert stale.fetched_at == fresh.fetched_at
    calls_after_failure = len(session.calls)
    assert calls_after_failure == 3  # initial success + 2 attempts for the failed refresh

    # Failure backoff: another call within failure_ttl is served stale, no HTTP.
    again = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
    assert again.stale is True and again.platinum == 2 and again.error == "HTTP 429"
    assert len(session.calls) == calls_after_failure


def test_force_bypasses_fresh_cache(make_client, fake_time):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=[order(2)])),
            FakeResponse(200, top_payload(sell=[order(5)])),
        ]
    )
    client = make_client(session)
    item = {"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"}
    assert client.get_quote(item).platinum == 2
    assert client.get_quote(item).platinum == 2  # cache hit
    assert len(session.calls) == 1
    forced = client.get_quote(item, force=True)
    assert forced.platinum == 5
    assert len(session.calls) == 2


def test_force_failure_returns_stale(make_client, fake_time):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=[order(9)])),
            FakeResponse(500),
            FakeResponse(500),
        ]
    )
    client = make_client(session, max_retries=1)
    item = {"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"}
    assert client.get_quote(item).platinum == 9
    forced = client.get_quote(item, force=True)
    assert forced.stale is True
    assert forced.platinum == 9
    assert forced.error == "HTTP 500"


def test_cached_quote_never_does_http_and_marks_stale(make_client, fake_time):
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(2)]))])
    client = make_client(session, ttl=45)
    item = {"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"}
    assert client.cached_quote("id-gyre") is None

    client.get_quote(item)
    cached = client.cached_quote("id-gyre")
    assert cached is not None and cached.platinum == 2 and cached.stale is False

    fake_time.wall += 100
    stale = client.cached_quote("id-gyre")
    assert stale is not None and stale.stale is True and stale.platinum == 2
    assert client.cached_quote("id-gyre", include_stale=False) is None
    assert len(session.calls) == 1


def test_unknown_item_cached_quote_is_none(make_client):
    assert make_client(FakeSession([])).cached_quote("nope") is None


def test_crossplay_switch_uses_separate_cache(make_client, fake_time):
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(15)]))])
    client = make_client(session, crossplay=False)
    item = {"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"}
    assert client.get_quote(item).platinum == 15
    client.set_crossplay(True)
    session.queue(FakeResponse(200, top_payload(sell=[order(10)])))
    assert client.get_quote(item).platinum == 10
    assert len(session.calls) == 2
    assert client.get_quote(item).platinum == 10
    client.set_crossplay(False)
    assert client.get_quote(item).platinum == 15  # old cache entry still valid
    assert len(session.calls) == 2


# --------------------------------------------------------------------------- 0.3.15: realistic price
def test_realistic_order_index_user_example():
    """[8, 8, 20, 9] -> 8: the most frequent value among the 4 cheapest wins."""
    from havvframe.market.client import realistic_order_index

    orders = [{"platinum": 8}, {"platinum": 8}, {"platinum": 20}, {"platinum": 9}]
    assert realistic_order_index(orders) == 0  # one of the 8-orders


def test_realistic_price_is_the_mode_of_the_four_cheapest(make_client, db):
    """Live «Мистическая Ярость»: 20/3 (6.67/шт), 7, 8, 8, 8 -> 8, not 20 and not 6.67."""
    sell = [
        order(20, per_trade=3, quantity=3),  # bulk deal "3 за 20"
        order(7, quantity=19, status="online"),
        order(8, quantity=7),
        order(8, quantity=2),
        order(8, quantity=1),
    ]
    client = make_client(FakeSession([FakeResponse(200, top_payload(sell=sell))]))

    q = client.get_quote({"id": "id-fury", "slug": "arcane_fury"})

    assert q.available is True
    assert q.platinum == 8, "30% bulk deal and a lone 7 must not set the price"
    assert q.per_trade == 1
    assert q.unit_price == 8.0
    assert q.quantity == 7
    assert q.seller_status == "ingame"
    row = db.query("SELECT min_price, per_trade, min_price_unit FROM price_cache WHERE item_id = 'id-fury'")[0]
    assert (row["min_price"], row["per_trade"], row["min_price_unit"]) == (8, 1, 8.0)


def test_realistic_price_tie_between_frequencies_takes_cheaper(make_client):
    sell = [order(5), order(5), order(7), order(7)]
    client = make_client(FakeSession([FakeResponse(200, top_payload(sell=sell))]))
    q = client.get_quote({"id": "id-tie", "slug": "id_tie"})
    assert q.platinum == 5 and q.per_trade == 1


def test_realistic_price_all_distinct_takes_second_cheapest(make_client):
    sell = [order(10), order(12), order(15), order(18)]
    client = make_client(FakeSession([FakeResponse(200, top_payload(sell=sell))]))
    q = client.get_quote({"id": "id-distinct", "slug": "id_distinct"})
    assert q.platinum == 12 and q.per_trade == 1


def test_realistic_price_fewer_orders_and_malformed(make_client):
    # 3 orders: 5, 6, 6 -> mode 6
    client = make_client(FakeSession([FakeResponse(200, top_payload(sell=[order(5), order(6), order(6)]))]))
    assert client.get_quote({"id": "id-a", "slug": "id_a"}).platinum == 6
    # 2 different orders -> the second cheapest (robust typical, not the minimum)
    client = make_client(FakeSession([FakeResponse(200, top_payload(sell=[order(5), order(9)]))]))
    assert client.get_quote({"id": "id-b", "slug": "id_b"}).platinum == 9
    # malformed orders are skipped
    sell = [{"platinum": "x"}, {"perTrade": 3}, order(8), order(8), order(8)]
    client = make_client(FakeSession([FakeResponse(200, top_payload(sell=sell))]))
    assert client.get_quote({"id": "id-c", "slug": "id_c"}).platinum == 8


def test_realistic_price_prefers_single_item_order_with_same_unit_price(make_client):
    """«Звезда Аятан: Циан»: 6/6, 6/6, 1/1, 2, 20 -> unit 1.0; the perTrade=1 order is shown."""
    sell = [
        order(6, per_trade=6, quantity=330),
        order(6, per_trade=6, quantity=912),
        order(1, per_trade=1, quantity=120),
        order(2, per_trade=1, quantity=24),
        order(20, per_trade=1, quantity=20),
    ]
    client = make_client(FakeSession([FakeResponse(200, top_payload(sell=sell))]))
    q = client.get_quote({"id": "id-star", "slug": "ayatan_cyan_star"})
    assert q.platinum == 1 and q.per_trade == 1 and q.unit_price == 1.0
    assert q.quantity == 120


def test_realistic_price_keeps_bulk_order_when_only_bulk_has_that_price(make_client):
    """«Амараст-Звезда»: 5/6, 5/6, 6/6, 1, 1 -> 0.83/шт appears twice; the bulk order is kept."""
    sell = [
        order(5, per_trade=6, quantity=60),
        order(5, per_trade=6, quantity=30),
        order(6, per_trade=6, quantity=66),
        order(1, per_trade=1, quantity=16),
        order(1, per_trade=1, quantity=50),
    ]
    client = make_client(FakeSession([FakeResponse(200, top_payload(sell=sell))]))
    q = client.get_quote({"id": "id-amarast", "slug": "amarast_star"})
    assert q.platinum == 5 and q.per_trade == 6
    assert q.unit_price is not None and abs(q.unit_price - 5 / 6) < 1e-9
