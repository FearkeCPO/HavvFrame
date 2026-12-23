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
    parse_orders_strict,
    validate_orders_list,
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


# --------------------------------------------------------------------------- 0.4.3: write ops
def _write_account(tmp_path, responses):
    store = TokenStore(tmp_path / "a.dat")
    store.save({"token": "tok-1", "user": {"ingame_name": "Tenno"}, "device_id": "dev-1"})
    session = FakeSession(responses)
    return MarketAccount(store=store, session=session), session


def test_create_sell_order_posts_v2_order_and_returns_data(tmp_path):
    order = {"id": "ord1", "itemId": "i1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True}
    acc, session = _write_account(tmp_path, [FakeResponse(201, {"data": order})])
    got = acc.create_sell_order("i1", 8, 2)
    assert got == order
    call = session.calls[0]
    assert call["method"] == "POST" and call["url"].endswith("/v2/order")
    assert call["headers"]["Authorization"] == "Bearer tok-1"
    assert call["json"] == {
        "itemId": "i1", "type": "sell", "platinum": 8, "quantity": 2, "visible": True,
    }


def test_create_sell_order_optional_rank_and_per_trade(tmp_path):
    acc, session = _write_account(tmp_path, [FakeResponse(201, {"data": {"id": "o"}})])
    acc.create_sell_order("i1", 60, 12, rank=5, per_trade=6)
    body = session.calls[0]["json"]
    assert body["rank"] == 5 and body["perTrade"] == 6 and body["visible"] is True
    # 0.8.3: per_trade=1 is sent explicitly (arcanes are bulk-tradable, our orders are per-unit).
    acc, session = _write_account(tmp_path / "b", [FakeResponse(201, {"data": {"id": "o"}})])
    acc.create_sell_order("i1", 8, 1, per_trade=1)
    assert session.calls[0]["json"] == {
        "itemId": "i1", "type": "sell", "platinum": 8, "quantity": 1,
        "visible": True, "perTrade": 1,
    }
    # without per_trade the key is absent (old callers unchanged).
    acc, session = _write_account(tmp_path / "c", [FakeResponse(201, {"data": {"id": "o"}})])
    acc.create_sell_order("i1", 8, 1)
    assert session.calls[0]["json"] == {
        "itemId": "i1", "type": "sell", "platinum": 8, "quantity": 1, "visible": True,
    }


def test_create_sell_order_arcane_rank_per_trade_one(tmp_path):
    """0.8.3: arcane order — rank + perTrade:1 in one POST body; rank-only/rankless stay valid."""
    acc, session = _write_account(tmp_path, [FakeResponse(201, {"data": {"id": "o"}})])
    acc.create_sell_order("i1", 90, 1, rank=5, per_trade=1)
    assert session.calls[0]["json"] == {
        "itemId": "i1", "type": "sell", "platinum": 90, "quantity": 1,
        "visible": True, "rank": 5, "perTrade": 1,
    }
    acc, session = _write_account(tmp_path / "b", [FakeResponse(201, {"data": {"id": "o"}})])
    acc.create_sell_order("i1", 8, 1, rank=0)
    body = session.calls[0]["json"]
    assert body["rank"] == 0 and "perTrade" not in body


def test_create_sell_order_quantity_not_divisible(tmp_path):
    """0.8.3: per_trade>1 validates quantity BEFORE any POST; divisible quantity passes."""
    acc, session = _write_account(tmp_path / "bad", [])
    with pytest.raises(MarketAccountError) as ei:
        acc.create_sell_order("i1", 60, 5, per_trade=6)
    assert str(ei.value) == "Количество должно делиться на размер пачки."
    assert ei.value.code == "app.form.quantityShouldBeDivisibleByPerTrade"
    assert session.calls == []  # no HTTP call on validation error

    acc, session = _write_account(tmp_path / "ok", [FakeResponse(201, {"data": {"id": "o"}})])
    acc.create_sell_order("i1", 60, 12, rank=5, per_trade=6)
    body = session.calls[0]["json"]
    assert body["quantity"] == 12 and body["perTrade"] == 6 and body["rank"] == 5


def test_create_sell_order_errors_are_mapped(tmp_path):
    acc, _s = _write_account(tmp_path, [FakeResponse(400, {"error": {"inputs": {"platinum": "app.field.tooSmall"}}})])
    with pytest.raises(MarketAccountError) as ei:
        acc.create_sell_order("i1", 0, 1)
    assert "Слишком маленькое" in str(ei.value)
    assert ei.value.code == "app.field.tooSmall"

    acc, _s = _write_account(tmp_path / "b", [FakeResponse(400, {"error": {"request": ["app.order.error.exceededOrderLimit"]}})])
    with pytest.raises(MarketAccountError) as ei:
        acc.create_sell_order("i1", 8, 1)
    assert "лимит ордеров" in str(ei.value)

    acc, _s = _write_account(tmp_path / "c", [FakeResponse(400, {"error": {"request": ["app.auth.user.notVerified"]}})])
    with pytest.raises(MarketAccountError) as ei:
        acc.create_sell_order("i1", 8, 1)
    assert "подтверждён" in str(ei.value)

    acc, _s = _write_account(tmp_path / "d", [FakeResponse(401, {"error": {"request": ["app.jwt.invalid"]}})])
    with pytest.raises(MarketAccountError) as ei:
        acc.create_sell_order("i1", 8, 1)
    assert "Сессия истекла" in str(ei.value)

    # 0.8.3: unsupported field value (e.g. bad arcane rank) is mapped to a human message.
    acc, _s = _write_account(
        tmp_path / "e",
        [FakeResponse(400, {"error": {"inputs": {"rank": "app.field.unsupportedValue"}}})],
    )
    with pytest.raises(MarketAccountError) as ei:
        acc.create_sell_order("i1", 8, 1, rank=99, per_trade=1)
    assert "Недопустимое значение поля." in str(ei.value)


def test_create_sell_order_requires_login(tmp_path):
    acc, session = _account(tmp_path, [])
    with pytest.raises(MarketAccountError) as ei:
        acc.create_sell_order("i1", 8, 1)
    assert ei.value.code == "not_logged_in"
    assert session.calls == []


def test_update_order_patches_price_quantity_visible(tmp_path):
    acc, session = _write_account(tmp_path, [FakeResponse(200, {"data": {"id": "ord1", "platinum": 7}})])
    got = acc.update_order("ord1", platinum=7, quantity=2, visible=False)
    assert got["platinum"] == 7
    call = session.calls[0]
    assert call["method"] == "PATCH" and call["url"].endswith("/v2/order/ord1")
    assert call["json"] == {"platinum": 7, "quantity": 2, "visible": False}


def test_set_order_visible_sends_patch(tmp_path):
    acc, session = _write_account(tmp_path, [FakeResponse(200, {"data": {"id": "ord1", "visible": False}})])
    acc.set_order_visible("ord1", False)
    assert session.calls[0]["method"] == "PATCH"
    assert session.calls[0]["json"] == {"visible": False}


def test_delete_order_deletes_and_treats_404_as_gone(tmp_path):
    acc, session = _write_account(tmp_path, [FakeResponse(200, {"data": {"id": "ord1"}})])
    assert acc.delete_order("ord1")["id"] == "ord1"
    call = session.calls[0]
    assert call["method"] == "DELETE" and call["url"].endswith("/v2/order/ord1")

    acc, _s = _write_account(tmp_path / "b", [FakeResponse(404, {"error": {"request": ["app.order.notFound"]}})])
    assert acc.delete_order("ord1") == {"already_gone": True, "id": "ord1"}


def test_delete_order_other_errors_raise(tmp_path):
    acc, _s = _write_account(tmp_path, [FakeResponse(500, {"error": {"request": ["app.errors.forbidden"]}})])
    with pytest.raises(MarketAccountError):
        acc.delete_order("ord1")


def test_error_helpers_tolerate_shapes():
    from havvframe.market.account import error_codes, error_message

    assert error_codes({"error": {"request": ["app.order.notFound"]}}) == ["app.order.notFound"]
    assert error_codes({"error": {"inputs": {"platinum": "app.field.tooSmall"}}}) == ["app.field.tooSmall"]
    assert error_codes({"error": "app.errors.forbidden"}) == ["app.errors.forbidden"]
    assert error_codes(None) == [] and error_codes({"data": 1}) == []
    assert "Сессия истекла" in error_message({"error": {"request": ["app.errors.unauthorized"]}})
    assert error_message({"error": {"request": ["app.unknown.code"]}}) == ""


# --------------------------------------------------------------------------- stage 6: strict own-orders
def _valid_order(**extra):
    order = {
        "id": "o1",
        "itemId": "i1",
        "type": "sell",
        "platinum": 8,
        "quantity": 2,
        "visible": True,
    }
    order.update(extra)
    return order


def test_parse_orders_strict_accepts_documented_shape_and_optional_fields():
    payload = {
        "data": [
            _valid_order(),
            # legal optional fields missing (visible, rank, perTrade, timestamps)
            {"id": "o2", "itemId": "i2", "type": "buy", "platinum": 5, "quantity": 1},
            _valid_order(
                id="o3", type="sell", rank=5, perTrade=1, visible=False,
                createdAt="2026-01-01T00:00:00Z", updatedAt="2026-01-02T00:00:00Z",
                extra_field="ignored",
            ),
            _valid_order(id="o4", platinum=0, perTrade=None, rank=None, visible=None),
            {"id": "o5", "item_id": "i5", "type": "sell", "platinum": 1, "quantity": 1},
        ]
    }
    orders = parse_orders_strict(payload)
    assert [o["id"] for o in orders] == ["o1", "o2", "o3", "o4", "o5"]
    assert orders[1]["type"] == "buy" and "visible" not in orders[1]
    assert orders[2]["rank"] == 5 and orders[2]["perTrade"] == 1
    assert orders[4]["itemId"] == "i5"


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"data": None},
        {"data": {}},
        {"data": "orders"},
        {"data": {"orders": [_valid_order()]}},
        {"orders": [_valid_order()]},
        {},
        {"data": [_valid_order(), "junk"]},
        {"data": [_valid_order(), None]},
        {"data": [_valid_order(), _valid_order()]},  # duplicate id
    ],
)
def test_parse_orders_strict_rejects_bad_envelope_or_records(payload):
    with pytest.raises(MarketAccountError) as excinfo:
        parse_orders_strict(payload)
    assert excinfo.value.code == "bad_orders"


