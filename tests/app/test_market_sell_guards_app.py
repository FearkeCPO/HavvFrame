"""Sales guards: the order bounds what «Продано» records; new listings reserve copies.

* ``SoldDialog`` cannot ask for more copies than the order holds (default 1);
* ``market_mark_sold`` rejects non-int / <= 0 / > order.quantity before any HTTP
  write or LedgerX credit (partial sales < order.quantity still work);
* ``_sellable_quantity`` subtracts all active sell orders (visible + hidden, never
  buy orders) and this session's in-flight / freshly created orders until the next
  ``/orders/my`` refresh confirms them; batch lines share that budget.
"""
from __future__ import annotations

import time

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot


def _app():
    return HavvFrameApp(AppConfig(), create_overlay=False)


def _prime_item(app):
    row = app.db.query_one(
        "SELECT id, game_ref FROM items "
        "WHERE is_prime = 1 AND game_ref IS NOT NULL AND game_ref != '' "
        "AND category IN ('prime_blueprint', 'prime_part') LIMIT 1"
    )
    assert row is not None
    return row


def _seed(app, ref: str, count: int = 5) -> None:
    """LedgerX read model with ``count`` stack copies of ``ref``."""
    app.config.inventory_mode = "ledgerx"
    app.ledger.clear()
    snap = InventorySnapshot()
    snap.stacks = {ref: count}
    app.ledger.apply_snapshot(snap, "seed")
    app._apply_inventory_view()


class _FakeAccount:
    """Minimal sell-order account for threaded controller paths."""

    def __init__(self, initial_orders: list[dict] | None = None, fail_after: int | None = None):
        self.orders = [dict(o) for o in (initial_orders or [])]
        self.created: list[dict] = []
        self.fail_after = fail_after

    def create_sell_order(self, item_id, platinum, quantity, *, visible=True, rank=None, per_trade=None):
        if self.fail_after is not None and len(self.created) >= self.fail_after:
            raise RuntimeError("order limit")
        order = {
            "id": f"new{len(self.created) + 1}",
            "itemId": item_id,
            "type": "sell",
            "platinum": int(platinum),
            "quantity": int(quantity),
            "visible": bool(visible),
        }
        self.created.append(dict(order))
        self.orders.append(dict(order))
        return dict(order)

    def my_orders(self):
        return [dict(o) for o in self.orders]


class _ReadOnlyAcc:
    """For market_mark_sold worker tests: fresh orders plus PATCH/DELETE journal."""

    def __init__(self, fresh: list[dict]) -> None:
        self.fresh = [dict(o) for o in fresh]
        self.called: list[tuple] = []

    def my_orders(self):
        return [dict(o) for o in self.fresh]

    def update_order(self, oid, **kw):
        self.called.append(("update", oid, kw))
        return {"id": oid, **kw}

    def delete_order(self, oid):
        self.called.append(("delete", oid))
        return {"id": oid}


# --------------------------------------------------------------------------- UI bounds
def test_sold_dialog_spin_is_bounded_by_order_quantity(qapp):
    from havvframe.ui.sold_dialog import SoldDialog

    calls: list[tuple] = []

    class _Ctrl:
        def market_mark_sold(self, order_id, qty=None):
            calls.append((order_id, qty))

    dlg = SoldDialog(_Ctrl(), {"id": "o1", "itemId": "i1", "quantity": 2, "platinum": 7})
    try:
        spin = dlg._qty_spin
        assert (spin.minimum(), spin.maximum(), spin.value()) == (1, 2, 1)
        spin.setValue(100)
        assert spin.value() == 2  # clamped to the order quantity, never 100
        spin.setValue(0)
        assert spin.value() == 1  # minimum 1: zero/negative sales cannot be submitted
        spin.setValue(2)
        dlg._btn_sold.click()
        assert calls == [("o1", 2)]
    finally:
        dlg.close()


def test_sold_dialog_single_copy_order_max_is_one(qapp):
    from havvframe.ui.sold_dialog import SoldDialog

    dlg = SoldDialog(object(), {"id": "o1", "quantity": 1, "platinum": 3})
    try:
        assert dlg._qty_spin.minimum() == 1 and dlg._qty_spin.maximum() == 1
    finally:
        dlg.close()


