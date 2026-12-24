"""0.8.3: rank-aware arcane pricing (PriceQuote contract + MarketClient).

Covers SPEC §3.1–3.3 and §9.1: the need table, the arcane_unit/arcane_estimated
formula, ``?rank=0`` / ``?rank=max_rank`` queries (never a bare ``/top`` for an
arcane), per-trade unit prices, adaptive slices + cache, old 0.8.2 cache rows
being refetched, raw_json["arcane"] replay + PII, negative cache, missing
max/rank-0 fallbacks (empty and 400), max_rank=3, partial/total failures,
non-arcane behaviour unchanged and prefetch rank merging.

F3: single-flight and prefetch keys include the needed arcane slice set, a
follower with other ranks fetches its own full quote, and a late narrow fetch
does not downgrade a fresh full quote.
"""
from __future__ import annotations

import json
import threading
import time

import pytest

from conftest import FakeResponse, FakeSession, order, top_payload

from havvframe.core.models import ARCANE_NEED, PriceQuote, arcane_need
from havvframe.market.client import (
    _needed_slices,
    _slices_ok,
    arcane_max_rank,
    is_arcane_row,
)

STRIKE = {"id": "id-strike", "slug": "arcane_strike"}
PRECISION = {"id": "id-precision", "slug": "arcane_precision"}
HUNT = {"id": "id-hunt", "slug": "exodia_hunt"}

UNSUPPORTED_RANK = {
    "apiVersion": "0.25.0",
    "data": None,
    "error": {"inputs": {"rank": "app.field.unsupportedValue"}},
}


# --- live-shaped sell lists (research/arcane_pricing/live_examples.md §1) ---
def _strike_r0() -> list[dict]:
    return [order(5, 1, 20, rank=0), order(5, 1, 14, rank=0), order(30, 6, 6, rank=0)]


def _strike_r5() -> list[dict]:
    return [
        order(70, 1, 1, rank=5),
        order(85, 1, 1, rank=5),
        order(90, 1, 1, rank=5),
        order(90, 1, 1, rank=5),
        order(90, 1, 1, rank=5),
    ]


def _precision_r0() -> list[dict]:
    return [
        order(7, 1, 2, rank=0),
        order(45, 6, 30, rank=0),
        order(8, 1, 14, rank=0),
        order(54, 6, 54, rank=0),
        order(10, 1, 43, rank=0),
    ]


def _precision_r5() -> list[dict]:
    return [
        order(140, 1, 1, rank=5),
        order(140, 1, 6, rank=5),
        order(140, 1, 1, rank=5),
        order(140, 1, 1, rank=5),
        order(150, 1, 1, rank=5),
    ]


def _hunt_r0() -> list[dict]:
    return [order(29, 1, 1, rank=0)]


def _hunt_r3() -> list[dict]:
    return [
        order(70, 1, 1, rank=3),
        order(70, 1, 1, rank=3),
        order(80, 1, 1, rank=3),
        order(84, 1, 1, rank=3),
        order(85, 1, 1, rank=3),
    ]


def _rank_of(call: dict) -> str:
    return call["url"].rsplit("?rank=", 1)[-1]


def _raw_for(db, item_id: str) -> dict:
    row = db.query("SELECT raw_json FROM price_cache WHERE item_id = ?", (item_id,))[0]
    return json.loads(row["raw_json"])


def _seed_legacy_arcane_row(db, wall: float, item_id: str, platinum: int, per_trade: int) -> None:
    """Seed a 0.8.2-style price_cache row: fresh, but raw_json has no "arcane" block."""
    raw = {
        "platform": "pc",
        "crossplay": 0,
        "fetched_at": int(wall),
        "sell": [
            {
                "platinum": platinum,
                "perTrade": per_trade,
                "quantity": 30,
                "status": "ingame",
                "platform": "pc",
                "crossplay": True,
            }
        ],
        "order": {},
    }
    db.execute(
        """INSERT INTO price_cache (item_id, platform, crossplay, min_price, per_trade, min_price_unit,
                                    quantity, seller_status, fetched_at, source, stale, error, raw_json)
           VALUES (?, 'pc', 0, ?, ?, ?, 30, 'ingame', ?, 'top', 0, NULL, ?)""",
        (item_id, platinum, per_trade, platinum / per_trade, int(wall), json.dumps(raw)),
    )


# --------------------------------------------------------------------------- 1-2: model contract
def test_arcane_need_table():
    assert ARCANE_NEED == (1, 3, 6, 10, 15, 21)
    assert [arcane_need(r) for r in range(6)] == [1, 3, 6, 10, 15, 21]
    assert arcane_need(6) == 21 and arcane_need(9) == 21  # clamp above the table
    assert arcane_need(-3) == 1 and arcane_need(0) == 1
    assert arcane_need(None) == 1 and arcane_need("bad") == 1
    assert arcane_need(2.9) == 6


