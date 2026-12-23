"""Stage 6: persistent WFM last-seen orders + explicit pending sale confirmation.

No live network: every account is a fake, or the controller handler is fed a
synthetic full /orders/my list.  All DBs live in ``temp_data_dir``.
"""
from __future__ import annotations

import time

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot
from havvframe.market.account import MarketAccountError

ACCOUNT = {"id": "acct-1", "ingame_name": "Tenno"}


def _app() -> HavvFrameApp:
    return HavvFrameApp(AppConfig(), create_overlay=False)


def _prime_item(app):
    row = app.db.query_one(
        "SELECT id, ru_name, game_ref FROM items "
        "WHERE is_prime = 1 AND game_ref IS NOT NULL AND game_ref != '' "
        "AND category IN ('prime_blueprint', 'prime_part') LIMIT 1"
    )
    assert row is not None
    return row


def _seed(app, ref: str, qty: int = 5, *, platinum: int | None = None) -> None:
    app.ledger.clear()
    snap = InventorySnapshot()
    snap.stacks = {ref: qty}
    if platinum is not None:
        snap.platinum = int(platinum)
    app.ledger.apply_snapshot(snap, "seed")


def _order(app, *, oid: str = "o1", qty: int = 2, platinum: int = 7, **extra) -> dict:
    item = _prime_item(app)
    order = {
        "id": oid,
        "itemId": item["id"],
        "type": "sell",
        "platinum": int(platinum),
        "quantity": int(qty),
        "visible": True,
    }
    order.update(extra)
    return order


def _seed_baseline(app, order: dict | list[dict]) -> None:
    app._account_user = dict(ACCOUNT)
    orders = order if isinstance(order, list) else [order]
    app._handle_account_result("orders", orders)
    assert app.market_pending_sales() == []


def _observed(app, orders: list[dict], *, seq: int | None = None, account=None) -> None:
    payload: dict = {"orders": orders}
    if seq is not None:
        payload["seq"] = int(seq)
    if account is not None:
        payload["account"] = account
    app._handle_account_result("orders", payload)


def _pending(app) -> list[dict]:
    return app.market_pending_sales()


def _pending_rows(app, account: str = ACCOUNT["id"]) -> list[dict]:
    return app.db.query(
        "SELECT * FROM wf_sale_observations WHERE account=? AND state='pending' ORDER BY id",
        (account,),
    )


def _baseline(app, oid: str, account: str = ACCOUNT["id"]) -> int:
    row = app.db.query_one(
        "SELECT baseline_qty FROM wf_orders_seen WHERE account=? AND order_id=?",
        (account, oid),
    )
    assert row is not None
    return int(row["baseline_qty"])


def _no_ledger_change(app, ref: str, qty: int) -> None:
    assert app.ledger.state()["stack"].get(ref) == qty
    assert app.ledger.plat_tx() == []
    assert [e for e in app.ledger.events(limit=50) if e["reason"] == "sale"] == []


