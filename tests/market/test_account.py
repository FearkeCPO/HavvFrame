"""0.4.0: Warframe.Market account — sign-in (v1 auth), token store, own orders (read-only)."""
from __future__ import annotations

import sys

import pytest

from conftest import FakeResponse, FakeSession

from havvframe.market.account import (
    MarketAccount,
    MarketAccountError,
    TokenStore,
    dpapi_available,
    dpapi_protect,
    dpapi_unprotect,
    order_is_visible,
    order_item_id,
    order_type,
    parse_orders,
)

SIGNIN_OK = FakeResponse(
    200,
    {"payload": {"user": {"id": "u1", "ingameName": "Tenno", "platform": "pc", "verified": True}}},
    headers={"Authorization": "JWT tok-1"},
)
ME_OK = FakeResponse(200, {"data": {"id": "u1", "ingameName": "Tenno", "verified": True}})


def _account(tmp_path, responses):
    session = FakeSession(responses)
    acc = MarketAccount(store=TokenStore(tmp_path / "market_account.dat"), session=session)
    return acc, session


# --------------------------------------------------------------------------- DPAPI / token store
def test_dpapi_roundtrip():
    if not dpapi_available():
        pytest.skip("DPAPI is Windows-only")
    blob = dpapi_protect(b"hello-tenno")
    assert blob != b"hello-tenno"
    assert dpapi_unprotect(blob) == b"hello-tenno"


def test_token_store_roundtrip_and_no_plaintext(tmp_path):
    path = tmp_path / "market_account.dat"
    store = TokenStore(path)
    assert store.load() == {}
    state = {"token": "secret-jwt-123", "user": {"ingame_name": "Tenno"}, "device_id": "dev-1"}
    assert store.save(state) is True
    raw = path.read_bytes()
    assert raw.startswith(TokenStore.MAGIC)
    assert b"secret-jwt-123" not in raw  # DPAPI-protected, not plaintext
    assert store.load() == state
    store.clear()
    assert store.load() == {}
    assert not path.exists()


# --------------------------------------------------------------------------- sign-in
def test_signin_uses_v1_flow_and_saves_token(tmp_path):
    acc, session = _account(tmp_path, [SIGNIN_OK, ME_OK])

    user = acc.signin("tenno@example.com", "hunter2")

    assert user.get("ingame_name") == "Tenno"
    assert acc.is_logged_in is True
    assert acc.token == "tok-1"
    # call 1: POST /v1/auth/signin with the literal `Authorization: JWT` header
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/v1/auth/signin")
    assert call["headers"]["Authorization"] == "JWT"
    body = call["json"]
    assert body["auth_type"] == "header"
    assert body["email"] == "tenno@example.com"
    assert body["password"] == "hunter2"
    assert body["device_id"] == acc.device_id
    # call 2: /v2/me with Bearer
    me = session.calls[1]
    assert me["url"].endswith("/v2/me")
    assert me["headers"]["Authorization"] == "Bearer tok-1"

    # the token survives a restart (new account object, same store, no network)
    again = MarketAccount(store=TokenStore(tmp_path / "market_account.dat"), session=FakeSession([]))
    assert again.is_logged_in is True
    assert again.token == "tok-1"
    assert again.user is not None and again.user.get("ingame_name") == "Tenno"


def test_signin_password_never_written_to_disk(tmp_path):
    acc, _session = _account(tmp_path, [SIGNIN_OK, ME_OK])
    acc.signin("tenno@example.com", "hunter2")
    raw = (tmp_path / "market_account.dat").read_bytes()
    assert b"hunter2" not in raw and b"tenno@example.com" not in raw


def test_token_rotation_is_saved(tmp_path):
    session = FakeSession(
        [
            SIGNIN_OK,
            FakeResponse(
                200,
                {"data": {"id": "u1", "ingameName": "Tenno"}},
                headers={"Authorization": "Bearer tok-2"},
            ),
        ]
    )
    acc = MarketAccount(store=TokenStore(tmp_path / "a.dat"), session=session)
    acc.signin("e@x.y", "pw")
    assert acc.token == "tok-2"  # rotated by the /v2/me response header
    assert TokenStore(tmp_path / "a.dat").load().get("token") == "tok-2"


def test_signin_wrong_password_is_a_friendly_error(tmp_path):
    acc, _session = _account(tmp_path, [FakeResponse(401, {"error": "unauthorized"})])
    with pytest.raises(MarketAccountError) as excinfo:
        acc.signin("e@x.y", "wrong")
    assert excinfo.value.code == "unauthorized"
    assert "неверный email или пароль" in str(excinfo.value)
    assert acc.is_logged_in is False


def test_signin_cloudflare_403_is_explained(tmp_path):
    acc, _session = _account(tmp_path, [FakeResponse(403, text="<html>Just a moment...</html>")])
    with pytest.raises(MarketAccountError) as excinfo:
        acc.signin("e@x.y", "pw")
    assert excinfo.value.code == "forbidden"
    assert "Cloudflare" in str(excinfo.value)