def test_pricequote_arcane_unit_formula():
    q = PriceQuote(item_id="x", arcane=True, max_rank=5, rank0_unit=5.0, max_unit=90.0)
    assert [q.arcane_unit(r) for r in range(6)] == [5.0, 15.0, 30.0, 50.0, 75.0, 90.0]
    assert q.arcane_unit(7) == 90.0 and q.arcane_unit(-2) == 5.0  # clamped to max / 0
    assert [q.arcane_estimated(r) for r in range(6)] == [False, True, True, True, True, False]

    # max_rank=3 (Exodia/Pax/Residual/Virtuos): need[0..3], rank>3 clamps to maxed
    q3 = PriceQuote(item_id="hunt", arcane=True, max_rank=3, rank0_unit=29.0, max_unit=70.0)
    assert q3.arcane_unit(3) == 70.0
    assert q3.arcane_unit(2) == 174.0  # 29 * 6
    assert q3.arcane_unit(5) == 70.0  # clamp
    assert q3.arcane_estimated(3) is False and q3.arcane_estimated(2) is True

    # missing max slice -> rank0 * need[max] estimate
    only0 = PriceQuote(item_id="m0", arcane=True, max_rank=5, rank0_unit=5.0)
    assert only0.arcane_unit(5) == 105.0 and only0.arcane_estimated(5) is True
    # missing rank-0 slice -> inverse estimate from the max slice
    onlym = PriceQuote(item_id="mm", arcane=True, max_rank=5, max_unit=90.0)
    assert onlym.arcane_unit(0) == pytest.approx(90.0 / 21)
    assert onlym.arcane_unit(4) == pytest.approx(90.0 * 15 / 21)
    assert onlym.arcane_unit(5) == 90.0
    assert onlym.arcane_estimated(0) is True and onlym.arcane_estimated(5) is False

    # nothing known -> None
    empty = PriceQuote(item_id="e", arcane=True, max_rank=5)
    assert empty.arcane_unit(0) is None and empty.arcane_unit(5) is None

    # max_rank=None -> treated as 5 everywhere
    default_mr = PriceQuote(item_id="d", arcane=True, rank0_unit=2.0)
    assert default_mr.arcane_unit(5) == 42.0 and default_mr.arcane_estimated(5) is True

    # non-arcane quotes are unchanged: arcane_unit falls back to unit_price
    plain = PriceQuote(item_id="g", unit_price=2.0)
    assert plain.arcane is False and plain.max_rank is None
    assert plain.arcane_unit(0) == 2.0 and plain.arcane_unit(5) == 2.0
    assert plain.arcane_estimated(0) is False

    # old positional construction still works (fields appended at the end)
    old = PriceQuote("id", True, 2, 1, 2.0, "ingame", 5, 100, False, None)
    assert old.platinum == 2 and old.unit_price == 2.0 and old.arcane is False


# --------------------------------------------------------------------------- 3-4: network contract
def test_arcane_fetch_uses_rank_queries(make_client):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(200, top_payload(sell=_strike_r5())),
        ]
    )
    client = make_client(session)

    q = client.get_quote(STRIKE, ranks=[0, 5])

    assert len(session.calls) == 2
    assert session.calls[0]["url"] == "https://api.warframe.market/v2/orders/item/arcane_strike/top?rank=0"
    assert session.calls[1]["url"] == "https://api.warframe.market/v2/orders/item/arcane_strike/top?rank=5"
    assert all("/top?rank=" in c["url"] for c in session.calls)  # never a bare /top
    assert q.arcane is True and q.max_rank == 5
    assert q.rank0_unit == 5.0 and q.max_unit == 90.0
    assert [q.arcane_unit(r) for r in range(6)] == [5.0, 15.0, 30.0, 50.0, 75.0, 90.0]
    assert q.arcane_estimated(0) is False and q.arcane_estimated(5) is False
    assert q.arcane_estimated(1) is True and q.arcane_estimated(4) is True
    # base fields = the chosen rank-0 order (5/1, qty 20)
    assert q.platinum == 5 and q.per_trade == 1 and q.unit_price == 5.0
    assert q.quantity == 20 and q.seller_status == "ingame"
    assert q.available is True and q.stale is False and q.error is None
    assert q.arcane_slices == (0, 5)

    # default ranks=None means both slices; the cached quote already covers them
    assert client.get_quote(STRIKE).arcane_unit(5) == 90.0
    assert len(session.calls) == 2


def test_arcane_per_trade_unit(make_client, db):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_precision_r0())),
            FakeResponse(200, top_payload(sell=_precision_r5())),
        ]
    )
    client = make_client(session)

    q = client.get_quote(PRECISION, ranks=[0, 5])

    # 45 / 6 = 7.5 beats 7/1 and 8/1 by the realistic-order rule; it is a bundle.
    assert q.rank0_unit == 7.5 and q.max_unit == 140.0
    assert q.arcane_unit(0) == 7.5
    assert q.arcane_unit(1) == 22.5
    assert q.arcane_unit(2) == 45.0
    assert q.arcane_unit(3) == 75.0
    assert q.arcane_unit(4) == 112.5
    assert q.arcane_unit(5) == 140.0
    assert q.platinum == 45 and q.per_trade == 6 and q.unit_price == 7.5
    assert q.quantity == 30 and q.seller_status == "ingame"
    assert q.arcane_estimated(0) is False and q.arcane_estimated(5) is False
    assert q.arcane_estimated(1) is True and q.arcane_estimated(4) is True
    row = db.query("SELECT min_price, per_trade, min_price_unit FROM price_cache WHERE item_id='id-precision'")[0]
    assert (row["min_price"], row["per_trade"], row["min_price_unit"]) == (45, 6, 7.5)


# --------------------------------------------------------------------------- 5: adaptive slices / cache
def test_needed_slices_mapping():
    assert _needed_slices(None, 5) == (0, 5)
    assert _needed_slices(None, 3) == (0, 3)
    assert _needed_slices(None, 0) == (0,)
    assert _needed_slices([0], 5) == (0,)
    assert _needed_slices([5], 5) == (5,)
    assert _needed_slices([4], 5) == (0,)  # intermediate ranks -> rank-0 formula
    assert _needed_slices([3], 3) == (3,)
    assert _needed_slices([5], 3) == (3,)  # max_rank=3: rank 5 means "maxed" -> slice 3
    assert _needed_slices([0, 5], 5) == (0, 5)
    assert _needed_slices([], 5) == (0,)
    assert _needed_slices(["bad", 5], 5) == (5,)


def test_slices_ok():
    q0 = PriceQuote(item_id="x", arcane=True, max_rank=5, arcane_slices=(0,))
    assert _slices_ok(q0, (0,)) is True
    assert _slices_ok(q0, (5,)) is False
    assert _slices_ok(q0, (0, 5)) is False
    assert _slices_ok(q0, ()) is True
    assert _slices_ok(PriceQuote(item_id="x"), ()) is False  # non-arcane / old cache row


