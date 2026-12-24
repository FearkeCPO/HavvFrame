"""«Обновить цены» on the inventory page: whole-inventory Warframe.Market refresh.

Only AlecaFrame mode offers it; LedgerX keeps «Обновить инвентарь» / «Мои ордера»
unchanged.  The click only queues descriptors on the existing market worker — the
page timer paints arriving quotes, so no network call is made in these tests.
"""
from __future__ import annotations

import threading
import time
from typing import Any

import pytest


class _Market:
    """Recording prefetch double that coalesces already-queued ids like the client."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[dict[str, Any]], bool]] = []
        self._queued: set[str] = set()

    def prefetch(self, items: Any, force: bool = False) -> int:
        copied = [dict(it) for it in items]
        self.calls.append((copied, bool(force)))
        ids = {str(it.get("id")) for it in copied}
        new = ids - self._queued
        self._queued |= ids
        return len(new)


def _rows_by_tab() -> dict[str, list[dict[str, Any]]]:
    return {
        "prime": [
            {"id": "p1", "slug": "prime_one", "ru_name": "Прайм 1", "count": 3},
            {"id": "p1", "slug": "prime_one", "ru_name": "Прайм 1", "count": 1},
            {"id": "prime-no-slug", "slug": None, "ru_name": "Без ссылки", "count": 1},
            {"id": None, "slug": "no_id_slug", "ru_name": "Без id", "count": 1},
        ],
        "mods": [
            {"id": "p1", "slug": "prime_one", "ru_name": "Прайм 1", "count": 1},
            {"id": "m1", "slug": "mod_one", "ru_name": "Мод 1", "rank": 3,
             "ranks_known": True, "count": 2},
            {"id": "m-unknown", "slug": "mod_unknown", "ru_name": "Мод без ранга",
             "rank": None, "ranks_known": False, "count": 1},
            {"id": "m-no-slug", "slug": "", "ru_name": "Мод без ссылки", "count": 1},
        ],
        "arcanes": [
            {"id": "a1", "slug": "arcane_strike", "ru_name": "Мистический Удар",
             "rank": 5, "ranks": {0: 1, 5: 2}, "max_rank": 5, "count": 3},
            {"id": "a-unknown", "slug": "arcane_unknown", "ru_name": "Мистик без ранга",
             "rank": None, "ranks_known": False, "count": 1},
        ],
        "items": [
            {"id": "i1", "slug": "item_one", "ru_name": "Предмет 1", "count": 4},
            {"id": "a1", "slug": "arcane_strike", "ru_name": "Мистический Удар", "count": 1},
        ],
    }


@pytest.fixture
def inventory(qapp, fake_controller, monkeypatch):
    from havvframe.ui.pages_inventory import InventoryPage

    ctrl = fake_controller
    ctrl.db = object()
    rows = _rows_by_tab()
    asked: list[tuple[str, str]] = []
    fail_tabs: set[str] = set()

    def fake_rows(_db: Any, tab: str, *, mode: str = "alecaframe") -> list[dict[str, Any]]:
        asked.append((tab, mode))
        if tab in fail_tabs:
            raise RuntimeError(f"broken inventory tab: {tab}")
        return [dict(r) for r in rows.get(tab, [])]

    monkeypatch.setattr("havvframe.ui.pages_inventory.inventory_rows", fake_rows)
    page = InventoryPage(ctrl)
    page._timer.stop()
    # Installed after construction: reload()'s own page prefetch must not count as
    # the button's forced request or pre-fill its coalescing set.
    market = _Market()
    ctrl.market = market
    notes: list[str] = []
    ctrl.notice.connect(notes.append)
    try:
        yield page, ctrl, market, rows, asked, notes, fail_tabs
    finally:
        try:
            page._timer.stop()
            page.hide()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


def _forced(market: _Market) -> list[tuple[list[dict[str, Any]], bool]]:
    return [call for call in market.calls if call[1]]


def test_price_refresh_button_is_visible_only_in_alecaframe(inventory):
    from havvframe.ui import theme

    page, ctrl, market, _rows, _asked, notes, _fail = inventory
    assert page._btn_refresh_prices.text() == "Обновить цены"
    assert page._btn_refresh_prices.isHidden() is False
    assert "Warframe.Market" in page._btn_refresh_prices.toolTip()
    assert "все вкладки" in page._btn_refresh_prices.toolTip()
    # The old buttons keep their labels and stay available in both modes.
    assert page._btn_refresh.text() == theme.caps("Обновить инвентарь")
    assert page._btn_refresh.text().casefold() == "обновить инвентарь"
    assert page._btn_my_orders.text() == "Мои ордера"
    assert page._btn_refresh.isHidden() is False
    assert page._btn_my_orders.isHidden() is False

    ctrl.config.inventory_mode = "ledgerx"
    page.reload()
    assert page._btn_refresh_prices.isHidden() is True
    assert page._btn_refresh.isHidden() is False
    assert page._btn_my_orders.isHidden() is False
    # A (programmatic) click in LedgerX queues nothing and leaves refresh_inventory alone.
    market.calls.clear()
    page._btn_refresh_prices.click()
    assert _forced(market) == []
    assert notes == []
    page._btn_refresh.click()
    assert ("refresh_inventory",) in ctrl.calls

    ctrl.config.inventory_mode = "alecaframe"
    page.reload()
    assert page._btn_refresh_prices.isHidden() is False
    assert page._btn_refresh.isHidden() is False
    assert page._btn_my_orders.isHidden() is False


def test_price_refresh_queues_every_tab_with_force_and_dedupes(inventory):
    page, _ctrl, market, _rows, asked, notes, _fail = inventory
    # Current view is a narrow slice of one tab; the button must ignore it.
    page._tab = "prime"
    page._query = "ничего-не-найдётся"
    page._only_sellable = True
    page._shown_count = 1
    asked.clear()
    market.calls.clear()

    page._btn_refresh_prices.click()

    forced = _forced(market)
    assert len(forced) == 1
    items, force = forced[0]
    assert force is True
    assert [str(t) for t, _mode in asked] == ["prime", "mods", "arcanes", "items"]
    assert all(mode == "alecaframe" for _t, mode in asked)
    # Unique valid items from ALL tabs, in tab order; no ids/slugs duplicates,
    # no no-id/no-slug rows, no unknown-rank rows, and no per-rank "ranks".
    assert items == [
        {"id": "p1", "slug": "prime_one"},
        {"id": "m1", "slug": "mod_one"},
        {"id": "a1", "slug": "arcane_strike"},
        {"id": "i1", "slug": "item_one"},
    ]
    assert all("ranks" not in it for it in items)
    assert page._btn_refresh_prices.isEnabled() is True
    assert len(notes) == 1
    assert "Warframe.Market" in notes[0] and "4" in notes[0]

    # Repeated click: the handler delegates coalescing to MarketClient.prefetch,
    # which reports 0 for ids already queued/in flight — no duplicate descriptors.
    page._btn_refresh_prices.click()
    forced = _forced(market)
    assert len(forced) == 2
    assert forced[1][0] == forced[0][0]
    assert forced[1][1] is True
    assert len({str(it["id"]) for it in forced[1][0]}) == 4
    assert "уже выполняется" in notes[-1]


def test_price_refresh_without_items_only_notifies(inventory):
    page, _ctrl, market, rows, _asked, notes, _fail = inventory
    rows.clear()
    page.reload()
    market.calls.clear()
    notes.clear()

    page._btn_refresh_prices.click()

    assert _forced(market) == []
    assert market.calls == []
    assert len(notes) == 1
    assert "Warframe.Market" in notes[0] and "нет предметов" in notes[0]
    assert page._btn_refresh_prices.isHidden() is False
    assert page._btn_refresh_prices.isEnabled() is True


def test_price_refresh_partial_tab_failure_warns_and_queues_the_rest(inventory):
    page, _ctrl, market, _rows, _asked, notes, fail_tabs = inventory
    fail_tabs.add("mods")
    market.calls.clear()
    notes.clear()

    page._btn_refresh_prices.click()

    forced = _forced(market)
    assert len(forced) == 1
    items, force = forced[0]
    assert force is True
    assert [str(it["id"]) for it in items] == ["p1", "a1", "i1"]
    assert len(notes) == 1
    assert "Моды" in notes[0]
    assert "не удалось" in notes[0].casefold()
    assert "обновляю цены" in notes[0]
    assert page._btn_refresh_prices.isEnabled() is True


def test_price_refresh_all_tabs_failed_reports_error_and_queues_nothing(inventory):
    page, _ctrl, market, _rows, _asked, notes, fail_tabs = inventory
    fail_tabs.update({"prime", "mods", "arcanes", "items"})
    market.calls.clear()
    notes.clear()

    page._btn_refresh_prices.click()

    assert market.calls == []
    assert len(notes) == 1
    assert "не удалось" in notes[0].casefold()
    for title in ("Прайм хлам", "Моды", "Мистификаторы", "Предметы"):
        assert title in notes[0]
    assert "нет предметов" not in notes[0]
    assert page._btn_refresh_prices.isEnabled() is True
    assert page._price_refresh_active is False


def test_price_refresh_partial_failure_without_items_is_not_reported_as_empty(
    inventory,
):
    page, _ctrl, market, rows, _asked, notes, fail_tabs = inventory
    rows.clear()
    fail_tabs.add("mods")
    market.calls.clear()
    notes.clear()

    page._btn_refresh_prices.click()

    assert market.calls == []
    assert len(notes) == 1
    assert "не удалось" in notes[0].casefold()
    assert "Моды" in notes[0]
    assert "нет предметов" not in notes[0]


def test_price_refresh_guard_blocks_requeue_until_partial_then_all_complete(
    inventory, qapp
):
    """Real MarketClient lifecycle: one item done, one still in flight.

    The old prefetch-level coalescing only knew queued/in-flight slices, so a
    second click re-queued the already completed first item.  The page guard
    keeps the button disabled (and ignores the handler) until the whole market
    prefetch queue has drained, and enables it again afterwards.
    """
    from havvframe.market.client import MarketClient

    page, ctrl, _market, rows, _asked, notes, _fail = inventory
    rows.clear()
    rows["prime"] = [
        {"id": "id-glow", "slug": "glow_slug", "ru_name": "Glow", "count": 1},
        {"id": "id-lens", "slug": "lens_slug", "ru_name": "Lens", "count": 1},
    ]
    page._tab = "prime"

    started_second = threading.Event()
    release_second = threading.Event()
    calls: list[str] = []
    lock = threading.Lock()

    class _Response:
        status_code = 200
        headers: dict[str, str] = {}

        def __init__(self, price: int) -> None:
            self._price = price

        def json(self) -> dict[str, Any]:
            return {
                "apiVersion": "0.25.0",
                "data": {
                    "sell": [
                        {
                            "platinum": self._price,
                            "perTrade": 1,
                            "quantity": 2,
                            "user": {
                                "status": "ingame",
                                "platform": "pc",
                                "ingameName": "Seller",
                            },
                        }
                    ],
                    "buy": [],
                },
                "error": None,
            }

    class _Session:
        def get(self, url: str, headers: Any = None, timeout: Any = None) -> Any:
            with lock:
                calls.append(url)
            if "glow_slug" in url:
                return _Response(13)
            if "lens_slug" in url:
                started_second.set()
                if not release_second.wait(5.0):
                    raise AssertionError("test did not release the second request")
                return _Response(17)
            raise AssertionError(f"unexpected HTTP call: {url}")

    client = MarketClient(
        None,
        None,
        session=_Session(),
        rate_limit_rps=1000.0,
        max_retries=0,
        backoff_base=0.0,
        prefetch_workers=1,
    )
    ctrl.market = client
    notes.clear()
    try:
        page._btn_refresh_prices.click()
        assert started_second.wait(3.0), "the second forced request never started"
        # First item finished (new quote cached); the second one is in flight.
        done = client.peek_quote("id-glow")
        assert done is not None and done.platinum == 13
        assert page._price_refresh_active is True
        assert page._btn_refresh_prices.isEnabled() is False
        with lock:
            assert len(calls) == 2

        notes.clear()
        page._on_refresh_prices()  # direct call / queued click while the guard is on
        assert notes and "уже выполняется" in notes[-1]
        with lock:
            assert len(calls) == 2  # id-glow was NOT requested again
        page._btn_refresh_prices.click()  # disabled button: ignored by Qt
        with lock:
            assert len(calls) == 2

        release_second.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not page._btn_refresh_prices.isEnabled():
            qapp.processEvents()
            time.sleep(0.01)
        qapp.processEvents()
        assert page._btn_refresh_prices.isEnabled() is True
        assert page._price_refresh_active is False
        assert page._price_refresh_timer.isActive() is False
        with lock:
            assert len(calls) == 2
        second = client.peek_quote("id-lens")
        assert second is not None and second.platinum == 17
    finally:
        release_second.set()
        client.close()