# --------------------------------------------------------------------------- seed / restart
def test_first_valid_list_is_seed_only_and_persists_baseline(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        order = _order(app, qty=2)
        app._account_user = dict(ACCOUNT)
        app._handle_account_result("orders", [order])
        assert _pending(app) == []
        _no_ledger_change(app, ref, 5)
        assert _baseline(app, "o1") == 2
        # Repeating the same first-like list neither creates observations nor sales.
        app._handle_account_result("orders", [order])
        assert _pending(app) == []
        _no_ledger_change(app, ref, 5)
        # Tables live in the main DB, outside ledger_*: ledger.clear() keeps them.
        tables = {
            r["name"] for r in app.db.query("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"wf_orders_seen", "wf_sale_observations", "wf_sale_applied"} <= tables
        app.ledger.clear()
        assert _baseline(app, "o1") == 2
        app._handle_account_result("orders", [])
        assert len(_pending(app)) == 1  # observations survived ledger.clear()
    finally:
        app.shutdown()


def test_restart_detects_disappearance_as_pending_without_ledger_changes(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5, platinum=100)
        app.set_platinum_goals(day=10)
        _seed_baseline(app, _order(app, qty=2, platinum=7))
    finally:
        app.shutdown()

    app2 = _app()
    try:
        app2._account_user = dict(ACCOUNT)
        state0 = app2.ledger.state()
        wallet0 = app2.ledger.wallet_state()
        balance0 = app2.ledger.platinum_report()["balance_now"]
        app2.set_platinum_goals(day=10)
        assert balance0 == 100 and wallet0["pending"] == []
        app2._handle_account_result("orders", [])  # app was closed while the order vanished
        pend = _pending(app2)
        assert len(pend) == 1
        assert pend[0]["order_id"] == "o1" and pend[0]["delta_qty"] == 2
        assert pend[0]["reason"] == "disappeared" and pend[0]["reason_text"] == "ордер исчез"
        assert pend[0]["total"] == 14 and pend[0]["name"]
        assert app2.ledger.state() == state0
        assert app2.ledger.wallet_state() == wallet0
        assert app2.ledger.platinum_report()["balance_now"] == balance0
        assert app2.ledger.plat_tx() == []
        assert app2.ledger.platinum_report()["today"]["earned"] == 0
        assert app2.config.platinum_goal_day == 10
    finally:
        app2.shutdown()

    # Pending survives another restart (stored in app.db) and is still not a sale.
    app3 = _app()
    try:
        app3._account_user = dict(ACCOUNT)
        pend = _pending(app3)
        assert len(pend) == 1 and pend[0]["delta_qty"] == 2
        _no_ledger_change(app3, ref, 5)
    finally:
        app3.shutdown()


# --------------------------------------------------------------------------- confirm / reject
def test_confirm_applies_sale_exactly_once_and_double_confirm_is_noop(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5, platinum=100)
        _seed_baseline(app, _order(app, qty=2, platinum=7))
        app._handle_account_result("orders", [])
        pend = _pending(app)
        assert len(pend) == 1
        obs_id = pend[0]["id"]
        assert app.market_confirm_wf_sale(obs_id) is True
        assert app.ledger.state()["stack"].get(ref) == 3
        ev = app.ledger.events(limit=5)
        assert ev[0]["reason"] == "sale" and ev[0]["delta"] == -2
        tx = app.ledger.plat_tx()
        assert len(tx) == 1 and tx[0]["delta"] == 14 and tx[0]["qty"] == 2
        assert app.ledger.platinum_report()["balance_now"] == 114
        assert _pending(app) == []
        row = app.db.query_one("SELECT * FROM wf_sale_observations WHERE id=?", (obs_id,))
        assert row["state"] == "applied" and row["confirmed_qty"] == 2
        assert row["confirmed_at"] and row["sale_key"]
        applied = app.db.query("SELECT * FROM wf_sale_applied")
        assert len(applied) == 1 and applied[0]["qty"] == 2 and applied[0]["total"] == 14
        assert _baseline(app, "o1") == 0
        # Double click: no second ledger entry / platinum / wallet delta.
        assert app.market_confirm_wf_sale(obs_id) is False
        assert len(app.ledger.plat_tx()) == 1
        assert app.ledger.state()["stack"].get(ref) == 3
        assert app.ledger.platinum_report()["balance_now"] == 114
        assert len(app.db.query("SELECT * FROM wf_sale_applied")) == 1
        # Following polls do not recreate the sale.
        app._handle_account_result("orders", [])
        assert _pending(app) == []
        assert len(app.ledger.plat_tx()) == 1
    finally:
        app.shutdown()


def test_partial_confirm_leaves_confirmable_remainder(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 10)
        _seed_baseline(app, _order(app, qty=5, platinum=4))
        app._handle_account_result(
            "orders", [_order(app, qty=3, platinum=4)]
        )
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["delta_qty"] == 2
        obs_id = pend[0]["id"]
        # Invalid quantities never apply anything.
        for bad in (0, -1, 3, 100, True, "1", 1.5):
            assert app.market_confirm_wf_sale(obs_id, bad) is False
        assert _pending(app) and len(app.ledger.plat_tx()) == 0
        assert app.market_confirm_wf_sale(obs_id, 1) is True
        assert app.ledger.state()["stack"].get(ref) == 9
        assert app.ledger.plat_tx()[0]["delta"] == 4
        # The unexplained remainder is a new pending observation of the same order.
        rest = _pending(app)
        assert len(rest) == 1 and rest[0]["order_id"] == "o1"
        assert rest[0]["delta_qty"] == 1 and rest[0]["id"] != obs_id
        assert rest[0]["baseline_qty"] == 4 and rest[0]["observed_qty"] == 3
        # The claimed observation cannot be confirmed again; the remainder can.
        assert app.market_confirm_wf_sale(obs_id) is False
        assert app.market_confirm_wf_sale(rest[0]["id"]) is True
        assert app.ledger.state()["stack"].get(ref) == 8
        assert [t["delta"] for t in app.ledger.plat_tx()] == [4, 4]
        assert _pending(app) == []
        assert _baseline(app, "o1") == 3
    finally:
        app.shutdown()


def test_reject_changes_nothing_and_resets_baseline_to_observed(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5, platinum=100)
        _seed_baseline(app, _order(app, qty=5, platinum=7))
        app._handle_account_result("orders", [_order(app, qty=3, platinum=7)])
        obs_id = _pending(app)[0]["id"]
        state0 = app.ledger.state()
        assert app.market_reject_wf_sale(obs_id) is True
        assert app.ledger.state() == state0
        assert app.ledger.plat_tx() == []
        assert _pending(app) == []
        row = app.db.query_one("SELECT * FROM wf_sale_observations WHERE id=?", (obs_id,))
        assert row["state"] == "rejected" and row["confirmed_qty"] == 0
        assert _baseline(app, "o1") == 3
        # repeat reject / confirm of the rejected id are no-ops
        assert app.market_reject_wf_sale(obs_id) is False
        assert app.market_confirm_wf_sale(obs_id) is False
        app._handle_account_result("orders", [_order(app, qty=3, platinum=7)])
        assert _pending(app) == []
        # A later decrease is measured from the rejected baseline (3 → 2).
        app._handle_account_result("orders", [_order(app, qty=2, platinum=7)])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["delta_qty"] == 1
    finally:
        app.shutdown()


def test_quantity_return_and_further_changes_update_one_pending(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        _seed_baseline(app, _order(app, qty=5, platinum=7))
        app._handle_account_result("orders", [_order(app, qty=3, platinum=7)])
        first = _pending(app)
        assert len(first) == 1 and first[0]["delta_qty"] == 2
        first_id = first[0]["id"]
        # Partial rebound while still below baseline: same pending id, delta shrinks.
        app._handle_account_result("orders", [_order(app, qty=4, platinum=7)])
        updated = _pending(app)
        assert len(updated) == 1 and updated[0]["id"] == first_id
        assert updated[0]["delta_qty"] == 1 and updated[0]["observed_qty"] == 4
        assert updated[0]["last_checked"] >= first[0]["first_detected"]
        # Drop again: same pending row, delta grows.
        app._handle_account_result("orders", [_order(app, qty=2, platinum=7)])
        updated = _pending(app)
        assert len(updated) == 1 and updated[0]["id"] == first_id
        assert updated[0]["delta_qty"] == 3
        # Quantity back at baseline: obsolete, no ledger changes, no new pending.
        app._handle_account_result("orders", [_order(app, qty=5, platinum=7)])
        assert _pending(app) == []
        row = app.db.query_one("SELECT state FROM wf_sale_observations WHERE id=?", (first_id,))
        assert row["state"] == "obsolete"
        assert _baseline(app, "o1") == 5
        _no_ledger_change(app, ref, 5)
        assert len(_pending_rows(app)) == 0
    finally:
        app.shutdown()


def test_visible_price_updatedat_and_increase_are_not_sales(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        base = _order(app, qty=2, platinum=7, createdAt="2026-01-01", updatedAt="2026-01-02")
        _seed_baseline(app, base)
        variants = [
            dict(base, visible=False),
            dict(base, visible=True, platinum=9),
            dict(base, platinum=9, updatedAt="2026-01-03"),
            dict(base, createdAt="2026-01-05", updatedAt="2026-01-06"),
            dict(base, quantity=3),  # increase is not a sale either
        ]
        for v in variants:
            app._handle_account_result("orders", [v])
            assert _pending(app) == []
        assert _baseline(app, "o1") == 3  # baseline followed the increase
        _no_ledger_change(app, ref, 5)
        # Now a drop from the settled 3 is detected.
        app._handle_account_result("orders", [_order(app, qty=1, platinum=9)])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["delta_qty"] == 2
        assert pend[0]["platinum"] == 9
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- own actions
def test_own_delete_suppresses_pending_and_survives_restart(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        order = _order(app, qty=2)
        _seed_baseline(app, order)
        app.refresh_my_orders = lambda quiet=False: None
        app._market_order_work = lambda action, fn, **kw: None
        app.market_delete_order("o1")
        assert "o1" in app._wf_delete_pending
        app._handle_account_result(
            "order_ok", {"action": "delete", "order": {"deleted": True, "id": "o1"}, "id": "o1"}
        )
        assert "o1" in app._wf_order_removed
        assert _baseline(app, "o1") == 0
        assert _pending(app) == []
        # A late poll that still shows the deleted order must not resurrect baseline…
        app._handle_account_result("orders", [order])
        assert _pending(app) == []
        assert _baseline(app, "o1") == 0
        # …and the next (authoritative) poll does not open a pending sale.
        app._handle_account_result("orders", [])
        assert _pending(app) == []
        _no_ledger_change(app, ref, 5)
    finally:
        app.shutdown()

    app2 = _app()
    try:
        app2._account_user = dict(ACCOUNT)
        app2._handle_account_result("orders", [])
        assert _pending(app2) == []
        _no_ledger_change(app2, item["game_ref"], 5)
        assert _baseline(app2, "o1") == 0
    finally:
        app2.shutdown()


def test_own_quantity_patch_suppresses_pending(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        order = _order(app, qty=5, platinum=7)
        _seed_baseline(app, order)
        app.refresh_my_orders = lambda quiet=False: None
        app._market_order_work = lambda action, fn, **kw: None
        # 1) server confirms the PATCH: baseline becomes the new quantity immediately
        app.market_update_order("o1", quantity=2)
        assert app._wf_update_expected.get("o1") == 2
        app._handle_account_result(
            "order_ok", {"action": "update", "order": {"id": "o1", "quantity": 2}, "id": "o1"}
        )
        assert _baseline(app, "o1") == 2
        assert "o1" not in app._wf_update_expected
        app._handle_account_result("orders", [_order(app, qty=2, platinum=7)])
        assert _pending(app) == []
        _no_ledger_change(app, ref, 5)
        # 2) without order_ok the matching poll quantity itself suppresses the diff
        _seed_baseline(app, _order(app, qty=4, platinum=7))
        app.market_update_order("o1", quantity=1)
        app._handle_account_result("orders", [_order(app, qty=1, platinum=7)])
        assert _pending(app) == []
        assert _baseline(app, "o1") == 1
        assert "o1" not in app._wf_update_expected
        _no_ledger_change(app, ref, 5)
    finally:
        app.shutdown()


def test_manual_mark_sold_suppresses_pending_and_confirm_cannot_apply_twice(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        order = _order(app, qty=5, platinum=7)
        _seed_baseline(app, order)
        app._handle_account_result("orders", [_order(app, qty=3, platinum=7)])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["delta_qty"] == 2
        old_obs = pend[0]["id"]
        app._my_orders = [_order(app, qty=3, platinum=7)]
        app.refresh_my_orders = lambda quiet=False: None
        app._market_order_work = lambda action, fn, **kw: None
        app.market_mark_sold("o1", 3)
        app._handle_account_result(
            "order_ok",
            {"action": "sold", "order": {"id": "o1", "mode": "full", "remaining": 0}, "id": "o1"},
        )
        # explicit path wrote the sale once (3 copies)
        assert app.ledger.state()["stack"].get(ref) == 2
        assert app.ledger.plat_tx()[0]["delta"] == 21
        assert _pending(app) == []
        assert _baseline(app, "o1") == 0
        row = app.db.query_one("SELECT state FROM wf_sale_observations WHERE id=?", (old_obs,))
        assert row["state"] == "obsolete"
        # the old pending cannot be confirmed into a second sale
        assert app.market_confirm_wf_sale(old_obs) is False
        assert len(app.ledger.plat_tx()) == 1
        # a new poll of the (now gone) order is not a sale either
        app._handle_account_result("orders", [])
        assert _pending(app) == []
        assert len(app.ledger.plat_tx()) == 1
        assert app.ledger.state()["stack"].get(ref) == 2
    finally:
        app.shutdown()


def test_already_gone_delete_is_not_our_removal_and_creates_pending(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        order = _order(app, qty=2, platinum=7)
        _seed_baseline(app, order)
        app.refresh_my_orders = lambda quiet=False: None
        app._market_order_work = lambda action, fn, **kw: None
        app.market_delete_order("o1")
        app._handle_account_result(
            "order_ok",
            {"action": "delete", "order": {"already_gone": True, "id": "o1"}, "id": "o1"},
        )
        assert "o1" not in app._wf_order_removed
        assert _baseline(app, "o1") == 2
        assert _pending(app) == []
        app._handle_account_result("orders", [])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["delta_qty"] == 2
        _no_ledger_change(app, ref, 5)
        assert app.market_confirm_wf_sale(pend[0]["id"]) is True
        assert app.ledger.state()["stack"].get(ref) == 3
        assert app.ledger.plat_tx()[0]["delta"] == 14
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- invalid / stale / isolation
def test_invalid_orders_payload_never_changes_state(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        good = _order(app, qty=2)
        _seed_baseline(app, good)
        before_orders = [dict(o) for o in app._my_orders]
        before_fetched = app._orders_fetched_at
        before_baseline = _baseline(app, "o1")
        errors: list[str] = []
        app.error.connect(errors.append)
        seq = 100
        bad_payloads = [
            None,
            {"orders": None},
            {"orders": {"data": [good]}},
            {"orders": ["junk"]},
            {"orders": [{"id": "o1", "itemId": item["id"], "type": "sell", "quantity": 2}]},
            {"orders": [dict(good, platinum="7")]},
            {"orders": [dict(good, quantity="2")]},
            {"orders": [dict(good, quantity=True)]},
            {"orders": [dict(good, type="weird")]},
            {"orders": [dict(good, itemId="")]},
            {"orders": [dict(good, id="")]},
            {"orders": [dict(good, visible="yes")]},
            {"orders": [dict(good, rank=-1)]},
            {"orders": [dict(good, perTrade=0)]},
            {"orders": [dict(good, createdAt=123)]},
            {"orders": [good, dict(good)]},  # duplicate id
        ]
        for bad in bad_payloads:
            seq += 1
            if bad is None:
                payload = None
            else:
                payload = {"seq": seq}
                payload.update(bad)
            try:
                app._handle_account_result("orders", payload)
            except Exception as exc:  # pragma: no cover - must never raise
                pytest.fail(f"invalid payload raised: {exc!r}")
            assert [dict(o) for o in app._my_orders] == before_orders
            assert app._orders_fetched_at == before_fetched
            assert _baseline(app, "o1") == before_baseline
            assert _pending(app) == []
            _no_ledger_change(app, ref, 5)
        assert errors  # every invalid payload was reported, not swallowed
        # HTTP/401 and transport errors arrive as orders_err: nothing changes.
        for message in ("Сессия истекла — войди заново.", "Не удалось связаться"):
            app._handle_account_result("orders_err", message)
            assert [dict(o) for o in app._my_orders] == before_orders
            assert app._orders_fetched_at == before_fetched
            assert _pending(app) == []
            _no_ledger_change(app, ref, 5)
        # A later valid poll still applies normally (the seq was consumed, not stuck).
        seq += 1
        _observed(app, [], seq=seq)
        assert len(_pending(app)) == 1
    finally:
        app.shutdown()


def test_stale_seq_and_old_account_results_are_ignored(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        order = _order(app, qty=2)
        _seed_baseline(app, order)
        app._handle_account_result("orders", {"seq": 5, "orders": [order], "account": ACCOUNT["id"]})
        before_fetched = app._orders_fetched_at
        # Stale seq (requested before seq 5) would say «all gone» → ignored entirely.
        app._handle_account_result("orders", {"seq": 4, "orders": [], "account": ACCOUNT["id"]})
        assert app._orders_fetched_at == before_fetched
        assert [o["id"] for o in app._my_orders] == ["o1"]
        assert _pending(app) == []
        assert _baseline(app, "o1") == 2
        _no_ledger_change(app, ref, 5)
        # A response tagged with another account is ignored even with a newer seq.
        app._handle_account_result("orders", {"seq": 99, "orders": [], "account": "old-account"})
        assert [o["id"] for o in app._my_orders] == ["o1"]
        assert _pending(app) == []
        _no_ledger_change(app, ref, 5)
        # Also an untagged legacy worker result tagged explicitly as other account.
        app._handle_account_result("order_ok", {"action": "delete", "id": "o1", "account": "old"})
        assert _baseline(app, "o1") == 2
    finally:
        app.shutdown()


def test_login_logout_switch_isolation_and_pending_survives(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        order_a = _order(app, oid="a1", qty=2, platinum=7)
        _seed_baseline(app, order_a)  # account A
        app._handle_account_result("orders", [])
        pend_a = _pending(app)
        assert len(pend_a) == 1
        # ledger.clear() does not erase WFM observations
        app.ledger.clear()
        assert len(_pending(app)) == 1
        app._my_orders = [order_a]
        app._wf_sell_inflight["x"] = 1
        app._handle_account_result("logout", None)
        assert app._account_user is None and app._my_orders == []
        assert app._orders_fetched_at is None and app._wf_sell_inflight == {}
        assert _pending(app) == []  # no current account → no pending shown
        # Old account reply after logout is ignored.
        app._handle_account_result("orders", {"seq": 1000, "orders": [], "account": "acct-1"})
        assert app._my_orders == []
        # Login as account B: no reservations/orders/pending leak from A.
        app.refresh_my_orders = lambda quiet=False: None
        app._handle_account_result("login_ok", {"id": "acct-B", "ingame_name": "Other"})
        assert app._account_user["id"] == "acct-B"
        assert _pending(app) == []
        app._handle_account_result("orders", {"seq": 1001, "orders": [], "account": "acct-B"})
        assert _pending(app) == []
        # account A's pending is still in the DB, isolated from B
        assert len(_pending_rows(app, "acct-1")) == 1
        assert _pending_rows(app, "acct-B") == []
        # Old account A reply while B is current → ignored.
        app._handle_account_result("orders", {"seq": 1002, "orders": [], "account": "acct-1"})
        assert _pending(app) == []
        # Back to A: pending is visible again and can be confirmed.
        app._handle_account_result("login_ok", {"id": "acct-1", "ingame_name": "Tenno"})
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["order_id"] == "a1"
        assert app.market_confirm_wf_sale(pend[0]["id"]) is True
        # Ledger was cleared above; the confirmation still recorded the sale amount once.
        assert app.ledger.plat_tx()[0]["delta"] == 14
    finally:
        app.shutdown()


def test_buy_orders_are_ignored(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        app._account_user = dict(ACCOUNT)
        buy = {
            "id": "b1",
            "itemId": item["id"],
            "type": "buy",
            "platinum": 5,
            "quantity": 4,
            "visible": True,
        }
        # First list with only a buy order: seeded, nothing stored for sells.
        app._handle_account_result("orders", [buy])
        assert _pending(app) == []
        assert app.db.query("SELECT * FROM wf_orders_seen") == []
        assert app._my_orders[0]["id"] == "b1"  # still shown in «Мои ордера»
        # Buy disappearing or changing never creates a pending sale.
        app._handle_account_result("orders", [])
        app._handle_account_result("orders", [dict(buy, quantity=1)])
        app._handle_account_result("orders", [])
        assert _pending(app) == []
        _no_ledger_change(app, ref, 5)
        # Mix: a sell baseline plus buy changes — only the sell is tracked.
        sell = _order(app, qty=2)
        app._handle_account_result("orders", [sell, buy])
        app._handle_account_result("orders", [buy])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["order_id"] == "o1" and pend[0]["delta_qty"] == 2
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- pricing / rank / set
def test_pending_per_trade_total_and_confirmed_platinum(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 30)
        order = _order(app, qty=12, platinum=60, perTrade=6)
        _seed_baseline(app, order)
        app._handle_account_result("orders", [])
        pend = _pending(app)
        assert pend[0]["delta_qty"] == 12 and pend[0]["total"] == 120
        assert pend[0]["per_trade"] == 6 and pend[0]["platinum"] == 60
        assert app.market_confirm_wf_sale(pend[0]["id"], 6) is True
        tx = app.ledger.plat_tx()[0]
        assert tx["delta"] == 60 and tx["qty"] == 6 and tx["unit_price"] == 10
        # remainder 6 stays pending; confirming it adds the second pack
        rest = _pending(app)
        assert len(rest) == 1 and rest[0]["delta_qty"] == 6
        assert app.market_confirm_wf_sale(rest[0]["id"]) is True
        assert [t["delta"] for t in app.ledger.plat_tx()] == [60, 60]
        assert app.ledger.state()["stack"].get(ref) == 18
    finally:
        app.shutdown()


def test_pending_rank_sale_uses_exact_upgrade_rank(temp_data_dir):
    app = _app()
    try:
        arc = app.catalog.get_item_by_slug("arcane_barrier")
        assert isinstance(arc, dict) and arc.get("game_ref")
        ref = str(arc["game_ref"])
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.upgrades = {ref: 3}
        snap.upgrade_levels = {ref: {5: 1, 0: 2}}
        app.ledger.apply_snapshot(snap, "seed")
        order = {
            "id": "r1",
            "itemId": arc["id"],
            "type": "sell",
            "platinum": 100,
            "quantity": 1,
            "rank": 5,
            "visible": True,
        }
        app._account_user = dict(ACCOUNT)
        app._handle_account_result("orders", [order])
        app._handle_account_result("orders", [])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["rank"] == 5 and pend[0]["delta_qty"] == 1
        assert app.market_confirm_wf_sale(pend[0]["id"]) is True
        assert app.ledger.state()["upgrade"].get(ref) == 2
        ranks = app.db.query(
            "SELECT rank, qty FROM ledger_upgrade_ranks WHERE ref=? ORDER BY rank", (ref,)
        )
        assert {(int(r["rank"]), int(r["qty"])) for r in ranks} == {(0, 2)}
        ev = [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"]
        assert len(ev) == 1 and ev[0]["delta"] == -1 and ev[0]["rank"] == 5
    finally:
        app.shutdown()


def test_pending_set_sale_decrements_parts_not_built_root(temp_data_dir):
    app = _app()
    try:
        row = app.db.query_one("SELECT id FROM items WHERE slug = 'frost_prime_set' LIMIT 1")
        assert row is not None
        set_id = str(row["id"])
        parts = app.catalog.set_parts(set_id, include_root=False)
        refs = [str(p["game_ref"]) for p in parts if p.get("game_ref")]
        root_ref = str((app.catalog.get_item(set_id) or {}).get("game_ref") or "")
        assert len(refs) >= 2 and root_ref and root_ref not in refs
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {r: 1 for r in refs}
        snap.equipment = {root_ref: 1}
        app.ledger.apply_snapshot(snap, "seed")
        order = {
            "id": "set1",
            "itemId": set_id,
            "type": "sell",
            "platinum": 120,
            "quantity": 1,
            "visible": True,
        }
        app._account_user = dict(ACCOUNT)
        app._handle_account_result("orders", [order])
        app._handle_account_result("orders", [])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["total"] == 120
        st_before = app.ledger.state()
        assert all(st_before.get("stack", {}).get(r) == 1 for r in refs)
        assert app.market_confirm_wf_sale(pend[0]["id"]) is True
        st = app.ledger.state()
        for r in refs:
            assert not st.get("stack", {}).get(r), r
        assert st.get("equip", {}).get(root_ref) == 1
        assert app.ledger.plat_tx()[0]["delta"] == 120
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- failure / corruption / notice
def test_confirm_db_error_rolls_back_and_observation_stays_pending(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5, platinum=100)
        _seed_baseline(app, _order(app, qty=2, platinum=7))
        app._handle_account_result("orders", [])
        pend = _pending(app)
        obs_id = pend[0]["id"]
        errors: list[str] = []
        app.error.connect(errors.append)
        original = app.ledger.add_plat

        def boom(*args, **kwargs):
            raise RuntimeError("disk full simulated")

        app.ledger.add_plat = boom
        try:
            assert app.market_confirm_wf_sale(obs_id) is False
        finally:
            app.ledger.add_plat = original
        assert errors and "не удалось применить продажу" in errors[-1].lower()
        # Everything rolled back: state, events, platinum, wallet, baseline, markers.
        assert app.ledger.state()["stack"].get(ref) == 5
        assert app.ledger.plat_tx() == []
        assert [e for e in app.ledger.events(limit=20) if e["reason"] == "sale"] == []
        assert app.ledger.wallet_state()["pending"] == []
        assert app.ledger.platinum_report()["balance_now"] == 100
        assert app.db.query("SELECT * FROM wf_sale_applied") == []
        row = app.db.query_one("SELECT state, confirmed_qty FROM wf_sale_observations WHERE id=?", (obs_id,))
        assert row["state"] == "pending" and row["confirmed_qty"] == 0
        assert [p["id"] for p in _pending(app)] == [obs_id]
        assert _baseline(app, "o1") == 2
        # Retry after the DB is healthy succeeds exactly once.
        assert app.market_confirm_wf_sale(obs_id) is True
        assert app.ledger.state()["stack"].get(ref) == 3
        assert app.ledger.plat_tx()[0]["delta"] == 14
        assert len(app.db.query("SELECT * FROM wf_sale_applied")) == 1
    finally:
        app.shutdown()


def test_corrupted_baseline_is_reseeded_without_losing_pending(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 8)
        a = _order(app, oid="a1", qty=5, platinum=7)
        b = _order(app, oid="b1", qty=5, platinum=3)
        _seed_baseline(app, [a, b])
        app._handle_account_result("orders", [_order(app, oid="a1", qty=3, platinum=7), b])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["order_id"] == "a1" and pend[0]["delta_qty"] == 2
        obs_id = pend[0]["id"]
        # Corrupt B's settled baseline (negative quantity) in the DB.
        app.db.execute(
            "UPDATE wf_orders_seen SET baseline_qty=-999 WHERE account=? AND order_id='b1'",
            (ACCOUNT["id"],),
        )
        # Next poll: B is reseeded from the list (2), A's pending is kept and updated.
        app._handle_account_result(
            "orders", [_order(app, oid="a1", qty=3, platinum=7), _order(app, oid="b1", qty=2, platinum=3)]
        )
        assert _baseline(app, "b1") == 2
        assert _baseline(app, "a1") == 5  # unchanged until the user confirms/rejects
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["id"] == obs_id and pend[0]["delta_qty"] == 2
        _no_ledger_change(app, ref, 8)
        assert app.market_confirm_wf_sale(obs_id) is True
        assert app.ledger.state()["stack"].get(ref) == 6
    finally:
        app.shutdown()


def test_pending_notification_is_sent_once_and_respects_setting(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        notices: list[str] = []
        app.notice.connect(notices.append)
        _seed_baseline(app, _order(app, qty=2, platinum=7))
        assert not any("возможные продажи WFM" in n for n in notices)
        app._handle_account_result("orders", [])
        possible = [n for n in notices if "возможные продажи WFM (1)" in n]
        assert len(possible) == 1 and "Мои ордера" in possible[0]
        # Repeated poll with the same pending observation does not spam.
        app._handle_account_result("orders", [])
        assert len([n for n in notices if "возможные продажи WFM" in n]) == 1
        # notifications_enabled=False: a new pending appears silently.
        app._handle_account_result("orders", [_order(app, oid="o2", qty=1, platinum=3)])
        app.config.notifications_enabled = False
        notices.clear()
        app._handle_account_result("orders", [])
        assert [n for n in notices if "возможные продажи WFM" in n] == []
    finally:
        app.shutdown()


def test_strict_market_account_parse_errors_surface_as_no_state_change(
    temp_data_dir, wait_until
):
    """A malformed MarketAccount.my_orders response arrives as orders_err (no diff)."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        good = _order(app, qty=2)
        _seed_baseline(app, good)

        class _BadAccount:
            def my_orders(self):
                raise MarketAccountError("Warframe.Market вернул некорректный список ордеров.", code="bad_orders")

        app.account = _BadAccount()
        before = [dict(o) for o in app._my_orders]
        results: list = []
        app._account_result.connect(lambda kind, data: results.append((kind, data)))
        app.refresh_my_orders(quiet=True)
        assert wait_until(lambda: bool(results), timeout=5.0)
        assert results and results[0][0] == "orders_err"
        assert [dict(o) for o in app._my_orders] == before
        assert _pending(app) == []
        _no_ledger_change(app, ref, 5)
    finally:
        app.shutdown()


def test_invalid_single_order_update_payload_is_rejected_before_mutation(temp_data_dir):
    """Rejecting a malformed legacy list uses the same strict validator."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        order = _order(app, qty=2)
        _seed_baseline(app, order)
        errors: list[str] = []
        app.error.connect(errors.append)
        # No seq: legacy direct-list path, still validated.
        app._handle_account_result("orders", [{"id": "o1", "type": "sell"}])
        assert _pending(app) == []
        assert _baseline(app, "o1") == 2
        assert [o["id"] for o in app._my_orders] == ["o1"]
        _no_ledger_change(app, ref, 5)
        assert errors
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- must-fix regressions (stage 6 review)
def test_confirm_before_order_ok_sold_credits_pending_and_explicit_parts(temp_data_dir):
    """Race: confirm pending Δ2 while «Продано» (1 copy) is still in flight.

    The explicit action must use its own ``wf-own-sale:`` key — NOT the pending
    observation's key — otherwise its ledger write is swallowed as a duplicate
    and the explicitly sold copy / platinum is lost.
    """
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        _seed_baseline(app, _order(app, qty=5, platinum=7))
        app._handle_account_result("orders", [_order(app, qty=3, platinum=7)])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["delta_qty"] == 2
        old_obs = pend[0]["id"]
        app._my_orders = [_order(app, qty=3, platinum=7)]
        app.refresh_my_orders = lambda quiet=False: None
        app._market_order_work = lambda action, fn, **kw: None
        # «Продано» on the still-listed order: 1 copy (worker GET+DELETE in flight;
        # the fresh order turns out to hold just that one copy → full delete).
        app.market_mark_sold("o1", 1)
        sale_key = app._wf_sold_pending["o1"]["sale_key"]
        assert sale_key.startswith(f"wf-own-sale:{ACCOUNT['id']}:o1:")
        assert sale_key != f"wf-sale:{ACCOUNT['id']}:o1:{old_obs}"
        # The pending confirm arrives BEFORE order_ok: credits the disappeared 2.
        assert app.market_confirm_wf_sale(old_obs) is True
        assert app.ledger.state()["stack"].get(ref) == 3
        assert [t["delta"] for t in app.ledger.plat_tx()] == [14]
        assert _pending(app) == [] and _baseline(app, "o1") == 3
        # order_ok arrives afterwards: the explicit copy must be credited with its
        # own key instead of being swallowed as an already-applied duplicate.
        app._handle_account_result(
            "order_ok",
            {"action": "sold", "order": {"id": "o1", "mode": "full", "remaining": 0}, "id": "o1"},
        )
        assert app.ledger.state()["stack"].get(ref) == 2
        tx = app.ledger.plat_tx()
        assert sorted(t["delta"] for t in tx) == [7, 14]
        assert sum(t["delta"] for t in tx) == 21
        ev = [e for e in app.ledger.events(limit=20) if e["reason"] == "sale"]
        assert sorted(e["delta"] for e in ev) == [-2, -1]
        assert sum(e["delta"] for e in ev) == -3
        assert _pending(app) == [] and _baseline(app, "o1") == 0
        keys = {r["sale_key"] for r in app.db.query("SELECT sale_key FROM wf_sale_applied")}
        assert keys == {f"wf-sale:{ACCOUNT['id']}:o1:{old_obs}", sale_key}
        # Late repeated confirm: nothing pending, nothing credited twice.
        assert app.market_confirm_wf_sale(old_obs) is False
        assert app.ledger.state()["stack"].get(ref) == 2
        assert sorted(t["delta"] for t in app.ledger.plat_tx()) == [7, 14]
    finally:
        app.shutdown()


def test_write_wf_sale_swallowed_duplicate_is_not_recorded_or_claimed(temp_data_dir):
    """A swallowed duplicate must not be reported as a fresh «записано в LedgerX»."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        order = _order(app, qty=2, platinum=7)
        key = "wf-own-sale:test-dup:o1:1"
        with app.db.transaction():
            info1 = app._write_wf_sale(order, 2, sale_key=key)
            app._wf_store.record_applied(key, ACCOUNT["id"], "o1", None, 2, 7, 14, time.time())
        assert info1["applied"] is True and info1["recorded"] is True
        assert app.ledger.state()["stack"].get(ref) == 3
        notices: list[str] = []
        app.notice.connect(notices.append)
        info2 = app._write_wf_sale(order, 2, sale_key=key)
        assert info2.get("duplicate") is True
        assert info2.get("recorded") is False and info2.get("applied") is False
        # Nothing new was written and the duplicate is not called «записано».
        assert app.ledger.state()["stack"].get(ref) == 3
        assert len(app.ledger.plat_tx()) == 1
        app._after_wf_sale(info2, explicit=True)
        assert any("уже учтена ранее" in n for n in notices)
        assert not any("записано в LedgerX" in n for n in notices)
    finally:
        app.shutdown()


def test_confirm_before_order_ok_sold_full_order_credits_all_sold_copies(temp_data_dir):
    """Same race with «Продано 3» on the remaining order: 2 pending + 3 explicit."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        _seed_baseline(app, _order(app, qty=5, platinum=7))
        app._handle_account_result("orders", [_order(app, qty=3, platinum=7)])
        obs_id = _pending(app)[0]["id"]
        app._my_orders = [_order(app, qty=3, platinum=7)]
        app.refresh_my_orders = lambda quiet=False: None
        app._market_order_work = lambda action, fn, **kw: None
        app.market_mark_sold("o1", 3)
        # confirm the 2 disappeared copies while the explicit «Продано 3» is in flight
        assert app.market_confirm_wf_sale(obs_id) is True
        assert app.ledger.state()["stack"].get(ref) == 3
        app._handle_account_result(
            "order_ok",
            {"action": "sold", "order": {"id": "o1", "mode": "full", "remaining": 0}, "id": "o1"},
        )
        # All 5 copies that actually left the order (2 earlier + 3 explicit) are accounted.
        assert not app.ledger.state()["stack"].get(ref)
        assert sorted(t["delta"] for t in app.ledger.plat_tx()) == [14, 21]
        ev = [e for e in app.ledger.events(limit=20) if e["reason"] == "sale"]
        assert sorted(e["delta"] for e in ev) == [-3, -2]
        assert _pending(app) == [] and _baseline(app, "o1") == 0
        assert app.market_confirm_wf_sale(obs_id) is False
        assert len(app.ledger.plat_tx()) == 2
    finally:
        app.shutdown()


def test_explicit_sale_failure_is_atomic_and_pending_confirm_applies_once(temp_data_dir):
    """A failure in the baseline step must roll the explicit ledger sale back too."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        _seed_baseline(app, _order(app, qty=5, platinum=7))
        app._handle_account_result("orders", [_order(app, qty=3, platinum=7)])
        pend = _pending(app)
        obs_id = pend[0]["id"]
        assert pend[0]["delta_qty"] == 2
        app._my_orders = [_order(app, qty=3, platinum=7)]
        app.refresh_my_orders = lambda quiet=False: None
        app._market_order_work = lambda action, fn, **kw: None
        errors: list[str] = []
        app.error.connect(errors.append)
        app.market_mark_sold("o1", 3)
        original = app._wf_store.mark_own_sold

        def boom(*_args, **_kwargs):
            raise RuntimeError("disk full simulated in mark_own_sold")

        app._wf_store.mark_own_sold = boom
        try:
            app._handle_account_result(
                "order_ok",
                {"action": "sold", "order": {"id": "o1", "mode": "full", "remaining": 0},
                 "id": "o1"},
            )
        finally:
            app._wf_store.mark_own_sold = original
        assert errors
        # The explicit sale and its baseline step rolled back together.
        assert app.ledger.state()["stack"].get(ref) == 5
        assert app.ledger.plat_tx() == []
        assert [e for e in app.ledger.events(limit=20) if e["reason"] == "sale"] == []
        assert app.db.query("SELECT * FROM wf_sale_applied") == []
        assert _baseline(app, "o1") == 5
        assert "o1" not in app._wf_order_removed  # no tombstone after a rollback
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["id"] == obs_id and pend[0]["delta_qty"] == 2
        # Now the pending confirm applies exactly once (no double credit).
        assert app.market_confirm_wf_sale(obs_id) is True
        assert app.ledger.state()["stack"].get(ref) == 3
        assert app.ledger.plat_tx()[0]["delta"] == 14
        assert _pending(app) == []
        assert len(app.db.query("SELECT * FROM wf_sale_applied")) == 1
    finally:
        app.shutdown()


def test_ledger_add_event_and_add_plat_dedupe_block_double_credit(temp_data_dir):
    app = _app()
    try:
        ref = "/Lotus/TestDedupeItem"
        assert app.ledger.add_event("stack", ref, 1, "drop", dedupe="wf-test:d1") is True
        assert app.ledger.add_event("stack", ref, 1, "drop", dedupe="wf-test:d1") is False
        assert app.ledger.state()["stack"].get(ref) == 1
        first = app.ledger.add_plat(10, dedupe="wf-test:p1")
        second = app.ledger.add_plat(10, dedupe="wf-test:p1")
        assert first > 0 and second == 0
        assert [t["delta"] for t in app.ledger.plat_tx()] == [10]
        assert len(app.ledger.wallet_state()["pending"]) == 1
        # Another key still credits; calls without a dedupe key keep the old behavior.
        assert app.ledger.add_plat(5, dedupe="wf-test:p2") > 0
        assert app.ledger.add_plat(3) > 0
        assert app.ledger.add_plat(3) > 0
        assert len(app.ledger.plat_tx()) == 4
    finally:
        app.shutdown()


def test_corrupted_baseline_of_same_order_preserves_pending_and_confirmation(temp_data_dir):
    """Corrupting the SAME order's baseline must not obsolete/mask its pending sale."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        _seed(app, ref, 5)
        _seed_baseline(app, _order(app, qty=5, platinum=7))
        app._handle_account_result("orders", [_order(app, qty=3, platinum=7)])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["delta_qty"] == 2
        obs_id = pend[0]["id"]
        # Corrupt the baseline of the order that HAS a pending observation.
        app.db.execute(
            "UPDATE wf_orders_seen SET baseline_qty=-5 WHERE account=? AND order_id='o1'",
            (ACCOUNT["id"],),
        )
        # The same list again: pending survives (not obsolete), baseline is rebuilt
        # from the observation (5), NOT from observed=3.
        app._handle_account_result("orders", [_order(app, qty=3, platinum=7)])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["id"] == obs_id and pend[0]["delta_qty"] == 2
        assert _baseline(app, "o1") == 5
        _no_ledger_change(app, ref, 5)
        row = app.db.query_one("SELECT state FROM wf_sale_observations WHERE id=?", (obs_id,))
        assert row["state"] == "pending"
        # A larger decrease updates the same pending against the kept baseline.
        app._handle_account_result("orders", [_order(app, qty=2, platinum=7)])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["id"] == obs_id and pend[0]["delta_qty"] == 3
        assert _baseline(app, "o1") == 5
        # Corrupt again, then the order disappears: pending goes to baseline (5), not lost.
        app.db.execute(
            "UPDATE wf_orders_seen SET baseline_qty='corrupt' WHERE account=? AND order_id='o1'",
            (ACCOUNT["id"],),
        )
        app._handle_account_result("orders", [])
        pend = _pending(app)
        assert len(pend) == 1 and pend[0]["id"] == obs_id
        assert pend[0]["delta_qty"] == 5 and pend[0]["observed_qty"] == 0
        assert _baseline(app, "o1") == 5
        # And it is confirmable: 5 copies / 35 platinum, exactly once.
        assert app.market_confirm_wf_sale(obs_id) is True
        assert not app.ledger.state()["stack"].get(ref)
        assert app.ledger.plat_tx()[0]["delta"] == 35
        assert _pending(app) == []
        assert _baseline(app, "o1") == 0
        assert app.market_confirm_wf_sale(obs_id) is False
        assert len(app.ledger.plat_tx()) == 1
    finally:
        app.shutdown()
