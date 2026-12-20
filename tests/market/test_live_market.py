"""Live Warframe.Market checks (opt-in; skipped unless HAVVFRAME_LIVE_MARKET=1).

Run:  $env:HAVVFRAME_LIVE_MARKET = "1"; .venv\\Scripts\\python.exe -m pytest tests/market/test_live_market.py -q -s

Hits the real public API for the three reward items used in the 2026-12-20
price probe (research/data/price_probe_results.json: 2.0 / 1.0 / 2.0 platinum
per item, Crossplay: false). Prices are live and may have changed; the test
asserts that a valid cheapest-online quote is returned and prints the delta to
the research baseline. Never installs anything, never touches the game.
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from conftest import create_old_db

from havvframe.market.client import MarketClient

pytestmark = pytest.mark.skipif(
    os.environ.get("HAVVFRAME_LIVE_MARKET") != "1",
    reason="live Market check is opt-in: set HAVVFRAME_LIVE_MARKET=1",
)

REPO = Path(__file__).resolve().parents[2]
BASELINE = REPO / "research" / "data" / "price_probe_results.json"

SLUGS = {
    "gyre_prime_systems_blueprint": "id-gyre",
    "bronco_prime_receiver": "id-bronco",
    "lex_prime_blueprint": "id-lex",
}


def _baseline() -> dict[str, float]:
    try:
        data = json.loads(BASELINE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, float] = {}
    for slug, rec in (data.get("items") or {}).items():
        cp0 = rec.get("cp0") or {}
        if cp0.get("top_min_unit") is not None:
            out[slug] = float(cp0["top_min_unit"])
    return out


def test_live_three_reward_items_match_probe(tmp_path):
    db = sqlite3.connect(str(create_old_db(tmp_path / "live.sqlite")), check_same_thread=False)
    catalog = {
        "get_item": lambda item_id: next(
            ({"id": iid, "slug": slug} for slug, iid in SLUGS.items() if iid == item_id), None
        ),
        "get_item_by_slug": lambda slug: {"id": SLUGS[slug], "slug": slug} if slug in SLUGS else None,
    }
    client = MarketClient(db, catalog, crossplay=False, ttl=45, rate_limit_rps=3.0)
    baseline = _baseline()
    try:
        seen = []
        for slug, item_id in SLUGS.items():
            quote = client.get_quote({"id": item_id, "slug": slug})
            print(f"LIVE {slug}: available={quote.available} platinum={quote.platinum} "
                  f"per_trade={quote.per_trade} unit={quote.unit_price} status={quote.seller_status} "
                  f"qty={quote.quantity} stale={quote.stale} error={quote.error} "
                  f"baseline={baseline.get(slug)}")
            assert quote.error is None, quote.error
            assert quote.available is True, f"no online sellers for {slug}"
            assert quote.platinum and quote.platinum > 0
            assert quote.unit_price and quote.unit_price > 0
            assert quote.seller_status in ("ingame", "online")
            assert quote.stale is False
            assert quote.fetched_at is not None
            if slug in baseline:
                base = baseline[slug]
                # Live price can move; require it to stay in a sane neighbourhood of the probe.
                assert base / 3.0 <= quote.unit_price <= base * 3.0 + 5.0, (slug, quote.unit_price, base)
            seen.append(quote)
        # Second call within TTL is served from cache (no extra HTTP).
        again = client.get_quote({"id": "id-gyre", "slug": "gyre_prime_systems_blueprint"})
        assert again.platinum == seen[0].platinum and again.fetched_at == seen[0].fetched_at
        # caches_quote works from memory.
        assert client.cached_quote("id-gyre") is not None
        # price_cache was migrated and populated for all three items.
        rows = db.execute("SELECT COUNT(*) FROM price_cache").fetchone()[0]
        assert rows == 3, rows
    finally:
        client.close()
        db.close()
