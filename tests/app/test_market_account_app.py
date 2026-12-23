"""0.4.0: Warframe.Market account in the app — sign-in, own orders (read-only), badges."""
from __future__ import annotations

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.inventory.normalizer import FULL_INVENTORY_SECTIONS
from havvframe.market.account import MarketAccount, TokenStore


class _Resp:
    def __init__(self, status: int = 200, payload=None, headers=None, text: str = "") -> None:
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON")
        return self._payload


class _Session:
    """Scripted requests-like session for the account client."""

    def __init__(self, responses) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.closed = False

    def _next(self, method: str, url: str, **extra) -> _Resp:
        self.calls.append({"method": method, "url": url, **extra})
        if not self.responses:
            raise AssertionError("unexpected HTTP call: " + url)
        nxt = self.responses.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    def get(self, url: str, headers=None, timeout=None):
        return self._next("GET", url, headers=dict(headers or {}), timeout=timeout)

    def post(self, url: str, json=None, headers=None, timeout=None):
        return self._next("POST", url, json=json, headers=dict(headers or {}), timeout=timeout)

    def patch(self, url: str, json=None, headers=None, timeout=None):
        return self._next("PATCH", url, json=json, headers=dict(headers or {}), timeout=timeout)

    def delete(self, url: str, headers=None, timeout=None):
        return self._next("DELETE", url, headers=dict(headers or {}), timeout=timeout)

    def close(self) -> None:
        self.closed = True