@pytest.mark.parametrize(
    "change",
    [
        {"id": ""},
        {"id": None},
        {"id": True},
        {"type": "swap"},
        {"type": None},
        {"itemId": ""},
        {"itemId": None},
        {"quantity": 0},
        {"quantity": -1},
        {"quantity": "2"},
        {"quantity": 2.0},
        {"quantity": True},
        {"platinum": "8"},
        {"platinum": -1},
        {"platinum": None},
        {"platinum": False},
        {"visible": "yes"},
        {"visible": 1},
        {"rank": -1},
        {"rank": "5"},
        {"rank": True},
        {"perTrade": 0},
        {"perTrade": -2},
        {"perTrade": "6"},
        {"createdAt": 123},
        {"updatedAt": 1.5},
    ],
)
def test_parse_orders_strict_rejects_invalid_field_types(change):
    with pytest.raises(MarketAccountError) as excinfo:
        parse_orders_strict({"data": [_valid_order(**change)]})
    assert excinfo.value.code == "bad_orders"


def test_validate_orders_list_is_strict_for_non_lists():
    for bad in (None, {}, "x", 3, (_valid_order(),)):
        with pytest.raises(MarketAccountError):
            validate_orders_list(bad)
    assert validate_orders_list([]) == []
    assert validate_orders_list([_valid_order()])[0]["quantity"] == 2


@pytest.mark.parametrize(
    "body",
    [
        {"data": {}},
        {"data": None},
        {"data": [{"id": "o1"}]},
        {"data": [{"id": "o1", "itemId": "i1", "type": "sell", "quantity": 2}]},
        {"data": [_valid_order(), {"id": "o2", "type": "sell"}]},
        {"payload": []},
        [],
        None,
    ],
)
def test_my_orders_malformed_payload_raises_instead_of_empty_success(tmp_path, body):
    acc, _session = _logged_in(tmp_path, [FakeResponse(200, body)])
    with pytest.raises(MarketAccountError) as excinfo:
        acc.my_orders()
    assert excinfo.value.code == "bad_orders"


def test_my_orders_empty_data_list_is_a_valid_empty_success(tmp_path):
    acc, _session = _logged_in(tmp_path, [FakeResponse(200, {"data": []})])
    assert acc.my_orders() == []