def test_arcane_adaptive_slices(make_client):
    # ranks=[0] -> one request (?rank=0); maxed price falls back to rank0 * need[5]
    session = FakeSession([FakeResponse(200, top_payload(sell=_strike_r0()))])
    client = make_client(session)
    q0 = client.get_quote(STRIKE, ranks=[0])
    assert len(session.calls) == 1 and session.calls[0]["url"].endswith("/top?rank=0")
    assert q0.arcane is True and q0.arcane_slices == (0,)
    assert q0.max_unit is None and q0.rank0_unit == 5.0
    assert q0.arcane_unit(5) == 105.0 and q0.arcane_estimated(5) is True
    assert q0.arcane_unit(4) == 75.0 and q0.arcane_estimated(4) is True

    # the same ranks again are served from memory (the quote has the needed slice)
    assert client.get_quote(STRIKE, ranks=[0]).arcane_unit(0) == 5.0
    assert len(session.calls) == 1

    # ranks=[0,5] on a cached [0]-only quote -> refetch (needs the max slice)
    session.queue(
        FakeResponse(200, top_payload(sell=_strike_r0())),
        FakeResponse(200, top_payload(sell=_strike_r5())),
    )
    both = client.get_quote(STRIKE, ranks=[0, 5])
    assert len(session.calls) == 3
    assert [_rank_of(c) for c in session.calls[1:]] == ["0", "5"]
    assert both.arcane_slices == (0, 5)
    assert both.arcane_unit(4) == 75.0 and both.arcane_unit(5) == 90.0

    # ranks=[5] only -> one request (?rank=5); rank-0 price is the inverse estimate
    session2 = FakeSession([FakeResponse(200, top_payload(sell=_strike_r5()))])
    client2 = make_client(session2, db_obj=None)
    qm = client2.get_quote(STRIKE, ranks=[5])
    assert len(session2.calls) == 1 and session2.calls[0]["url"].endswith("/top?rank=5")
    assert qm.arcane_slices == (5,)
    assert qm.rank0_unit is None and qm.max_unit == 90.0
    assert qm.arcane_unit(0) == pytest.approx(90.0 / 21)
    assert qm.arcane_unit(1) == pytest.approx(90.0 * 3 / 21)
    assert qm.arcane_unit(4) == pytest.approx(90.0 * 15 / 21)
    assert qm.arcane_unit(5) == 90.0
    assert qm.arcane_estimated(0) is True and qm.arcane_estimated(4) is True
    assert qm.arcane_estimated(5) is False
    assert qm.platinum == 90 and qm.per_trade == 1 and qm.unit_price == 90.0
    # repeat: covered by the cached slice, no new HTTP
    assert client2.get_quote(STRIKE, ranks=[5]).arcane_unit(5) == 90.0
    assert len(session2.calls) == 1


# --------------------------------------------------------------------------- 6: old 0.8.2 cache rows
def test_arcane_old_cache_is_refetched(make_client, db, fake_time):
    _seed_legacy_arcane_row(db, fake_time.wall, "id-strike", 5, 1)
    session = FakeSession([FakeResponse(200, top_payload(sell=_strike_r0()))])
    client = make_client(session)

    old = client.cached_quote("id-strike")
    assert old is not None and old.available is True
    assert old.arcane is False and old.arcane_slices == ()  # 0.8.2 row, no "arcane" block
    assert session.calls == []

    # prefetch must NOT consider the old row fresh for an arcane
    assert client.prefetch([{"id": "id-strike", "slug": "arcane_strike", "ranks": [0]}]) == 1
    assert client.wait_prefetch(timeout=5.0) is True
    assert len(session.calls) == 1 and session.calls[0]["url"].endswith("/top?rank=0")

    fresh = client.cached_quote("id-strike")
    assert fresh is not None and fresh.arcane is True and fresh.arcane_slices == (0,)
    assert fresh.arcane_unit(0) == 5.0 and fresh.max_unit is None


def test_arcane_old_cache_get_quote_refetches(make_client, db, fake_time):
    _seed_legacy_arcane_row(db, fake_time.wall, "id-precision", 45, 6)
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_precision_r0())),
            FakeResponse(200, top_payload(sell=_precision_r5())),
        ]
    )
    client = make_client(session)

    old = client.cached_quote("id-precision")
    assert old is not None and old.arcane is False and old.unit_price == 7.5

    q = client.get_quote(PRECISION, ranks=[0, 5])
    assert len(session.calls) == 2
    assert [_rank_of(c) for c in session.calls] == ["0", "5"]
    assert q.arcane is True and q.rank0_unit == 7.5 and q.max_unit == 140.0
    assert q.arcane_unit(4) == 112.5 and q.arcane_unit(5) == 140.0


# --------------------------------------------------------------------------- 7: raw_json replay + PII
def test_arcane_raw_replay_and_pii(make_client, db, fake_time):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_precision_r0())),
            FakeResponse(200, top_payload(sell=_precision_r5())),
        ]
    )
    client = make_client(session)
    q = client.get_quote(PRECISION, ranks=[0, 5])
    assert q.arcane is True and q.rank0_unit == 7.5 and q.max_unit == 140.0

    row = db.query(
        "SELECT min_price, per_trade, min_price_unit, raw_json FROM price_cache WHERE item_id='id-precision'"
    )[0]
    assert (row["min_price"], row["per_trade"], row["min_price_unit"]) == (45, 6, 7.5)
    raw_text = row["raw_json"]
    raw = json.loads(raw_text)
    a = raw["arcane"]
    assert a["max_rank"] == 5 and a["slices"] == [0, 5]
    assert a["errors"] == {"0": None, "5": None}
    assert len(a["sell0"]) == 5 and all(o["rank"] == 0 for o in a["sell0"])
    assert len(a["sell_max"]) == 5 and all(o["rank"] == 5 for o in a["sell_max"])
    assert raw["sell"] == a["sell0"]  # old readers keep working
    assert raw["sell"][1]["platinum"] == 45 and raw["sell"][1]["perTrade"] == 6
    assert raw["sell"][1]["rank"] == 0
    buy = raw["buy"]
    assert isinstance(buy, list) and buy == []
    # PII-free: only the slim order projection is persisted
    for pii in ("user-secret-id", "sellername", "SellerOne", "avatar", "ingameName"):
        assert pii not in raw_text

    # a brand-new client replays the arcane quote from price_cache (empty memory)
    again = make_client(FakeSession([]))
    cached = again.cached_quote("id-precision")
    assert cached is not None and cached.available is True and cached.arcane is True
    assert cached.max_rank == 5 and cached.arcane_slices == (0, 5)
    assert cached.rank0_unit == 7.5 and cached.max_unit == 140.0
    assert cached.platinum == 45 and cached.per_trade == 6 and cached.unit_price == 7.5
    assert cached.quantity == 30 and cached.seller_status == "ingame"
    assert cached.arcane_unit(0) == 7.5 and cached.arcane_unit(4) == 112.5
    assert cached.arcane_unit(5) == 140.0
    assert cached.arcane_estimated(0) is False and cached.arcane_estimated(4) is True

    # warm_cache_from_store / peek_quote carry the same fields (no signature change)
    warm = make_client(FakeSession([]))
    assert warm.warm_cache_from_store() >= 1
    peek = warm.peek_quote("id-precision")
    assert peek is not None and peek.arcane is True and peek.rank0_unit == 7.5
    assert peek.max_unit == 140.0 and peek.arcane_unit(4) == 112.5


