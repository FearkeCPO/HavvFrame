"""0.4.0: Warframe.Market account in the app — sign-in, own orders (read-only), badges."""
from __future__ import annotations

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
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