# --------------------------------------------------------------------------- mark sold validation
@pytest.mark.parametrize("bad_qty", [0, -1, 3, 100, 1.5, 2.0, True, "1"])
def test_market_mark_sold_rejects_quantities_outside_order(temp_data_dir, bad_qty):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 4)
        order = {"id": "s1", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 2, "visible": True}
        app._my_orders = [order]
        app._orders_fetched_at = int(time.time()) - 10
        work: list = []
        actions: list = []
        errors: list = []
        app._market_order_work = lambda action, fn, **kw: work.append((action, kw))
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))
        app.error.connect(errors.append)
        events_before = len(app.ledger.events(limit=50))

        app.market_mark_sold("s1", bad_qty)

        assert work == []  # rejected before DELETE/PATCH/POST or any ledger write
        assert not app._wf_sold_pending
        assert app.ledger.state()["stack"].get(ref) == 4
        assert app.ledger.plat_tx() == []
        assert len(app.ledger.events(limit=50)) == events_before
        assert actions and actions[-1][0] == "sold" and actions[-1][1] is False
        assert actions[-1][2]
        assert errors
    finally:
        app.shutdown()


def test_market_mark_sold_rejects_when_fresh_order_has_fewer_copies(temp_data_dir):
    """Stale cache says 5, fresh WFM says 2 → selling 4 must not DELETE/credit 4."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        order = {"id": "s1", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 5, "visible": True}
        app._my_orders = [order]
        app._orders_fetched_at = int(time.time()) - 10
        work: list = []
        app._market_order_work = lambda action, fn, **kw: work.append((action, fn, kw))
        app.refresh_my_orders = lambda quiet=False: None

        app.market_mark_sold("s1", 4)  # allowed by the cached order (5)
        assert work and work[-1][0] == "sold"
        acc = _ReadOnlyAcc([dict(order, quantity=2)])
        with pytest.raises(ValueError):
            work[-1][1](acc)
        assert acc.called == []  # no DELETE/PATCH after the fresh quantity check
        app._handle_account_result("order_err", {"action": "sold", "message": "fewer copies", "id": "s1"})
        assert not app._wf_sold_pending
        assert app.ledger.state()["stack"].get(ref) == 5
        assert app.ledger.plat_tx() == []
    finally:
        app.shutdown()


def test_partial_sale_below_order_quantity_still_records_only_sold(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        order = {"id": "p1", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 2, "visible": True}
        app._my_orders = [order]
        app._orders_fetched_at = int(time.time()) - 10
        work: list = []
        app._market_order_work = lambda action, fn, **kw: work.append((action, fn, kw))
        app.refresh_my_orders = lambda quiet=False: None

        app.market_mark_sold("p1", 1)  # partial: 1 of 2
        res = work[-1][1](_ReadOnlyAcc([order]))
        assert res == {"id": "p1", "mode": "partial", "remaining": 1}
        app._handle_account_result("order_ok", {"action": "sold", "order": res, "id": "p1"})
        assert app.ledger.state()["stack"].get(ref) == 4
        tx = app.ledger.plat_tx()
        assert len(tx) == 1 and tx[0]["delta"] == 7 and tx[0]["qty"] == 1
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- reservations
def test_sellable_quantity_subtracts_active_hidden_orders_and_ignores_buys(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        _seed(app, item["game_ref"], 5)
        app._my_orders = [
            {"id": "h", "itemId": item["id"], "type": "sell", "quantity": 1, "visible": False},
            {"id": "v", "itemId": item["id"], "type": "sell", "quantity": 2, "visible": True},
            {"id": "b", "itemId": item["id"], "type": "buy", "quantity": 4, "visible": True},
            {"id": "other", "itemId": "i-other", "type": "sell", "quantity": 4, "visible": True},
        ]
        assert app._sellable_quantity(item["id"]) == 2
        app._wf_sell_inflight[item["id"]] = 1
        assert app._sellable_quantity(item["id"]) == 1
        app._wf_sell_unreflected.append({"id": "new1", "item_id": item["id"], "quantity": 1})
        assert app._sellable_quantity(item["id"]) == 0
    finally:
        app.shutdown()


def test_create_clamps_to_remaining_and_reserves_until_refresh(
    temp_data_dir, wait_until, qapp
):
    app = _app()
    try:
        item = _prime_item(app)
        _seed(app, item["game_ref"], 5)
        active = {"id": "old", "itemId": item["id"], "type": "sell", "platinum": 8,
                  "quantity": 3, "visible": True}
        app._my_orders = [active]
        app._orders_fetched_at = int(time.time()) - 10
        fake = _FakeAccount(initial_orders=[active])
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None  # no refresh in this test
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        assert app._sellable_quantity(item["id"]) == 2  # 5 owned − 3 already listed
        app.market_create_sell_order(item["id"], 7, 5)
        assert wait_until(lambda: bool(actions), timeout=5.0)
        assert actions[-1][0] == "create" and actions[-1][1] is True
        assert [o["quantity"] for o in fake.created] == [2]  # clamped, not 5
        assert app._sellable_quantity(item["id"]) == 0  # success stays reserved without refresh

        # A second listing without a refresh cannot reuse the freshly listed copies.
        app.market_create_sell_order(item["id"], 7, 2)
        assert actions[-1][0] == "create" and actions[-1][1] is False
        assert len(fake.created) == 1  # no second POST
        assert app._sellable_quantity(item["id"]) == 0
        assert app.ledger.plat_tx() == []
        assert all(e["reason"] != "sale" for e in app.ledger.events(limit=20))

        # WFM list now contains the new order → the temporary reserve becomes a
        # regular active-order reservation (never double-counted).
        app._handle_account_result("orders", [active, fake.created[0]])
        assert app._wf_sell_unreflected == []
        assert {o["id"] for o in app._my_orders} == {"old", "new1"}
        assert app._sellable_quantity(item["id"]) == 0
    finally:
        app.shutdown()


def test_create_error_holds_reserve_until_post_error_refresh_and_never_retries_post(
    temp_data_dir, wait_until, qapp
):
    app = _app()
    try:
        item = _prime_item(app)
        _seed(app, item["game_ref"], 5)
        fake = _FakeAccount(fail_after=0)
        app.account = fake
        refreshes: list = []
        app.refresh_my_orders = lambda quiet=False: refreshes.append(quiet)
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        assert app._sellable_quantity(item["id"]) == 5
        app.market_create_sell_order(item["id"], 7, 5)
        assert wait_until(lambda: bool(actions), timeout=5.0)
        assert actions[-1][0] == "create" and actions[-1][1] is False
        assert refreshes == [True]  # read-only refresh after a create error, no POST retry
        assert app._wf_sell_inflight == {}
        assert len(app._wf_sell_uncertain) == 1  # the server may have created it
        assert app._sellable_quantity(item["id"]) == 0
        # Without the authoritative response another create must not POST.
        app.market_create_sell_order(item["id"], 7, 5)
        assert actions[-1][0] == "create" and actions[-1][1] is False
        assert len(fake.created) == 0
        assert refreshes == [True]
        # The refresh confirms there is no order -> the reserve is freed.
        app._handle_account_result("orders", [])
        assert app._wf_sell_uncertain == []
        assert app._sellable_quantity(item["id"]) == 5
        assert app.ledger.state()["stack"].get(item["game_ref"]) == 5
        assert app.ledger.plat_tx() == []
    finally:
        app.shutdown()


def test_create_timeout_after_server_create_keeps_reserve_and_blocks_duplicate_post(
    temp_data_dir, wait_until, qapp
):
    """POST created the order but the client lost the response (timeout)."""
    app = _app()
    try:
        item = _prime_item(app)
        _seed(app, item["game_ref"], 5)
        posted: list[dict] = []

        class _Account:
            def create_sell_order(self, item_id, platinum, quantity, **_kw):
                order = {"id": f"server{len(posted) + 1}", "itemId": item_id,
                         "type": "sell", "platinum": int(platinum),
                         "quantity": int(quantity), "visible": True}
                posted.append(order)
                raise TimeoutError("response lost after POST")

            def my_orders(self):
                return [dict(o) for o in posted]

        app.account = _Account()
        refreshes: list = []
        app.refresh_my_orders = lambda quiet=False: refreshes.append(quiet)
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        app.market_create_sell_order(item["id"], 7, 5)
        assert wait_until(lambda: bool(actions), timeout=5.0)
        assert actions[-1][0] == "create" and actions[-1][1] is False
        assert refreshes == [True]
        assert [o["quantity"] for o in posted] == [5]
        assert app._wf_sell_inflight == {}
        assert [r["quantity"] for r in app._wf_sell_uncertain] == [5]
        assert app._sellable_quantity(item["id"]) == 0
        # Before the refresh answers the copies stay reserved: no second POST.
        app.market_create_sell_order(item["id"], 7, 5)
        assert actions[-1][0] == "create" and actions[-1][1] is False
        assert len(posted) == 1
        # The post-error /orders/my lists the server-created order.
        app._handle_account_result("orders", [posted[0]])
        assert app._wf_sell_uncertain == []
        assert [o["id"] for o in app._my_orders] == ["server1"]
        assert app._sellable_quantity(item["id"]) == 0  # 5 owned − 5 active
        assert app.ledger.plat_tx() == []
    finally:
        app.shutdown()


def test_create_success_missing_from_refresh_releases_reserve_by_generation(
    temp_data_dir, wait_until, qapp
):
    """The order was sold/removed before the first refresh → id never appears."""
    app = _app()
    try:
        item = _prime_item(app)
        _seed(app, item["game_ref"], 5)
        fake = _FakeAccount()
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        app.market_create_sell_order(item["id"], 7, 2)
        assert wait_until(lambda: bool(actions), timeout=5.0)
        assert actions[-1][0] == "create" and actions[-1][1] is True
        assert len(app._wf_sell_unreflected) == 1
        assert app._sellable_quantity(item["id"]) == 3
        gen = app._wf_sell_unreflected[0]["gen"]
        # An older in-flight response (requested before the create settled) cannot
        # release the reservation even though the id is absent from its list.
        app._handle_account_result("orders", {"seq": gen, "orders": []})
        assert len(app._wf_sell_unreflected) == 1
        assert app._sellable_quantity(item["id"]) == 3
        # A fresh /orders/my requested AFTER the create is authoritative; the order
        # is absent (sold/removed early) -> drop the reservation, never leak it.
        app._handle_account_result("orders", {"seq": gen + 1, "orders": []})
        assert app._wf_sell_unreflected == []
        assert app._sellable_quantity(item["id"]) == 5
    finally:
        app.shutdown()


def test_create_without_id_keeps_reserve_until_post_create_refresh(
    temp_data_dir, wait_until, qapp
):
    app = _app()
    try:
        item = _prime_item(app)
        _seed(app, item["game_ref"], 5)

        class _NoIdAccount(_FakeAccount):
            def create_sell_order(self, item_id, platinum, quantity, **_kw):
                super().create_sell_order(item_id, platinum, quantity)
                return {}  # POST succeeded, response carries no order id

        fake = _NoIdAccount()
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        app.market_create_sell_order(item["id"], 7, 2)
        assert wait_until(lambda: bool(actions), timeout=5.0)
        assert actions[-1][0] == "create" and actions[-1][1] is True
        assert app._wf_sell_unreflected and app._wf_sell_unreflected[0]["id"] == ""
        assert app._sellable_quantity(item["id"]) == 3
        # Any refresh older than the create cannot drop the id-less reservation.
        app._handle_account_result("orders", {"seq": 0, "orders": []})
        assert len(app._wf_sell_unreflected) == 1
        assert app._sellable_quantity(item["id"]) == 3
        # Only the authoritative post-create list releases it; the server order is
        # then counted from _my_orders, so the result is not over-capped either.
        app._handle_account_result("orders", {"seq": 1, "orders": [fake.created[0]]})
        assert app._wf_sell_unreflected == []
        assert app._sellable_quantity(item["id"]) == 3
    finally:
        app.shutdown()


def test_confirmed_create_is_not_subtracted_twice(temp_data_dir, wait_until, qapp):
    app = _app()
    try:
        item = _prime_item(app)
        _seed(app, item["game_ref"], 5)
        fake = _FakeAccount()
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        app.market_create_sell_order(item["id"], 7, 2)
        assert wait_until(lambda: bool(actions), timeout=5.0)
        assert app._sellable_quantity(item["id"]) == 3  # owned 5 − 2 reserved
        app._handle_account_result("orders", [fake.created[0]])
        assert app._wf_sell_unreflected == []
        assert app._sellable_quantity(item["id"]) == 3  # not 1: active order counted once
        app.market_create_sell_order(item["id"], 7, 5)  # only the remaining 3 may be posted
        assert wait_until(lambda: len(fake.created) == 2, timeout=5.0)
        assert [o["quantity"] for o in fake.created] == [2, 3]
    finally:
        app.shutdown()


def test_out_of_order_orders_response_is_ignored_after_newer_applied(
    temp_data_dir, wait_until, qapp
):
    """A slow poll started before create must not overwrite the newer answer."""
    app = _app()
    try:
        item = _prime_item(app)
        _seed(app, item["game_ref"], 5)
        fake = _FakeAccount()
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        app._wf_sell_seq = 1  # slow poll seq=1 is already in flight
        app.market_create_sell_order(item["id"], 7, 2)
        assert wait_until(lambda: bool(actions), timeout=5.0)
        assert actions[-1][0] == "create" and actions[-1][1] is True
        created = fake.created[0]
        assert app._sellable_quantity(item["id"]) == 3

        # Fast refresh seq=2 (requested after create) arrives first with the order.
        app._handle_account_result("orders", {"seq": 2, "orders": [created]})
        assert app._wf_orders_applied_seq == 2
        assert [o["id"] for o in app._my_orders] == [created["id"]]
        assert app._wf_sell_unreflected == []
        assert app._sellable_quantity(item["id"]) == 3
        fetched = app._orders_fetched_at
        events_before = len(app.ledger.events(limit=50))

        # The late seq=1 poll has no n1: ignored entirely (no [] overwrite, no sale).
        app._handle_account_result("orders", {"seq": 1, "orders": []})
        assert app._wf_orders_applied_seq == 2
        assert [o["id"] for o in app._my_orders] == [created["id"]]
        assert app._orders_fetched_at == fetched
        assert len(app.ledger.events(limit=50)) == events_before
        assert app.ledger.plat_tx() == []
        assert app.ledger.state()["stack"].get(item["game_ref"]) == 5
        assert app._sellable_quantity(item["id"]) == 3  # still listed once

        # Legacy response without seq still applies and advances the applied seq.
        app._handle_account_result("orders", [created])
        assert [o["id"] for o in app._my_orders] == [created["id"]]
        assert app._wf_orders_applied_seq > 2
        assert app.ledger.plat_tx() == []
        assert app._sellable_quantity(item["id"]) == 3
    finally:
        app.shutdown()


def test_batch_lines_share_copies_and_failed_line_releases_reserve(
    temp_data_dir, wait_until, qapp
):
    app = _app()
    try:
        item = _prime_item(app)
        _seed(app, item["game_ref"], 5)
        fake = _FakeAccount(fail_after=1)  # first POST ok, second raised by WFM
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        done: list = []
        app.batch_sell_done.connect(done.append)

        app.market_batch_sell(
            [
                {"item_id": item["id"], "name": "A", "platinum": 7, "quantity": 4},
                {"item_id": item["id"], "name": "B", "platinum": 7, "quantity": 4},
            ]
        )
        assert wait_until(lambda: bool(done), timeout=8.0)
        results = done[0]
        # 5 copies total: the first line gets 4, the second only the remaining 1.
        assert [r["quantity"] for r in results] == [4, 1]
        assert [r["ok"] for r in results] == [True, False]
        assert [o["quantity"] for o in fake.created] == [4]
        assert app._wf_sell_inflight == {}  # both lines settled
        assert len(app._wf_sell_unreflected) == 1
        assert len(app._wf_sell_uncertain) == 1  # failed POST may still have created
        assert app._sellable_quantity(item["id"]) == 0
        # Authoritative refresh: successful order counted once, failed uncertainty freed.
        app._handle_account_result("orders", [fake.created[0]])
        assert app._wf_sell_unreflected == [] and app._wf_sell_uncertain == []
        assert app._sellable_quantity(item["id"]) == 1
        assert all(e["reason"] != "sale" for e in app.ledger.events(limit=20))
    finally:
        app.shutdown()


def test_batch_starts_from_copies_left_by_active_sell_order(
    temp_data_dir, wait_until, qapp
):
    app = _app()
    try:
        item = _prime_item(app)
        _seed(app, item["game_ref"], 5)
        active = {"id": "old", "itemId": item["id"], "type": "sell", "platinum": 8,
                  "quantity": 3, "visible": False}  # hidden orders reserve too
        app._my_orders = [active]
        app._orders_fetched_at = int(time.time()) - 10
        fake = _FakeAccount(initial_orders=[active])
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        done: list = []
        app.batch_sell_done.connect(done.append)

        app.market_batch_sell(
            [
                {"item_id": item["id"], "name": "A", "platinum": 7, "quantity": 4},
                {"item_id": item["id"], "name": "B", "platinum": 7, "quantity": 4},
            ]
        )
        assert wait_until(lambda: bool(done), timeout=8.0)
        results = done[0]
        assert [r["ok"] for r in results] == [True, False]
        assert [r["quantity"] for r in results] == [2, 0]
        assert [o["quantity"] for o in fake.created] == [2]  # only 5 − 3 free copies
        assert "недостаточно" in results[1]["message"]
        assert app._sellable_quantity(item["id"]) == 0
    finally:
        app.shutdown()