# --------------------------------------------------------------------------- 8: negative cache
def test_arcane_negative_cache(make_client, db):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=[])),
            FakeResponse(200, top_payload(sell=[])),
        ]
    )
    client = make_client(session)
    q = client.get_quote(STRIKE, ranks=[0, 5])

    assert len(session.calls) == 2
    assert q.available is False and q.arcane is True and q.error is None
    assert q.max_rank == 5 and q.arcane_slices == (0, 5)
    assert q.rank0_unit is None and q.max_unit is None
    assert q.arcane_unit(0) is None and q.arcane_unit(5) is None
    assert q.fetched_at is not None

    # within TTL the negative quote is a valid cache hit for any needed subset
    assert client.get_quote(STRIKE, ranks=[0, 5]).available is False
    assert client.get_quote(STRIKE, ranks=[0]).available is False
    assert len(session.calls) == 2
    # ... and prefetch does not re-request it
    assert client.prefetch([{"id": "id-strike", "slug": "arcane_strike", "ranks": [0, 5]}]) == 0

    row = db.query("SELECT min_price, raw_json FROM price_cache WHERE item_id='id-strike'")[0]
    assert row["min_price"] is None
    raw = json.loads(row["raw_json"])
    assert "arcane" in raw and raw["arcane"]["slices"] == [0, 5]
    assert raw["arcane"]["sell0"] == [] and raw["arcane"]["sell_max"] == []

    # the persisted row replays as an arcane negative quote (not as a plain/old row)
    again = make_client(FakeSession([]))
    cached = again.cached_quote("id-strike")
    assert cached is not None and cached.available is False and cached.arcane is True
    assert cached.max_rank == 5 and cached.arcane_slices == (0, 5)
    assert cached.arcane_unit(0) is None and cached.error is None


# --------------------------------------------------------------------------- 9-10: fallbacks
def test_arcane_missing_max_falls_back(make_client, db):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(200, top_payload(sell=[])),  # 200 + empty sell = no max-rank orders
        ]
    )
    client = make_client(session)
    q = client.get_quote(STRIKE, ranks=[0, 5])

    assert len(session.calls) == 2
    assert q.available is True and q.arcane is True and q.error is None
    assert q.rank0_unit == 5.0 and q.max_unit is None
    assert q.arcane_unit(5) == 105.0 == 5.0 * 21
    assert q.arcane_unit(4) == 75.0
    assert q.arcane_estimated(5) is True and q.arcane_estimated(0) is False
    assert q.arcane_slices == (0, 5)
    raw = _raw_for(db, "id-strike")
    assert raw["arcane"]["errors"] == {"0": None, "5": None}
    assert raw["arcane"]["sell_max"] == [] and len(raw["arcane"]["sell0"]) == 3


def test_arcane_max_400_is_treated_as_empty_slice(make_client, db):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(400, UNSUPPORTED_RANK),
        ]
    )
    client = make_client(session, max_retries=2)
    q = client.get_quote(STRIKE, ranks=[0, 5])

    assert len(session.calls) == 2  # a 400 is not retried
    assert q.available is True and q.arcane is True and q.error is None
    assert q.rank0_unit == 5.0 and q.max_unit is None
    assert q.arcane_unit(5) == 105.0 and q.arcane_estimated(5) is True
    raw = _raw_for(db, "id-strike")
    assert raw["arcane"]["errors"] == {"0": None, "5": "HTTP 400"}

    # stale catalog max_rank: a max-only request gets only a 400 -> empty arcane
    # negative quote (no exception), not a plain error.
    session2 = FakeSession([FakeResponse(400, UNSUPPORTED_RANK)])
    client2 = make_client(session2, max_retries=2, db_obj=None)
    q2 = client2.get_quote(STRIKE, ranks=[5])
    assert len(session2.calls) == 1
    assert q2.available is False and q2.arcane is True and q2.error is None
    assert q2.arcane_slices == (5,) and q2.max_rank == 5
    assert q2.arcane_unit(5) is None and q2.arcane_unit(0) is None


def test_arcane_missing_rank0_falls_back(make_client, db):
    session = FakeSession([FakeResponse(200, top_payload(sell=_strike_r5()))])
    client = make_client(session)
    q = client.get_quote(STRIKE, ranks=[5])

    assert len(session.calls) == 1 and session.calls[0]["url"].endswith("/top?rank=5")
    assert q.available is True and q.arcane is True and q.error is None
    assert q.rank0_unit is None and q.max_unit == 90.0
    assert q.arcane_unit(0) == pytest.approx(90.0 / 21)
    assert q.arcane_unit(1) == pytest.approx(90.0 * 3 / 21)
    assert q.arcane_unit(4) == pytest.approx(90.0 * 15 / 21)
    assert q.arcane_unit(5) == 90.0
    assert q.arcane_estimated(0) is True and q.arcane_estimated(4) is True
    assert q.arcane_estimated(5) is False
    # base fields fall back to the chosen max-rank order (min_price stays non-NULL)
    assert q.platinum == 90 and q.per_trade == 1 and q.unit_price == 90.0
    row = db.query("SELECT min_price, min_price_unit, raw_json FROM price_cache WHERE item_id='id-strike'")[0]
    assert (row["min_price"], row["min_price_unit"]) == (90, 90.0)
    raw = json.loads(row["raw_json"])
    assert raw["sell"] == [] and raw["arcane"]["sell0"] == []
    assert len(raw["arcane"]["sell_max"]) == 5 and raw["arcane"]["slices"] == [5]

    # replay: rank-0 slice missing, max present -> inverse estimate survives a new client
    again = make_client(FakeSession([]))
    cached = again.cached_quote("id-strike")
    assert cached is not None and cached.arcane is True and cached.available is True
    assert cached.rank0_unit is None and cached.max_unit == 90.0
    assert cached.arcane_unit(0) == pytest.approx(90.0 / 21)
    assert cached.platinum == 90 and cached.unit_price == 90.0