def test_signin_requires_email_and_password(tmp_path):
    acc, session = _account(tmp_path, [])
    with pytest.raises(MarketAccountError):
        acc.signin("", "pw")
    with pytest.raises(MarketAccountError):
        acc.signin("e@x.y", "")
    assert session.calls == []


def test_network_error_is_wrapped(tmp_path):
    acc, _session = _account(tmp_path, [RuntimeError("boom")])
    with pytest.raises(MarketAccountError) as excinfo:
        acc.signin("e@x.y", "pw")
    assert "Не удалось связаться" in str(excinfo.value)


# --------------------------------------------------------------------------- own orders (read-only)
def _logged_in(tmp_path, responses):
    store = TokenStore(tmp_path / "a.dat")
    store.save({"token": "tok-1", "user": {"ingame_name": "Tenno"}, "device_id": "dev-1"})
    session = FakeSession(responses)
    return MarketAccount(store=store, session=session), session


def test_my_orders_uses_bearer_and_parses(tmp_path):
    payload = {
        "data": [
            {"id": "o1", "itemId": "i1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True},
            {"id": "o2", "itemId": "i2", "type": "buy", "platinum": 5, "quantity": 1, "visible": False},
            {"id": "o3", "itemId": "i3", "type": "sell", "platinum": 3, "quantity": 1, "visible": False, "rank": 5},
        ]
    }
    acc, session = _logged_in(tmp_path, [FakeResponse(200, payload)])
    orders = acc.my_orders()
    assert [o["id"] for o in orders] == ["o1", "o2", "o3"]
    call = session.calls[0]
    assert call["url"].endswith("/v2/orders/my")
    assert call["headers"]["Authorization"] == "Bearer tok-1"


def test_my_orders_unauthorized(tmp_path):
    acc, _session = _logged_in(tmp_path, [FakeResponse(401, {})])
    with pytest.raises(MarketAccountError) as excinfo:
        acc.my_orders()
    assert excinfo.value.code == "unauthorized"
    assert "сессия истекла" in str(excinfo.value)


def test_my_orders_requires_login(tmp_path):
    acc, session = _account(tmp_path, [])
    with pytest.raises(MarketAccountError) as excinfo:
        acc.my_orders()
    assert excinfo.value.code == "not_logged_in"
    assert session.calls == []


def test_parse_orders_and_order_helpers():
    assert parse_orders({"data": [{"id": "a"}, "junk", {"id": "b"}]}) == [{"id": "a"}, {"id": "b"}]
    assert parse_orders({"data": {"orders": [{"id": "c"}]}}) == [{"id": "c"}]
    assert parse_orders(None) == [] and parse_orders({"data": None}) == []
    order = {"itemId": "i1", "type": "sell", "visible": False}
    assert order_item_id(order) == "i1" and order_type(order) == "sell"
    assert order_is_visible(order) is False
    assert order_is_visible({"itemId": "i1"}) is True


# --------------------------------------------------------------------------- paste-a-token fallback
def test_login_with_token_validates_via_me(tmp_path):
    acc, session = _account(tmp_path, [FakeResponse(200, {"data": {"id": "u1", "ingameName": "Tenno"}})])
    user = acc.login_with_token("JWT browser-token-7")
    assert user.get("ingame_name") == "Tenno"
    assert acc.token == "browser-token-7"
    assert session.calls[0]["headers"]["Authorization"] == "Bearer browser-token-7"
    assert TokenStore(tmp_path / "market_account.dat").load().get("token") == "browser-token-7"


def test_login_with_token_rejects_bad_token(tmp_path):
    acc, _session = _account(tmp_path, [FakeResponse(401, {})])
    with pytest.raises(MarketAccountError):
        acc.login_with_token("bad-token")
    assert acc.is_logged_in is False
    assert TokenStore(tmp_path / "market_account.dat").load().get("token") in (None, "")


# --------------------------------------------------------------------------- sign-out
def test_signout_posts_and_forgets_token(tmp_path):
    store = TokenStore(tmp_path / "a.dat")
    store.save({"token": "tok-1", "user": {"ingame_name": "Tenno"}, "device_id": "dev-1"})
    session = FakeSession([FakeResponse(200, {"payload": {}})])
    acc = MarketAccount(store=store, session=session)
    acc.signout()
    assert acc.is_logged_in is False and acc.user is None
    call = session.calls[0]
    assert call["method"] == "POST" and call["url"].endswith("/v1/auth/signout")
    assert call["headers"]["Authorization"] == "JWT tok-1"
    again = MarketAccount(store=store, session=FakeSession([]))
    assert again.is_logged_in is False
    assert again.device_id == "dev-1"  # the device id is kept across logouts