SIGNIN = _Resp(
    200,
    {"payload": {"user": {"id": "u1", "ingameName": "Tenno", "verified": True}}},
    {"Authorization": "JWT tok-1"},
)
ME = _Resp(200, {"data": {"id": "u1", "ingameName": "Tenno", "verified": True}})
ORDERS = _Resp(
    200,
    {
        "data": [
            {"id": "o1", "itemId": "i1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True},
            {"id": "o2", "itemId": "i2", "type": "buy", "platinum": 5, "quantity": 1},
            {"id": "o3", "itemId": "i3", "type": "sell", "platinum": 3, "quantity": 1, "visible": False, "rank": 5},
        ]
    },
)


def _app(temp_data_dir):
    return HavvFrameApp(AppConfig(), create_overlay=False)


def test_account_state_is_loaded_from_the_token_store(temp_data_dir):
    store = TokenStore(temp_data_dir / "market_account.dat")
    store.save({"token": "stored-token", "user": {"ingame_name": "Tenno"}, "device_id": "dev-1"})
    app = _app(temp_data_dir)
    try:
        assert app.account is not None and app.account.is_logged_in is True
        st = app.market_account_status()
        assert st["logged_in"] is True and st["name"] == "Tenno"
        assert st["orders"] == 0
    finally:
        app.shutdown()


def test_market_signin_fetches_my_orders_and_updates_status(wait_until, temp_data_dir, qapp):
    app = _app(temp_data_dir)
    try:
        session = _Session([SIGNIN, ME, ORDERS])
        app.account = MarketAccount(
            store=TokenStore(temp_data_dir / "market_account.dat"), session=session
        )
        changed: list[int] = []
        app.account_changed.connect(lambda: changed.append(1))

        app.market_signin("tenno@example.com", "hunter2")

        assert wait_until(
            lambda: app.market_account_status()["logged_in"] and app._orders_fetched_at is not None,
            timeout=5.0,
        )
        st = app.market_account_status()
        assert st["name"] == "Tenno" and st["verified"] is True
        assert st["orders"] == 2  # sell orders only (buy ignored)
        assert changed, "account_changed must be emitted"

        mine = app.my_sell_orders_by_item()
        assert set(mine) == {"i1", "i3"}
        assert mine["i1"]["platinum"] == 8 and mine["i1"]["quantity"] == 2
        assert mine["i3"]["visible"] is False and mine["i3"]["rank"] == 5
        assert [o["id"] for o in app.my_sell_orders()] == ["o1", "o3"]
    finally:
        app.shutdown()


def test_market_signin_error_is_reported(wait_until, temp_data_dir, qapp):
    app = _app(temp_data_dir)
    try:
        errors: list[str] = []
        app.error.connect(errors.append)
        app.account = MarketAccount(
            store=TokenStore(temp_data_dir / "market_account.dat"),
            session=_Session([_Resp(401, {"error": "unauthorized"})]),
        )
        app.market_signin("e@x.y", "wrong")
        assert wait_until(lambda: bool(errors), timeout=5.0)
        assert "Warframe.Market" in errors[0] and "неверный email или пароль" in errors[0]
        assert app.market_account_status()["logged_in"] is False
    finally:
        app.shutdown()


def test_market_logout_clears_user_and_orders(wait_until, temp_data_dir, qapp):
    app = _app(temp_data_dir)
    try:
        store = TokenStore(temp_data_dir / "market_account.dat")
        store.save({"token": "tok-1", "user": {"ingame_name": "Tenno"}, "device_id": "dev-1"})
        app.account = MarketAccount(store=store, session=_Session([_Resp(200, {"payload": {}})]))
        app._account_user = {"ingame_name": "Tenno"}
        app._my_orders = [{"type": "sell", "itemId": "i1", "platinum": 8, "quantity": 1}]

        app.market_logout()

        assert wait_until(lambda: app._account_user is None and app._my_orders == [], timeout=5.0)
        assert app.market_account_status()["logged_in"] is False
        assert app.account.is_logged_in is False
        assert app.my_sell_orders_by_item() == {}
    finally:
        app.shutdown()


def test_my_sell_orders_by_item_prefers_a_visible_order(temp_data_dir):
    app = _app(temp_data_dir)
    try:
        app._my_orders = [
            {"id": "hidden", "type": "sell", "itemId": "i1", "platinum": 9, "quantity": 1, "visible": False},
            {"id": "buy", "type": "buy", "itemId": "i2", "platinum": 5, "quantity": 1},
            {"id": "vis", "type": "sell", "itemId": "i1", "platinum": 8, "quantity": 2, "visible": True},
            {"id": "other", "type": "sell", "itemId": "i3", "platinum": 3, "quantity": 1},
        ]
        mine = app.my_sell_orders_by_item()
        assert set(mine) == {"i1", "i3"}
        assert mine["i1"]["id"] == "vis"
        assert [o["id"] for o in app.my_sell_orders()] == ["hidden", "vis", "other"]
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- 0.4.3: sell-order actions
ORDER = {"id": "ord1", "itemId": "i1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True}


def _account_app(temp_data_dir, session):
    app = _app(temp_data_dir)
    store = TokenStore(temp_data_dir / "order_account.dat")
    store.save({"token": "tok-1", "user": {"ingame_name": "Tenno"}, "device_id": "dev-1"})
    app.account = MarketAccount(store=store, session=session)
    return app


def test_market_create_sell_order_notifies_and_refreshes(wait_until, temp_data_dir, qapp):
    session = _Session([_Resp(201, {"data": ORDER}), _Resp(200, {"data": [ORDER]})])
    app = _account_app(temp_data_dir, session)
    try:
        actions: list[tuple] = []
        notices: list[str] = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))
        app.notice.connect(notices.append)

        app.market_create_sell_order("i1", 8, 2, visible=True)

        assert wait_until(lambda: bool(actions) and app._orders_fetched_at is not None, timeout=5.0)
        assert actions[0] == ("create", True, "")
        assert any("ордер выставлен" in n for n in notices)
        call = session.calls[0]
        assert call["method"] == "POST" and call["url"].endswith("/v2/order")
        assert call["json"] == {
            "itemId": "i1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True,
        }
        assert any(c["method"] == "GET" and c["url"].endswith("/v2/orders/my") for c in session.calls)
        assert [o["id"] for o in app.my_sell_orders_for("i1")] == ["ord1"]
    finally:
        app.shutdown()