# --------------------------------------------------------------------------- 11: max_rank=3
def test_arcane_max_rank_3(make_client, db):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_hunt_r0())),
            FakeResponse(200, top_payload(sell=_hunt_r3())),
        ]
    )
    client = make_client(session)
    q = client.get_quote(HUNT, ranks=[0, 3])

    assert len(session.calls) == 2
    assert [_rank_of(c) for c in session.calls] == ["0", "3"]
    assert all("?rank=5" not in c["url"] for c in session.calls)  # max_rank=3 -> never rank 5
    assert q.arcane is True and q.max_rank == 3
    assert q.rank0_unit == 29.0 and q.max_unit == 70.0
    assert q.arcane_unit(0) == 29.0
    assert q.arcane_unit(1) == 87.0  # 29 * 3
    assert q.arcane_unit(2) == 174.0  # 29 * 6 (estimate)
    assert q.arcane_unit(3) == 70.0  # market max
    assert q.arcane_unit(4) == 70.0 and q.arcane_unit(9) == 70.0  # clamp to maxed
    assert q.arcane_estimated(2) is True and q.arcane_estimated(3) is False
    assert q.arcane_estimated(4) is False
    raw = _raw_for(db, "id-hunt")
    assert raw["arcane"]["max_rank"] == 3 and raw["arcane"]["slices"] == [0, 3]
    assert all(o["rank"] == 3 for o in raw["arcane"]["sell_max"])


# --------------------------------------------------------------------------- 12 + 15: failures / stale
def test_arcane_partial_failure_keeps_the_good_slice(make_client, db):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(500),
            FakeResponse(500),
        ]
    )
    client = make_client(session, max_retries=1)
    q = client.get_quote(STRIKE, ranks=[0, 5])

    assert len(session.calls) == 3
    assert [_rank_of(c) for c in session.calls] == ["0", "5", "5"]  # 500 retried once
    assert q.available is True and q.arcane is True and q.error is None
    assert q.rank0_unit == 5.0 and q.max_unit is None
    assert q.arcane_unit(5) == 105.0 and q.arcane_estimated(5) is True
    assert q.arcane_slices == (0, 5)
    raw = _raw_for(db, "id-strike")
    assert raw["arcane"]["errors"] == {"0": None, "5": "HTTP 500"}
    assert len(raw["arcane"]["sell0"]) == 3 and raw["arcane"]["sell_max"] == []


def test_arcane_all_slices_fail_returns_error_quote(make_client):
    session = FakeSession([FakeResponse(500), FakeResponse(500)])
    client = make_client(session, max_retries=0, db_obj=None)
    q = client.get_quote(STRIKE, ranks=[0, 5])

    assert len(session.calls) == 2
    assert q.available is False and q.stale is False
    assert q.error == "HTTP 500"
    # failure backoff: within failure_ttl no new HTTP request
    again = client.get_quote(STRIKE, ranks=[0, 5])
    assert again.error == "HTTP 500" and again.available is False
    assert len(session.calls) == 2


def test_quotes_for_stale_arcanes(make_client, fake_time):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(200, top_payload(sell=_strike_r5())),
        ]
    )
    client = make_client(session, max_retries=0, ttl=45, failure_ttl=30.0)
    fresh = client.get_quote(STRIKE, ranks=[0, 5])
    assert fresh.stale is False and fresh.arcane_unit(4) == 75.0 and fresh.arcane_unit(5) == 90.0

    fake_time.wall += 46.0  # TTL elapsed; the refresh fails on both slices
    session.queue(FakeResponse(500), FakeResponse(500))
    stale = client.get_quote(STRIKE, force=True, ranks=[0, 5])

    assert len(session.calls) == 4
    assert stale.available is True and stale.stale is True and stale.arcane is True
    assert stale.error == "HTTP 500"
    assert stale.rank0_unit == 5.0 and stale.max_unit == 90.0
    assert stale.arcane_unit(4) == 75.0 and stale.arcane_unit(5) == 90.0
    assert stale.arcane_slices == (0, 5)
    assert stale.fetched_at == fresh.fetched_at

    # failure backoff: served stale from memory, no HTTP
    again = client.get_quote(STRIKE, ranks=[0, 5])
    assert again.stale is True and again.arcane_unit(5) == 90.0 and again.error == "HTTP 500"
    assert len(session.calls) == 4


# --------------------------------------------------------------------------- 13: non-arcane unchanged
def test_arcane_row_predicate_and_max_rank():
    row = {"game_ref": "/Lotus/Upgrades/CosmeticEnhancers/Offensive/X", "category": "other"}
    assert is_arcane_row(row) is True
    assert is_arcane_row({**row, "category": "mod"}) is False  # mods are never arcanes
    assert is_arcane_row({**row, "category": None}) is True
    assert is_arcane_row({"game_ref": "/Lotus/Upgrades/Mods/X", "category": "other"}) is False
    assert is_arcane_row({}) is False
    assert arcane_max_rank({"max_rank": 3}) == 3
    assert arcane_max_rank({"max_rank": "3"}) == 3
    assert arcane_max_rank({"max_rank": None}) == 5
    assert arcane_max_rank({}) == 5
    assert arcane_max_rank({"max_rank": "bad"}) == 5