def test_market_order_error_is_reported(wait_until, temp_data_dir, qapp):
    session = _Session(
        [_Resp(400, {"error": {"request": ["app.order.error.exceededOrderLimit"]}})]
    )
    app = _account_app(temp_data_dir, session)
    try:
        errors: list[str] = []
        actions: list[tuple] = []
        app.error.connect(errors.append)
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        app.market_create_sell_order("i1", 8, 1)

        assert wait_until(lambda: bool(actions), timeout=5.0)
        action, ok, message = actions[0]
        assert action == "create" and ok is False and "лимит ордеров" in message
        assert any("лимит ордеров" in e for e in errors)
        assert app._my_orders == []
    finally:
        app.shutdown()


def test_market_update_and_delete_order(wait_until, temp_data_dir, qapp):
    session = _Session(
        [
            _Resp(200, {"data": {**ORDER, "platinum": 7}}),  # PATCH
            _Resp(200, {"data": [ORDER]}),                   # GET orders after update
            _Resp(200, {"data": ORDER}),                     # DELETE
            _Resp(200, {"data": []}),                        # GET orders after delete
        ]
    )
    app = _account_app(temp_data_dir, session)
    try:
        actions: list[tuple] = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        app.market_update_order("ord1", platinum=7)
        assert wait_until(lambda: bool(actions) and app._orders_fetched_at is not None, timeout=5.0)
        assert actions[-1][0] == "update" and actions[-1][1] is True
        assert session.calls[0]["method"] == "PATCH"
        assert session.calls[0]["url"].endswith("/v2/order/ord1")
        assert session.calls[0]["json"] == {"platinum": 7}

        app.market_delete_order("ord1")
        assert wait_until(lambda: len(actions) >= 2 and app._my_orders == [], timeout=5.0)
        assert actions[-1][0] == "delete" and actions[-1][1] is True
        assert any(c["method"] == "DELETE" for c in session.calls)
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- 0.8.2: bulk hide/cancel
def test_market_hide_all_orders_patches_each_and_reports(wait_until, temp_data_dir, qapp):
    order2 = {**ORDER, "id": "ord2", "itemId": "i2", "platinum": 5, "quantity": 1}
    session = _Session(
        [
            _Resp(200, {"data": {**ORDER, "visible": False}}),
            _Resp(200, {"data": {**order2, "visible": False}}),
        ]
    )
    app = _account_app(temp_data_dir, session)
    try:
        progress: list[tuple] = []
        done: list = []
        notices: list[str] = []
        errors: list[str] = []
        changed: list[int] = []
        statuses: list[int] = []
        refreshes: list[bool] = []
        app.batch_progress.connect(lambda i, t, n: progress.append((i, t, n)))
        app.orders_bulk_done.connect(done.append)
        app.notice.connect(notices.append)
        app.error.connect(errors.append)
        app.account_changed.connect(lambda: changed.append(1))
        app.status_changed.connect(lambda: statuses.append(1))
        app.refresh_my_orders = lambda quiet=False: refreshes.append(quiet)

        # дубли и пустые id отбрасываются; порядок сохраняется
        app.market_hide_all_orders(["ord1", "ord2", "ord1", ""])

        assert wait_until(lambda: bool(done), timeout=6.0)
        assert done == [{
            "action": "hide_all", "ok": 2, "total": 2,
            "failed": [], "ok_ids": ["ord1", "ord2"],
        }]
        assert progress == [(0, 2, "ord1"), (1, 2, "ord2")]
        patches = [c for c in session.calls if c["method"] == "PATCH"]
        assert [(p["url"].rsplit("/", 1)[-1], p["json"]) for p in patches] == [
            ("ord1", {"visible": False}),
            ("ord2", {"visible": False}),
        ]
        assert all(c["method"] == "PATCH" for c in session.calls)
        assert notices == ["Warframe.Market: скрыто ордеров: 2"]
        assert errors == []
        assert refreshes == [False]
        assert changed and statuses
    finally:
        app.shutdown()


def test_market_cancel_all_orders_partial_failure_and_already_gone(
    wait_until, temp_data_dir, qapp
):
    session = _Session(
        [
            _Resp(200, {"data": ORDER}),                                    # ord1: DELETE ok
            _Resp(400, {"error": {"request": ["app.errors.forbidden"]}}),   # ord2: ошибка
            _Resp(404, {"error": {"request": ["app.order.notFound"]}}),     # ord3: уже исчез
        ]
    )
    app = _account_app(temp_data_dir, session)
    try:
        progress: list[tuple] = []
        done: list = []
        notices: list[str] = []
        errors: list[str] = []
        refreshes: list[bool] = []
        app.batch_progress.connect(lambda i, t, n: progress.append((i, t, n)))
        app.orders_bulk_done.connect(done.append)
        app.notice.connect(notices.append)
        app.error.connect(errors.append)
        app.refresh_my_orders = lambda quiet=False: refreshes.append(quiet)

        app.market_cancel_all_orders(["ord1", "ord2", "ord3"])
        # Все id сразу в pending: детектор продаж не примет их за продажу, пока идёт воркер.
        assert set(app._wf_delete_pending) == {"ord1", "ord2", "ord3"}
        assert wait_until(lambda: bool(done), timeout=8.0)
        assert done[0] == {
            "action": "cancel_all", "ok": 2, "total": 3,
            "failed": [{"id": "ord2", "message": "Действие запрещено."}],
            "ok_ids": ["ord1", "ord3"],
        }
        assert progress == [(0, 3, "ord1"), (1, 3, "ord2"), (2, 3, "ord3")]
        deletes = [c for c in session.calls if c["method"] == "DELETE"]
        assert [c["url"].rsplit("/", 1)[-1] for c in deletes] == ["ord1", "ord2", "ord3"]
        assert errors == [
            "Warframe.Market: отменено 2 из 3; ошибка: Действие запрещено."
        ]
        assert notices == []
        assert refreshes == [False]
        # ok (не 404) → наше снятие; 404 already_gone → НЕ наше снятие; failed — не в pending.
        assert app._wf_delete_pending == set()
        assert app._wf_order_removed == {"ord1"}
    finally:
        app.shutdown()


def test_market_bulk_orders_handles_empty_and_no_account(temp_data_dir, qapp):
    app = _app(temp_data_dir)
    try:
        done: list = []
        errors: list[str] = []
        app.orders_bulk_done.connect(done.append)
        app.error.connect(errors.append)

        # пустой список: воркер не стартует, done(totals=0), без error
        app.market_cancel_all_orders([])
        assert done == [{
            "action": "cancel_all", "ok": 0, "total": 0, "failed": [], "ok_ids": [],
        }]
        assert errors == []

        # нет аккаунта: error + done с failed на каждый id (без падения)
        app.account = None
        app.market_hide_all_orders(["a", "b", "a", ""])
        assert errors == ["Warframe.Market: аккаунт недоступен"]
        assert done[-1] == {
            "action": "hide_all", "ok": 0, "total": 2,
            "failed": [
                {"id": "a", "message": "аккаунт недоступен"},
                {"id": "b", "message": "аккаунт недоступен"},
            ],
            "ok_ids": [],
        }
    finally:
        app.shutdown()


def test_my_sell_orders_for_returns_all_for_item(temp_data_dir):
    app = _app(temp_data_dir)
    try:
        app._my_orders = [
            {"id": "o1", "type": "sell", "itemId": "i1", "platinum": 8, "quantity": 2, "visible": True},
            {"id": "o2", "type": "sell", "itemId": "i1", "platinum": 9, "quantity": 1, "visible": False},
            {"id": "o3", "type": "sell", "itemId": "i2", "platinum": 3, "quantity": 1, "visible": True},
            {"id": "o4", "type": "buy", "itemId": "i1", "platinum": 5, "quantity": 1},
        ]
        assert [o["id"] for o in app.my_sell_orders_for("i1")] == ["o1", "o2"]
        assert app.my_sell_orders_for("nope") == []
        assert app.my_sell_orders_by_item()["i1"]["id"] == "o1"  # visible preferred
    finally:
        app.shutdown()