def test_non_arcane_unchanged(make_client, db):
    session = FakeSession([FakeResponse(200, top_payload(sell=[order(2, quantity=3)]))])
    client = make_client(session)
    q = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})

    assert len(session.calls) == 1
    assert session.calls[0]["url"] == (
        "https://api.warframe.market/v2/orders/item/gyre_prime_systems_blueprint/top"
    )
    assert "?" not in session.calls[0]["url"]
    assert q.arcane is False and q.max_rank is None
    assert q.rank0_unit is None and q.max_unit is None and q.arcane_slices == ()
    assert q.arcane_unit(0) == q.unit_price == 2.0 and q.arcane_unit(5) == 2.0
    assert q.arcane_estimated(0) is False
    assert _slices_ok(q, (0,)) is False
    raw = _raw_for(db, "id-gyre")
    assert "arcane" not in raw
    assert raw["sell"][0]["rank"] is None  # slim order gains only the rank key

    # ranks= is ignored for non-arcanes: still exactly one plain /top GET
    session.queue(FakeResponse(200, top_payload(sell=[order(3)])))
    q2 = client.get_quote({"id": "id-bronco", "slug": "bronco_prime_receiver"}, ranks=[0, 5])
    assert len(session.calls) == 2
    assert session.calls[1]["url"].endswith("/bronco_prime_receiver/top")
    assert "?" not in session.calls[1]["url"]
    assert q2.arcane is False and q2.platinum == 3


# --------------------------------------------------------------------------- 14: prefetch
def test_prefetch_arcane_ranks_merged(make_client):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(200, top_payload(sell=_strike_r5())),
        ]
    )
    client = make_client(session)

    queued = client.prefetch(
        [
            {"id": "id-strike", "slug": "arcane_strike", "ranks": [0]},
            {"id": "id-strike", "slug": "arcane_strike", "ranks": [5]},
        ]
    )
    assert queued == 1  # duplicate item ids are merged into one queue entry
    assert client.wait_prefetch(timeout=5.0) is True
    assert len(session.calls) == 2
    assert sorted(_rank_of(c) for c in session.calls) == ["0", "5"]
    cached = client.cached_quote("id-strike")
    assert cached is not None and cached.arcane is True and cached.arcane_slices == (0, 5)
    assert cached.arcane_unit(0) == 5.0 and cached.arcane_unit(5) == 90.0

    # the fresh quote now covers [0] and [0,5]: nothing is re-queued
    assert client.prefetch([{"id": "id-strike", "slug": "arcane_strike", "ranks": [0]}]) == 0
    assert client.prefetch([{"id": "id-strike", "slug": "arcane_strike", "ranks": [0, 5]}]) == 0


def test_prefetch_arcane_fetches_only_needed_slices(make_client):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(200, top_payload(sell=_hunt_r0())),
            FakeResponse(200, top_payload(sell=_hunt_r3())),
        ]
    )
    client = make_client(session)
    queued = client.prefetch(
        [
            {"id": "id-strike", "slug": "arcane_strike", "ranks": [0]},
            {"id": "id-hunt", "slug": "exodia_hunt", "ranks": [0, 3]},
        ]
    )
    assert queued == 2
    assert client.wait_prefetch(timeout=5.0) is True
    assert len(session.calls) == 3
    assert sorted(_rank_of(c) for c in session.calls) == ["0", "0", "3"]

    strike = client.cached_quote("id-strike")
    hunt = client.cached_quote("id-hunt")
    assert strike is not None and strike.arcane_slices == (0,) and strike.max_unit is None
    assert strike.arcane_unit(5) == 105.0  # formula fallback until the max slice is needed
    assert hunt is not None and hunt.arcane_slices == (0, 3) and hunt.max_rank == 3
    assert hunt.arcane_unit(3) == 70.0 and hunt.arcane_unit(2) == 174.0

    # a later prefetch that needs the maxed slice of id-strike re-queues it and
    # fetches both needed slices (the cached quote only has [0])
    session.queue(
        FakeResponse(200, top_payload(sell=_strike_r0())),
        FakeResponse(200, top_payload(sell=_strike_r5())),
    )
    assert client.prefetch([{"id": "id-strike", "slug": "arcane_strike", "ranks": [0, 5]}]) == 1
    assert client.wait_prefetch(timeout=5.0) is True
    assert len(session.calls) == 5
    updated = client.cached_quote("id-strike")
    assert updated is not None and updated.arcane_slices == (0, 5)
    assert updated.max_unit == 90.0 and updated.arcane_unit(5) == 90.0


def test_prefetch_arcane_without_ranks_fetches_both_slices(make_client):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(200, top_payload(sell=_strike_r5())),
        ]
    )
    client = make_client(session)
    assert client.prefetch([{"id": "id-strike", "slug": "arcane_strike"}]) == 1
    assert client.wait_prefetch(timeout=5.0) is True
    assert len(session.calls) == 2
    assert sorted(_rank_of(c) for c in session.calls) == ["0", "5"]
    cached = client.cached_quote("id-strike")
    assert cached is not None and cached.arcane_slices == (0, 5)
    assert cached.rank0_unit == 5.0 and cached.max_unit == 90.0


def test_force_prefetch_without_ranks_replaces_fresh_wide_arcane_quote(make_client, db):
    """«Обновить цены»: a fresh full quote must not swallow a forced full refresh.

    The button sends arcane entries WITHOUT ``ranks`` (= both slices) and
    ``force=True``.  A narrow forced slice (e.g. only rank 0) would be dropped by
    ``_supersedes`` because the fresh cached quote is wider, so this guards the
    no-ranks shape and the new prices actually reaching memory + price_cache.
    """
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(200, top_payload(sell=_strike_r5())),
        ]
    )
    client = make_client(session)
    first = client.get_quote(STRIKE)
    assert first.arcane_slices == (0, 5)
    assert first.rank0_unit == 5.0 and first.max_unit == 90.0

    # Wide quote is fresh in memory and in price_cache: normal prefetch skips it.
    assert client.prefetch([{"id": "id-strike", "slug": "arcane_strike"}]) == 0
    assert len(session.calls) == 2

    session.queue(
        FakeResponse(200, top_payload(sell=[order(11, 1, 10, rank=0)])),
        FakeResponse(200, top_payload(sell=[order(111, 1, 1, rank=5)])),
    )
    assert client.prefetch([{"id": "id-strike", "slug": "arcane_strike"}], force=True) == 1
    assert client.wait_prefetch(timeout=5.0) is True
    assert [_rank_of(c) for c in session.calls] == ["0", "5", "0", "5"]

    for updated in (client.peek_quote("id-strike"), client.cached_quote("id-strike")):
        assert updated is not None and updated.arcane_slices == (0, 5)
        assert updated.rank0_unit == 11.0 and updated.max_unit == 111.0
    assert _raw_for(db, "id-strike")["arcane"]["slices"] == [0, 5]