def test_market_refresh_item_price_emits(wait_until, temp_data_dir, qapp):
    from types import SimpleNamespace

    app = _app(temp_data_dir)
    try:
        calls = []

        class _Market:
            def get_quote(self, item, force=False):
                calls.append((item, force))
                return SimpleNamespace(unit_price=12.0, platinum=12, per_trade=1)

        app.market = _Market()
        got = []
        app.item_price_updated.connect(lambda iid, q: got.append((iid, q)))
        app.market_refresh_item_price("i1")
        assert wait_until(lambda: bool(got), timeout=5.0)
        assert got[0][0] == "i1" and got[0][1].unit_price == 12.0
        assert calls == [({"id": "i1"}, True)]
        assert app._my_orders == []  # a price refresh does not touch the orders
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- 0.4.6: batch sell
ORDER_B = {"id": "ord1", "itemId": "i1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True}


def test_market_batch_sell_creates_orders_and_reports(wait_until, temp_data_dir, qapp):
    second = {**ORDER_B, "id": "ord2", "itemId": "i2", "platinum": 5, "quantity": 1}
    session = _Session(
        [
            _Resp(201, {"data": ORDER_B}),
            _Resp(201, {"data": second}),
            _Resp(200, {"data": [ORDER_B, second]}),
        ]
    )
    app = _account_app(temp_data_dir, session)
    try:
        progress: list[tuple] = []
        done: list = []
        notices: list[str] = []
        app.batch_progress.connect(lambda i, t, n: progress.append((i, t, n)))
        app.batch_sell_done.connect(done.append)
        app.notice.connect(notices.append)
        app.market_batch_sell(
            [
                {"item_id": "i1", "name": "A", "platinum": 8, "quantity": 2},
                {"item_id": "i2", "name": "B", "platinum": 5, "quantity": 1},
            ]
        )
        assert wait_until(lambda: bool(done) and app._orders_fetched_at is not None, timeout=8.0)
        assert [r["ok"] for r in done[0]] == [True, True]
        assert progress == [(0, 2, "A"), (1, 2, "B")]
        posts = [c for c in session.calls if c["method"] == "POST"]
        assert [
            (p["json"]["itemId"], p["json"]["platinum"], p["json"]["quantity"], p["json"]["visible"])
            for p in posts
        ] == [("i1", 8, 2, True), ("i2", 5, 1, True)]
        assert any("выставлено ордеров: 2" in n for n in notices)
        assert [o["id"] for o in app.my_sell_orders_for("i1")] == ["ord1"]
    finally:
        app.shutdown()


def test_market_batch_sell_partial_failure(wait_until, temp_data_dir, qapp):
    session = _Session(
        [
            _Resp(201, {"data": ORDER_B}),
            _Resp(400, {"error": {"request": ["app.order.error.exceededOrderLimit"]}}),
            _Resp(200, {"data": [ORDER_B]}),
        ]
    )
    app = _account_app(temp_data_dir, session)
    try:
        done: list = []
        errors: list[str] = []
        app.batch_sell_done.connect(done.append)
        app.error.connect(errors.append)
        app.market_batch_sell(
            [
                {"item_id": "i1", "name": "A", "platinum": 8, "quantity": 2},
                {"item_id": "i2", "name": "B", "platinum": 5, "quantity": 1},
            ]
        )
        assert wait_until(lambda: bool(done), timeout=8.0)
        res = done[0]
        assert res[0]["ok"] is True and res[1]["ok"] is False
        assert "лимит ордеров" in res[1]["message"]
        assert any("выставлено 1 из 2" in e for e in errors)
    finally:
        app.shutdown()


def test_market_batch_sell_forwards_rank_and_per_trade(wait_until, temp_data_dir, qapp):
    """0.8.3: batch sell forwards rank/perTrade for arcanes, keeps key out of the POST, echoes key/rank."""
    order_arc = {"id": "ordA", "itemId": "i1", "type": "sell", "platinum": 90,
                 "quantity": 1, "visible": True, "rank": 5}
    order_plain = {"id": "ordB", "itemId": "i2", "type": "sell", "platinum": 8,
                   "quantity": 2, "visible": True}
    session = _Session(
        [
            _Resp(201, {"data": order_arc}),
            _Resp(201, {"data": order_plain}),
            _Resp(400, {"error": {"request": ["app.order.error.exceededOrderLimit"]}}),
        ]
    )
    app = _account_app(temp_data_dir, session)
    try:
        progress: list[tuple] = []
        done: list = []
        notices: list[str] = []
        errors: list[str] = []
        refreshes: list[bool] = []
        app.batch_progress.connect(lambda i, t, n: progress.append((i, t, n)))
        app.batch_sell_done.connect(done.append)
        app.notice.connect(notices.append)
        app.error.connect(errors.append)
        app.refresh_my_orders = lambda quiet=False: refreshes.append(quiet)

        app.market_batch_sell(
            [
                {"item_id": "i1", "key": "i1:5", "rank": 5, "per_trade": 1,
                 "name": "Мистический Удар", "platinum": 90, "quantity": 1, "visible": True},
                {"item_id": "i2", "name": "Бёрстон Прайм: Приёмник", "platinum": 8,
                 "quantity": 2, "visible": True},
                {"item_id": "i1", "key": "i1:0", "rank": 0, "per_trade": 1,
                 "name": "Мистический Удар", "platinum": 8, "quantity": 1, "visible": True},
            ]
        )
        assert wait_until(lambda: bool(done), timeout=8.0)
        res = done[0]
        assert [r["ok"] for r in res] == [True, True, False]
        # key/rank эхом возвращаются в результат (и для ok, и для ошибки); key по умолчанию = item_id.
        assert [r["key"] for r in res] == ["i1:5", "i2", "i1:0"]
        assert [r["rank"] for r in res] == [5, None, 0]
        assert res[0]["order"] == order_arc
        assert res[2]["order"] is None and "лимит ордеров" in res[2]["message"]
        assert progress == [
            (0, 3, "Мистический Удар"),
            (1, 3, "Бёрстон Прайм: Приёмник"),
            (2, 3, "Мистический Удар"),
        ]
        posts = [c for c in session.calls if c["method"] == "POST"]
        assert len(posts) == 3 and all(c["url"].endswith("/v2/order") for c in posts)
        assert all("key" not in c["json"] for c in posts)  # key — только для UI, не в WFM
        assert posts[0]["json"] == {
            "itemId": "i1", "type": "sell", "platinum": 90, "quantity": 1,
            "visible": True, "rank": 5, "perTrade": 1,
        }
        # не-аркан: тело прежнее, без rank/perTrade/key.
        assert posts[1]["json"] == {
            "itemId": "i2", "type": "sell", "platinum": 8, "quantity": 2, "visible": True,
        }
        assert posts[2]["json"] == {
            "itemId": "i1", "type": "sell", "platinum": 8, "quantity": 1,
            "visible": True, "rank": 0, "perTrade": 1,
        }
        assert refreshes == [False]
        assert any("выставлено" in e for e in errors)
    finally:
        app.shutdown()


def test_market_refresh_prices_refreshes_only_given_items(wait_until, temp_data_dir, qapp):
    from types import SimpleNamespace

    app = _app(temp_data_dir)
    try:
        calls = []

        class _Market:
            def get_quote(self, item, force=False):
                calls.append((item, force))
                return SimpleNamespace(unit_price=12.0, platinum=12, per_trade=1)

        app.market = _Market()
        got = []
        app.item_price_updated.connect(lambda iid, q: got.append((iid, q)))
        app.market_refresh_prices(["i1", "i2", "i1"])
        assert wait_until(lambda: len(got) >= 2, timeout=5.0)
        assert [g[0] for g in got] == ["i1", "i2"]
        assert calls == [({"id": "i1"}, True), ({"id": "i2"}, True)]
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- foundry availability guard
def _apply_blueprints(app, recipes, pending) -> None:
    """Seed the app's inventory with blueprint stacks and foundry rows."""
    payload = {
        "Recipes": [
            {"ItemType": ref, "ItemCount": int(count)} for ref, count in recipes.items()
        ],
        "PendingRecipes": [
            {
                "ItemType": ref,
                "CompletionDate": {"$date": {"$numberLong": "1000000000000"}},
                "ItemId": {"$oid": f"bp-pending-{i}"},
            }
            for i, ref in enumerate(pending)
        ],
    }
    for section in FULL_INVENTORY_SECTIONS:
        payload.setdefault(section, [])
    app.snapshot = app.inventory.apply_raw_payload(payload, "test")


def _blueprint_pair(app):
    mirage = app.catalog.get_item_by_slug("mirage_prime_blueprint")
    ember = app.catalog.get_item_by_slug("ember_prime_blueprint")
    _apply_blueprints(
        app, {mirage["game_ref"]: 2, ember["game_ref"]: 1}, [mirage["game_ref"], ember["game_ref"]]
    )
    return mirage, ember


def test_market_create_sell_order_rejects_pending_only_blueprint(wait_until, temp_data_dir, qapp):
    session = _Session([_Resp(201, {"data": ORDER_B}), _Resp(200, {"data": [ORDER_B]})])
    app = _account_app(temp_data_dir, session)
    try:
        _mirage, ember = _blueprint_pair(app)
        errors: list[str] = []
        actions: list[tuple] = []
        app.error.connect(errors.append)
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        app.market_create_sell_order(ember["id"], 8, 1)

        assert actions and actions[0][0] == "create" and actions[0][1] is False
        assert "недостаточно" in actions[0][2]
        assert errors and "недостаточно" in errors[0]
        assert session.calls == []  # rejected before any network call
    finally:
        app.shutdown()


def test_market_create_sell_order_clamps_quantity_to_available(wait_until, temp_data_dir, qapp):
    session = _Session(
        [
            _Resp(201, {"data": {**ORDER_B, "quantity": 1}}),
            _Resp(200, {"data": [{**ORDER_B, "quantity": 1}]}),
        ]
    )
    app = _account_app(temp_data_dir, session)
    try:
        mirage, _ember = _blueprint_pair(app)
        actions: list[tuple] = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        app.market_create_sell_order(mirage["id"], 8, 2)  # raw 2, one is in the foundry

        assert wait_until(lambda: bool(actions) and app._orders_fetched_at is not None, timeout=5.0)
        assert actions[0] == ("create", True, "")
        posts = [c for c in session.calls if c["method"] == "POST"]
        assert len(posts) == 1
        assert posts[0]["json"]["itemId"] == mirage["id"]
        assert posts[0]["json"]["quantity"] == 1  # clamped from 2 to available 1
    finally:
        app.shutdown()


def test_market_batch_sell_clamps_spare_and_skips_pending_only(wait_until, temp_data_dir, qapp):
    session = _Session(
        [
            _Resp(201, {"data": {**ORDER_B, "quantity": 1}}),
            _Resp(200, {"data": [{**ORDER_B, "quantity": 1}]}),
        ]
    )
    app = _account_app(temp_data_dir, session)
    try:
        mirage, ember = _blueprint_pair(app)
        done: list = []
        errors: list[str] = []
        app.batch_sell_done.connect(done.append)
        app.error.connect(errors.append)

        app.market_batch_sell(
            [
                {"item_id": mirage["id"], "name": "Mirage BP", "platinum": 8,
                 "quantity": 2, "visible": True},
                {"item_id": ember["id"], "name": "Ember BP", "platinum": 8,
                 "quantity": 1, "visible": True},
            ]
        )

        assert wait_until(lambda: bool(done) and app._orders_fetched_at is not None, timeout=8.0)
        results = done[0]
        assert [r["ok"] for r in results] == [True, False]
        assert "недостаточно" in results[1]["message"]
        posts = [c for c in session.calls if c["method"] == "POST"]
        assert len(posts) == 1  # pending-only line never reaches WFM
        assert posts[0]["json"]["itemId"] == mirage["id"]
        assert posts[0]["json"]["quantity"] == 1  # clamped from 2 to available 1
        assert any("выставлено 1 из 2" in e for e in errors)
    finally:
        app.shutdown()


def test_ledgerx_view_keeps_pending_multiplicity_and_clamps_sale(
    wait_until, temp_data_dir, qapp
):
    session = _Session(
        [
            _Resp(201, {"data": {**ORDER_B, "quantity": 1}}),
            _Resp(200, {"data": [{**ORDER_B, "quantity": 1}]}),
        ]
    )
    app = _account_app(temp_data_dir, session)
    try:
        mirage = app.catalog.get_item_by_slug("mirage_prime_blueprint")
        ember = app.catalog.get_item_by_slug("ember_prime_blueprint")
        mref, eref = mirage["game_ref"], ember["game_ref"]
        payload = {
            "Recipes": [
                {"ItemType": mref, "ItemCount": 3},
                {"ItemType": eref, "ItemCount": 1},
            ],
            "PendingRecipes": [
                {"ItemType": mref, "CompletionDate": {"$date": {"$numberLong": "1000000000000"}},
                 "ItemId": {"$oid": "m1"}},
                {"ItemType": mref, "CompletionDate": {"$date": {"$numberLong": "1000000000000"}},
                 "ItemId": {"$oid": "m2"}},
                {"ItemType": eref, "CompletionDate": {"$date": {"$numberLong": "1000000000000"}},
                 "ItemId": {"$oid": "e1"}},
            ],
        }
        for section in FULL_INVENTORY_SECTIONS:
            payload.setdefault(section, [])
        app.config.inventory_mode = "ledgerx"
        app._apply_inventory(payload, "test")  # AlecaFrame shadow + LedgerX snapshot
        app._apply_inventory_view()  # LedgerX view replaces inventory.snapshot

        view = app.inventory.load_snapshot()
        assert view.source == "ledgerx"
        assert view.stacks[mref] == 3 and view.stacks[eref] == 1
        assert view.pending_counts == {mref: 2, eref: 1}
        assert view.available_count(mref) == 1
        assert view.available_count(eref) == 0
        marks = app.inventory.marks_for_item(mirage["id"])
        assert marks.owned is True and marks.owned_count == 1 and marks.in_foundry is True
        ember_marks = app.inventory.marks_for_item(ember["id"])
        assert ember_marks.owned is False and ember_marks.owned_count == 0
        assert ember_marks.in_foundry is True
        assert app._sellable_quantity(mirage["id"]) == 1
        assert app._sellable_quantity(ember["id"]) == 0

        app.market_batch_sell(
            [
                {"item_id": mirage["id"], "name": "Mirage BP", "platinum": 8,
                 "quantity": 3, "visible": True},
                {"item_id": ember["id"], "name": "Ember BP", "platinum": 8,
                 "quantity": 1, "visible": True},
            ]
        )
        assert wait_until(lambda: app._orders_fetched_at is not None, timeout=8.0)
        posts = [c for c in session.calls if c["method"] == "POST"]
        assert len(posts) == 1
        assert posts[0]["json"]["itemId"] == mirage["id"]
        assert posts[0]["json"]["quantity"] == 1  # never 3 (or 2) raw copies
        assert app.ledger.state()["stack"][mref] == 3  # LedgerX raw state untouched
    finally:
        app.shutdown()