def test_arcane_catalog_max_rank_none_defaults_to_5(make_client):
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(200, top_payload(sell=_strike_r5())),
        ]
    )
    client = make_client(session)
    q = client.get_quote({"id": "id-broken-rank", "slug": "arcane_broken_rank"})

    assert [_rank_of(c) for c in session.calls] == ["0", "5"]  # None -> default max_rank 5
    assert q.arcane is True and q.max_rank == 5
    assert q.rank0_unit == 5.0 and q.max_unit == 90.0


# --------------------------------------------------------------------------- F3: slice-set-scoped flights / prefetch
def _wait_for_flights(client, count: int, timeout: float = 3.0) -> bool:
    """Poll until ``client`` tracks ``count`` in-flight quote fetches."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with client._state_lock:
            if len(client._flights) >= count:
                return True
        time.sleep(0.005)
    return False


def _assert_full_strike_quote(quote) -> None:
    """The [0,5] quote must carry both real market slices (not rank0 * need)."""
    assert quote is not None and quote.arcane is True and quote.max_rank == 5
    assert quote.arcane_slices == (0, 5)
    assert quote.rank0_unit == 5.0 and quote.max_unit == 90.0
    assert quote.arcane_unit(5) == 90.0  # not the formula 5.0 * 21 == 105.0
    assert quote.arcane_estimated(0) is False and quote.arcane_estimated(5) is False


@pytest.mark.parametrize(
    "leader_ranks, leader_payload, follower_payloads, expected_ranks",
    [
        ([0], _strike_r0, [_strike_r0, _strike_r5], ["0", "0", "5"]),
        ([5], _strike_r5, [_strike_r0, _strike_r5], ["5", "0", "5"]),
    ],
    ids=["leader-rank0", "leader-rank5"],
)
def test_get_quote_follower_with_other_ranks_gets_its_own_slices(
    make_client, db, leader_ranks, leader_payload, follower_payloads, expected_ranks
):
    """F3-A: a [0,5] caller must not join a [0]- or [5]-only flight."""
    started = threading.Event()
    release = threading.Event()

    def slow_leader(url, headers, timeout):
        started.set()
        assert release.wait(5.0)
        return FakeResponse(200, top_payload(sell=leader_payload()))

    session = FakeSession(
        [slow_leader]
        + [FakeResponse(200, top_payload(sell=sell())) for sell in follower_payloads]
    )
    client = make_client(session, max_retries=0)
    leader_out: list = []
    follower_out: list = []
    errors: list = []

    def leader_call():
        try:
            leader_out.append(client.get_quote(STRIKE, ranks=leader_ranks))
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(exc)

    def follower_call():
        try:
            follower_out.append(client.get_quote(STRIKE, ranks=[0, 5]))
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(exc)

    leader = threading.Thread(target=leader_call, name="f3-leader")
    follower = threading.Thread(target=follower_call, name="f3-follower")
    leader.start()
    try:
        assert started.wait(2.0), "the leader never reached the slow HTTP call"
        follower.start()
        # The follower must register its own fetch instead of waiting on the
        # leader's flight (the old key ignored the needed slice set).
        assert _wait_for_flights(client, 2), "the follower joined the leader's flight"
    finally:
        release.set()
        leader.join(5.0)
        follower.join(5.0)

    assert not leader.is_alive() and not follower.is_alive()
    assert not errors
    assert len(leader_out) == 1 and len(follower_out) == 1
    lead, full = leader_out[0], follower_out[0]

    # The leader still gets exactly the narrow slice set it asked for.
    assert lead.arcane_slices == tuple(leader_ranks)
    _assert_full_strike_quote(full)
    # Both follower slices were fetched, after the leader's own single request.
    assert [_rank_of(c) for c in session.calls] == expected_ranks
    # The shared cache ends with the fuller quote, whichever commit lands first.
    for cached in (client.peek_quote("id-strike"), client.cached_quote("id-strike")):
        _assert_full_strike_quote(cached)
    assert _raw_for(db, "id-strike")["arcane"]["slices"] == [0, 5]
    # ... so a later wide call is a cache hit: no downgrade and no extra HTTP.
    _assert_full_strike_quote(client.get_quote(STRIKE, ranks=[0, 5]))
    assert len(session.calls) == 3


def test_narrow_get_quote_finishing_after_wide_does_not_downgrade_cache(make_client, db, fake_time):
    """F3-A: a [0] result landing after a [0,5] one must not replace the full quote."""
    narrow_started = threading.Event()
    wide_done = threading.Event()
    release_narrow = threading.Event()
    narrow_thread: list = []
    real_sleep = fake_time.sleep

    def gated_sleep(seconds):
        # Hold the narrow caller in its retry backoff (outside the HTTP lock),
        # so the wide caller can finish first. Only the narrow thread blocks.
        if narrow_thread and threading.current_thread() is narrow_thread[0] and not release_narrow.is_set():
            narrow_started.set()
            assert release_narrow.wait(5.0)
            return
        real_sleep(seconds)

    session = FakeSession(
        [
            FakeResponse(500),  # narrow attempt 1 -> retry backoff (gated)
            FakeResponse(200, top_payload(sell=_strike_r0())),  # wide rank 0
            FakeResponse(200, top_payload(sell=_strike_r5())),  # wide rank 5
            FakeResponse(200, top_payload(sell=_strike_r0())),  # narrow retry
        ]
    )
    client = make_client(session, max_retries=1, backoff_base=1.0, sleep=gated_sleep)
    narrow_out: list = []
    wide_out: list = []
    errors: list = []

    def narrow_call():
        narrow_thread.append(threading.current_thread())
        try:
            narrow_out.append(client.get_quote(STRIKE, ranks=[0]))
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(exc)

    def wide_call():
        try:
            wide_out.append(client.get_quote(STRIKE, ranks=[0, 5]))
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(exc)
        finally:
            wide_done.set()

    narrow = threading.Thread(target=narrow_call, name="f3-narrow")
    narrow.start()
    wide = None
    wide_finished_first = False
    try:
        assert narrow_started.wait(2.0), "the narrow caller never reached the retry backoff"
        wide = threading.Thread(target=wide_call, name="f3-wide")
        wide.start()
        # New code: [0,5] does not join the [0] flight, so it finishes while the
        # narrow caller is still held in its retry backoff.
        wide_finished_first = wide_done.wait(2.0)
    finally:
        release_narrow.set()
        narrow.join(5.0)
        if wide is not None:
            wide.join(5.0)

    assert not narrow.is_alive() and (wide is None or not wide.is_alive())
    assert not errors and len(narrow_out) == 1 and len(wide_out) == 1
    assert wide_finished_first, "the wide caller waited on the narrow flight instead of fetching its own slices"
    _assert_full_strike_quote(wide_out[0])
    assert narrow_out[0].arcane_slices == (0,)  # the narrow caller keeps its own result
    for cached in (client.peek_quote("id-strike"), client.cached_quote("id-strike")):
        _assert_full_strike_quote(cached)
    assert _raw_for(db, "id-strike")["arcane"]["slices"] == [0, 5]
    assert [_rank_of(c) for c in session.calls] == ["0", "0", "5", "0"]
    # The fresh full quote served the next wide call from cache (no HTTP at all).
    _assert_full_strike_quote(client.get_quote(STRIKE, ranks=[0, 5]))
    assert len(session.calls) == 4


def test_narrow_get_quote_does_not_downgrade_fresh_full_quote_in_db(make_client, db):
    """F3-A: with cold memory, a narrow fetch must not overwrite a fresh full row."""
    session = FakeSession(
        [
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(200, top_payload(sell=_strike_r5())),
        ]
    )
    client = make_client(session)
    _assert_full_strike_quote(client.get_quote(STRIKE, ranks=[0, 5]))

    client.clear_cache()  # memory only: the fresh full quote stays in price_cache
    assert client.peek_quote("id-strike") is None
    session.queue(FakeResponse(200, top_payload(sell=_strike_r0())))
    narrow = client.get_quote(STRIKE, ranks=[0])

    assert narrow.arcane_slices == (0,)  # the caller still gets what it asked for
    assert len(session.calls) == 3
    for cached in (client.peek_quote("id-strike"), client.cached_quote("id-strike")):
        _assert_full_strike_quote(cached)
    assert _raw_for(db, "id-strike")["arcane"]["slices"] == [0, 5]
    # The full quote is back in memory and serves the next wide call without HTTP.
    _assert_full_strike_quote(client.get_quote(STRIKE, ranks=[0, 5]))
    assert len(session.calls) == 3


def test_prefetch_wide_slices_not_skipped_while_narrow_get_quote_in_flight(make_client, db):
    """F3-B: [0,5] prefetch is queued even though a [0] get_quote is flying."""
    started = threading.Event()
    release = threading.Event()

    def slow_r0(url, headers, timeout):
        started.set()
        assert release.wait(5.0)
        return FakeResponse(200, top_payload(sell=_strike_r0()))

    session = FakeSession(
        [
            slow_r0,
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(200, top_payload(sell=_strike_r5())),
        ]
    )
    client = make_client(session, max_retries=0)
    narrow_out: list = []
    errors: list = []

    def narrow_call():
        try:
            narrow_out.append(client.get_quote(STRIKE, ranks=[0]))
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(exc)

    narrow = threading.Thread(target=narrow_call, name="f3-narrow")
    narrow.start()
    queued = 0
    wait_ok = False
    try:
        assert started.wait(2.0), "the narrow get_quote never reached the slow HTTP call"
        queued = client.prefetch([{"id": "id-strike", "slug": "arcane_strike", "ranks": [0, 5]}])
    finally:
        release.set()
        narrow.join(5.0)
        wait_ok = client.wait_prefetch(timeout=5.0)
        client.close()

    assert not narrow.is_alive()
    assert not errors and len(narrow_out) == 1
    assert queued == 1, "the [0,5] prefetch was swallowed by the in-flight [0] get_quote"
    assert wait_ok is True
    assert [_rank_of(c) for c in session.calls] == ["0", "0", "5"]
    assert narrow_out[0].arcane_slices == (0,)
    for cached in (client.peek_quote("id-strike"), client.cached_quote("id-strike")):
        _assert_full_strike_quote(cached)
    assert _raw_for(db, "id-strike")["arcane"]["slices"] == [0, 5]


def test_prefetch_wide_slices_queued_while_narrow_prefetch_is_pending(make_client, db):
    """F3-B: a pending [0] prefetch must not swallow a later [0,5] prefetch."""
    started = threading.Event()
    release = threading.Event()

    def slow_r0(url, headers, timeout):
        started.set()
        assert release.wait(5.0)
        return FakeResponse(200, top_payload(sell=_strike_r0()))

    session = FakeSession(
        [
            slow_r0,
            FakeResponse(200, top_payload(sell=_strike_r0())),
            FakeResponse(200, top_payload(sell=_strike_r5())),
        ]
    )
    client = make_client(session, max_retries=0)
    first = second = 0
    wait_ok = False
    try:
        first = client.prefetch([{"id": "id-strike", "slug": "arcane_strike", "ranks": [0]}])
        assert started.wait(2.0), "the narrow prefetch never reached the slow HTTP call"
        second = client.prefetch([{"id": "id-strike", "slug": "arcane_strike", "ranks": [0, 5]}])
    finally:
        release.set()
        wait_ok = client.wait_prefetch(timeout=5.0)
        client.close()

    assert first == 1 and second == 1, "the [0,5] prefetch was swallowed by the queued [0] task"
    assert wait_ok is True
    assert [_rank_of(c) for c in session.calls] == ["0", "0", "5"]
    for cached in (client.peek_quote("id-strike"), client.cached_quote("id-strike")):
        _assert_full_strike_quote(cached)
    assert _raw_for(db, "id-strike")["arcane"]["slices"] == [0, 5]
