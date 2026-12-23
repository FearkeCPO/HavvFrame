"""Warframe.Market account (0.4.0): sign-in and own orders — read-only.

The public price client (:mod:`havvframe.market.client`) only does anonymous GETs.
This module adds the *account* side, exactly as researched in
``docs/dev/market_api_research.md``:

* sign-in for third-party apps: ``POST /v1/auth/signin`` with
  ``{"auth_type": "header", "email", "password", "device_id"}`` and the literal
  ``Authorization: JWT`` request header; the JWT comes back in the
  ``Authorization: JWT <token>`` **response** header;
* the v1 JWT is then sent to ``/v2/*`` as ``Authorization: Bearer <token>``;
* Warframe.Market rotates the token in the ``Authorization`` response header —
  every new token is saved;
* ``GET /v2/me`` validates the session, ``GET /v2/orders/my`` lists own orders
  (both visible and hidden);
* a JWT from the browser (the ``JWT`` cookie on warframe.market) can be pasted as
  a fallback when Cloudflare blocks a scripted sign-in.

0.4.0 is **read-only**: no order is created, changed or deleted here.

Privacy: the password is never stored or logged.  Only the JWT and the
non-secret ``device_id`` are kept, DPAPI-protected for the current Windows user,
in ``%LOCALAPPDATA%\\HavvFrame\\market_account.dat``.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from urllib.parse import quote as urlquote

import requests

from ..core import paths
from .client import API_BASE, USER_AGENT

log = logging.getLogger(__name__)

__all__ = [
    "MarketAccount",
    "MarketAccountError",
    "TokenStore",
    "dpapi_available",
    "dpapi_protect",
    "dpapi_unprotect",
    "error_codes",
    "error_message",
    "parse_orders",
    "parse_orders_strict",
    "validate_orders_list",
]


class MarketAccountError(RuntimeError):
    """User-facing sign-in / own-orders failure (message is safe to show)."""

    def __init__(self, message: str, *, code: str = "error") -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# DPAPI (Windows Data Protection API): encrypt for the current Windows user.
# ---------------------------------------------------------------------------
def dpapi_available() -> bool:
    return sys.platform == "win32"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _data_blob(data: bytes) -> tuple[_DATA_BLOB, Any]:
    buf = ctypes.create_string_buffer(data, max(1, len(data)))
    return _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _crypt32() -> Any:
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_wchar_p,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = ctypes.c_int
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = ctypes.c_int
    return crypt32


def _local_free(ptr: Any) -> None:
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(ptr)
    except Exception:  # pragma: no cover - best effort
        pass


def dpapi_protect(data: bytes) -> bytes:
    """Encrypt ``data`` for the current Windows user (raises OSError otherwise)."""
    if not dpapi_available():
        raise OSError("DPAPI is Windows-only")
    blob_in, _buf = _data_blob(data)
    blob_out = _DATA_BLOB()
    ok = _crypt32().CryptProtectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        raise OSError("CryptProtectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        _local_free(blob_out.pbData)


def dpapi_unprotect(data: bytes) -> bytes:
    """Decrypt bytes produced by :func:`dpapi_protect`."""
    if not dpapi_available():
        raise OSError("DPAPI is Windows-only")
    blob_in, _buf = _data_blob(data)
    blob_out = _DATA_BLOB()
    ok = _crypt32().CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        _local_free(blob_out.pbData)


# ---------------------------------------------------------------------------
# Token store (DPAPI blob)
# ---------------------------------------------------------------------------
class TokenStore:
    """Persist ``{"token", "user", "device_id"}`` in a DPAPI-protected file."""

    MAGIC = b"HVF1"

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        try:
            raw = self.path.read_bytes()
        except OSError:
            return {}
        if not raw.startswith(self.MAGIC):
            return {}
        body = raw[len(self.MAGIC) :]
        try:
            if dpapi_available():
                plain = dpapi_unprotect(body)
            else:  # pragma: no cover - non-Windows dev hosts
                plain = body
            data = json.loads(plain.decode("utf-8"))
        except Exception:
            return {}
        return dict(data) if isinstance(data, Mapping) else {}

    def save(self, state: Mapping[str, Any]) -> bool:
        try:
            plain = json.dumps(dict(state), ensure_ascii=False).encode("utf-8")
            blob = dpapi_protect(plain) if dpapi_available() else plain
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + f".tmp-{os.getpid()}")
            tmp.write_bytes(self.MAGIC + blob)
            os.replace(tmp, self.path)
            return True
        except Exception:
            log.debug("market account store write failed", exc_info=True)
            return False

    def clear(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _header(headers: Any, name: str) -> Optional[str]:
    """Case-insensitive header lookup for dict / requests CaseInsensitiveDict."""
    if headers is None:
        return None
    try:
        value = headers.get(name)
    except Exception:
        value = None
    if value is not None:
        return str(value)
    try:
        for key, val in headers.items():
            if str(key).lower() == name.lower():
                return str(val)
    except Exception:
        pass
    return None


def _token_from_header(value: Any) -> str:
    """``JWT abc`` / ``Bearer abc`` / ``abc`` -> ``abc``."""
    text = str(value or "").strip()
    if not text:
        return ""
    parts = text.split(None, 1)
    if len(parts) == 2 and parts[0].lower() in ("jwt", "bearer"):
        return parts[1].strip()
    return text


def _token_from_body(payload: Any) -> str:
    """Fallback: some responses carry the token in the JSON body."""
    if not isinstance(payload, Mapping):
        return ""
    for container in (payload.get("payload"), payload.get("data"), payload):
        if isinstance(container, Mapping):
            for key in ("token", "accessToken", "jwt"):
                val = container.get(key)
                if isinstance(val, str) and val.strip():
                    return _token_from_header(val)
    return ""


def _slim_user(user: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only non-sensitive profile fields we actually display."""
    out: dict[str, Any] = {}
    for key in ("id", "slug", "platform", "verified", "banned", "premium"):
        if user.get(key) is not None:
            out[key] = user.get(key)
    name = user.get("ingameName") or user.get("ingame_name") or user.get("name")
    if name:
        out["ingame_name"] = str(name)
    return out


def _user_from(payload: Any) -> dict[str, Any]:
    """Extract the user object from ``/v1/auth/signin`` or ``/v2/me`` payload."""
    if not isinstance(payload, Mapping):
        return {}
    for key in ("payload", "data"):
        node = payload.get(key)
        if not isinstance(node, Mapping):
            continue
        user = node.get("user")
        if isinstance(user, Mapping):
            return _slim_user(user)
        if key == "data" and any(k in node for k in ("ingameName", "ingame_name", "id")):
            return _slim_user(node)
    return {}


def parse_orders(payload: Any) -> list[dict[str, Any]]:
    """``GET /v2/orders/my`` payload -> list of order dicts (tolerant to shapes)."""
    data: Any = payload.get("data") if isinstance(payload, Mapping) else payload
    if isinstance(data, Mapping):
        data = data.get("orders") or data.get("items") or []
    if not isinstance(data, list):
        return []
    return [dict(o) for o in data if isinstance(o, Mapping)]


def _strict_order(raw: Any, index: int) -> dict[str, Any]:
    """Validate ONE own-order record; raise ``MarketAccountError`` when malformed."""
    where = f"запись #{index + 1}"

    def bad(reason: str) -> MarketAccountError:
        return MarketAccountError(
            f"Warframe.Market вернул некорректный список ордеров ({where}: {reason}).",
            code="bad_orders",
        )

    if not isinstance(raw, Mapping):
        raise bad("не объект")
    oid = raw.get("id")
    if isinstance(oid, bool) or not isinstance(oid, (str, int)) or not str(oid).strip():
        raise bad("id")
    kind = raw.get("type")
    if kind not in ("sell", "buy"):
        raise bad("type")
    iid = raw.get("itemId")
    if iid is None:
        iid = raw.get("item_id")
    if not isinstance(iid, str) or not iid.strip():
        raise bad("itemId")
    qty = raw.get("quantity")
    if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
        raise bad("quantity")
    platinum = raw.get("platinum")
    if isinstance(platinum, bool) or not isinstance(platinum, int) or platinum < 0:
        raise bad("platinum")
    visible = raw.get("visible")
    if visible is not None and not isinstance(visible, bool):
        raise bad("visible")
    rank = raw.get("rank")
    if rank is not None and (
        isinstance(rank, bool) or not isinstance(rank, int) or rank < 0
    ):
        raise bad("rank")
    per_trade = raw.get("perTrade")
    if per_trade is None:
        per_trade = raw.get("per_trade")
    if per_trade is not None and (
        isinstance(per_trade, bool) or not isinstance(per_trade, int) or per_trade < 1
    ):
        raise bad("perTrade")
    for key in ("createdAt", "updatedAt"):
        value = raw.get(key)
        if value is not None and not isinstance(value, str):
            raise bad(key)
    order = dict(raw)
    order["id"] = str(oid)
    order["itemId"] = iid.strip()
    order["quantity"] = qty
    order["platinum"] = platinum
    if visible is not None:
        order["visible"] = visible
    if rank is not None:
        order["rank"] = rank
    if per_trade is not None:
        order["perTrade"] = per_trade
    return order


def validate_orders_list(orders: Any) -> list[dict[str, Any]]:
    """Strictly validate a **full** own-orders list (the only basis for a diff).

    Any malformed record, unexpected shape or duplicate id raises instead of
    degrading to an empty/partial list — an empty success would otherwise look
    like «all my orders disappeared».
    """
    if not isinstance(orders, list):
        raise MarketAccountError(
            "Warframe.Market вернул некорректный список ордеров.", code="bad_orders"
        )
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(orders):
        order = _strict_order(raw, index)
        oid = str(order["id"])
        if oid in seen:
            raise MarketAccountError(
                f"Warframe.Market вернул список с повторяющимся ордером ({oid}).",
                code="bad_orders",
            )
        seen.add(oid)
        out.append(order)
    return out


def parse_orders_strict(payload: Any) -> list[dict[str, Any]]:
    """``GET /v2/orders/my`` payload -> validated orders or ``MarketAccountError``.

    The documented v2 shape is ``{"data": Order[]}`` (hidden orders included).
    Anything else — ``data`` missing/not a list, a non-object record, wrong field
    types, duplicates — is an error, never an empty success.
    """
    if not isinstance(payload, Mapping) or "data" not in payload:
        raise MarketAccountError(
            "Warframe.Market вернул некорректный ответ списка ордеров.", code="bad_orders"
        )
    data = payload.get("data")
    if not isinstance(data, list):
        raise MarketAccountError(
            "Warframe.Market вернул некорректный список ордеров.", code="bad_orders"
        )
    return validate_orders_list(data)


def order_item_id(order: Mapping[str, Any]) -> str:
    return str(order.get("itemId") or order.get("item_id") or "")


def order_type(order: Mapping[str, Any]) -> str:
    return str(order.get("type") or "")


def order_is_visible(order: Mapping[str, Any]) -> bool:
    value = order.get("visible")
    return True if value is None else bool(value)


#: Human messages for the Warframe.Market error codes we may get on write calls.
_ERROR_TEXT: dict[str, str] = {
    "app.order.error.exceededOrderLimit": "Достигнут лимит ордеров (100; больше — с подпиской Patreon).",
    "app.order.error.exceededOrderLimitSameItem": "Уже есть 3 видимых ордера на этот предмет — больше нельзя.",
    "app.order.error.exceededOrderLimitSamePrice": "Ордер с такой ценой уже существует.",
    "app.order.error.exceededOrderLimitSameItemSamePrice": "Ордер с такой ценой уже существует.",
    "app.auth.user.notVerified": "Аккаунт не подтверждён (verified) — выставлять ордера нельзя.",
    "app.auth.user.banned": "Аккаунт заблокирован.",
    "app.errors.banned": "Аккаунт заблокирован.",
    "app.errors.unauthorized": "Сессия истекла — войди заново.",
    "app.errors.forbidden": "Действие запрещено.",
    "app.jwt.invalid": "Сессия истекла — войди заново.",
    "app.jwt.token": "Сессия истекла — войди заново.",
    "app.post_order.item_not_exist": "Предмет не найден на Warframe.Market.",
    "app.post_order.item_not_tradable": "Этот предмет нельзя продать на Warframe.Market.",
    "app.edit_order.order_not_exist": "Ордер не найден (возможно, уже снят).",
    "app.order.notFound": "Ордер не найден (возможно, уже снят).",
    "app.edit_order.already_existing_no_duplicates": "Такой ордер уже существует.",
    "app.field.required": "Не заполнено обязательное поле.",
    "app.field.notAllowed": "Поле недопустимо для этого предмета.",
    "app.field.tooSmall": "Слишком маленькое значение.",
    "app.field.tooBig": "Слишком большое значение.",
    "app.field.invalid": "Некорректное значение поля.",
    "app.field.unsupportedValue": "Недопустимое значение поля.",
    "app.form.quantityShouldBeDivisibleByPerTrade": "Количество должно делиться на размер пачки.",
}


def _flatten_codes(value: Any) -> list[str]:
    """Collect error-code strings from a v2 ``error.request`` / ``error.inputs`` value."""
    out: list[str] = []
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, Mapping):
        for v in value.values():
            out.extend(_flatten_codes(v))
    elif isinstance(value, (list, tuple)):
        for v in value:
            out.extend(_flatten_codes(v))
    return out


def error_codes(payload: Any) -> list[str]:
    """All ``app.*`` error codes from a v2 error payload (tolerant to shapes)."""
    if not isinstance(payload, Mapping):
        return []
    err = payload.get("error")
    out: list[str] = []
    if isinstance(err, Mapping):
        out.extend(_flatten_codes(err.get("request")))
        out.extend(_flatten_codes(err.get("inputs")))
        if not out:
            out.extend(_flatten_codes(err))
    elif isinstance(err, str):
        out.extend(_flatten_codes(err))
    return out


def error_message(payload: Any) -> str:
    """Human-readable message for a v2 error payload ('' when nothing is known)."""
    parts: list[str] = []
    for code in error_codes(payload):
        text = _ERROR_TEXT.get(code)
        if text and text not in parts:
            parts.append(text)
    return " ".join(parts[:3])


def _order_data(payload: Any) -> dict[str, Any]:
    """``{data: Order}`` -> Order dict (tolerant)."""
    if isinstance(payload, Mapping):
        data = payload.get("data")
        if isinstance(data, Mapping):
            return dict(data)
    return {}


# ---------------------------------------------------------------------------
# Account
# ---------------------------------------------------------------------------
class MarketAccount:
    """Warframe.Market account: e-mail sign-in + own orders (read-only, 0.4.0)."""

    def __init__(
        self,
        *,
        store: Optional[TokenStore] = None,
        session: Any = None,
        base_url: str = API_BASE,
        user_agent: str = USER_AGENT,
        timeout: float = 8.0,
        limiter: Any = None,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.base_url = str(base_url).rstrip("/")
        self.user_agent = str(user_agent)
        self.timeout = float(timeout)
        self._limiter = limiter
        self._wall = wall_clock
        self._session = session
        self._owns_session = session is None
        self._store = (
            store if store is not None else TokenStore(paths.app_data_dir() / "market_account.dat")
        )
        state = self._store.load()
        self._token = str(state.get("token") or "")
        user = state.get("user")
        self._user: Optional[dict[str, Any]] = dict(user) if isinstance(user, Mapping) else None
        device_id = str(state.get("device_id") or "").strip()
        self._device_id = device_id or str(uuid.uuid4())
        if not device_id:
            self._persist()

    # ------------------------------------------------------------------ state
    @property
    def token(self) -> str:
        """The current JWT (never log it)."""
        return self._token

    @property
    def is_logged_in(self) -> bool:
        return bool(self._token)

    @property
    def user(self) -> Optional[dict[str, Any]]:
        return dict(self._user) if isinstance(self._user, Mapping) else None

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def display_name(self) -> str:
        user = self._user or {}
        return str(user.get("ingame_name") or user.get("slug") or "аккаунт")

    def _persist(self) -> None:
        try:
            self._store.save(
                {"token": self._token, "user": self._user or {}, "device_id": self._device_id}
            )
        except Exception:  # pragma: no cover - persistence is best effort
            log.debug("market account persist failed", exc_info=True)

    def close(self) -> None:
        if self._owns_session and self._session is not None:
            try:
                self._session.close()
            except Exception:
                pass
        self._session = None

    # ------------------------------------------------------------------ HTTP
    def _http(self) -> Any:
        if self._session is None:
            self._session = requests.Session()
        return self._session

    def _auth_headers(self, auth: str) -> dict[str, str]:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
            "Language": "ru",
        }
        if auth == "jwt-literal":
            headers["Authorization"] = "JWT"
        elif auth == "jwt" and self._token:
            headers["Authorization"] = f"JWT {self._token}"
        elif auth == "bearer" and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _absorb(self, resp: Any) -> None:
        """Pick up a rotated token from the response + never keep server cookies."""
        headers = getattr(resp, "headers", None)
        try:
            raw = _header(headers, "Authorization")
        except Exception:
            raw = None
        new_token = _token_from_header(raw)
        if new_token and new_token != self._token:
            self._token = new_token
            self._persist()
        session = self._session
        cookies = getattr(session, "cookies", None) if session is not None else None
        if cookies is not None:
            try:
                cookies.clear()
            except Exception:
                pass

    def _send(self, method: str, path: str, *, auth: str = "bearer", body: Any = None) -> Any:
        if self._limiter is not None:
            try:
                self._limiter.acquire()
            except Exception:
                pass
        url = self.base_url + path
        session = self._http()
        kwargs: dict[str, Any] = {"headers": self._auth_headers(auth), "timeout": self.timeout}
        if body is not None:
            kwargs["json"] = body
        try:
            resp = getattr(session, method.lower())(url, **kwargs)
        except Exception as exc:
            raise MarketAccountError(
                f"Не удалось связаться с Warframe.Market ({type(exc).__name__})."
            ) from exc
        self._absorb(resp)
        return resp

    @staticmethod
    def _status(resp: Any) -> int:
        try:
            return int(getattr(resp, "status_code", 0) or 0)
        except Exception:
            return 0

    @staticmethod
    def _json(resp: Any) -> Any:
        try:
            return resp.json()
        except Exception:
            return None

    def _fail(self, resp: Any, *, login: bool = False) -> MarketAccountError:
        status = self._status(resp)
        if status == 401:
            if login:
                return MarketAccountError(
                    "Warframe.Market: неверный email или пароль (либо аккаунт заведён через "
                    "Steam/Discord/Google — задай пароль в настройках WFM).",
                    code="unauthorized",
                )
            return MarketAccountError(
                "Warframe.Market: сессия истекла — войди заново.", code="unauthorized"
            )
        if status == 400 and login:
            return MarketAccountError(
                "Warframe.Market: неверный email или пароль.", code="unauthorized"
            )
        if status == 403:
            return MarketAccountError(
                "Warframe.Market отклонил запрос (Cloudflare/защита). "
                "Попробуй войти по токену из браузера (cookie JWT на warframe.market).",
                code="forbidden",
            )
        if status == 429:
            return MarketAccountError(
                "Warframe.Market: слишком много запросов — подожди немного и повтори.",
                code="rate_limit",
            )
        return MarketAccountError(f"Warframe.Market ответил ошибкой {status}.", code="http")

    # ------------------------------------------------------------------ API
    def signin(self, email: str, password: str) -> dict[str, Any]:
        """Sign in with e-mail + password; returns the profile dict."""
        email = (email or "").strip()
        if not email or not password:
            raise MarketAccountError("Укажи email и пароль Warframe.Market.", code="input")
        resp = self._send(
            "POST",
            "/v1/auth/signin",
            auth="jwt-literal",
            body={
                "auth_type": "header",
                "email": email,
                "password": password,
                "device_id": self._device_id,
            },
        )
        status = self._status(resp)
        if not (200 <= status < 300):
            raise self._fail(resp, login=True)
        payload = self._json(resp)
        if not self._token:
            fallback = _token_from_body(payload)
            if fallback:
                self._token = fallback
        if not self._token:
            raise MarketAccountError(
                "Warframe.Market принял вход, но не прислал токен.", code="no_token"
            )
        user = _user_from(payload)
        if user:
            self._user = user
        self._persist()
        # Confirm the token against the v2 API (also fills the profile if the
        # signin body carried no user).  A failure here is not fatal for the login.
        try:
            profile = self.me()
            if profile:
                self._user = profile
                self._persist()
        except MarketAccountError as exc:
            log.info("market account: /v2/me after signin failed (%s)", exc.code)
        return dict(self._user or {})

    def login_with_token(self, raw_token: str) -> dict[str, Any]:
        """Paste-a-JWT fallback (browser cookie) — validated via ``GET /v2/me``."""
        token = _token_from_header(raw_token)
        if not token:
            raise MarketAccountError("Пустой токен.", code="input")
        prev_token, prev_user = self._token, self._user
        self._token = token
        try:
            profile = self.me()
        except Exception:
            self._token, self._user = prev_token, prev_user
            raise
        if not profile:
            self._token, self._user = prev_token, prev_user
            raise MarketAccountError(
                "Токен не подошёл: Warframe.Market не подтвердил вход.", code="unauthorized"
            )
        self._user = profile
        self._persist()
        return dict(profile)

    def me(self) -> dict[str, Any]:
        """``GET /v2/me`` — current profile (also validates the session)."""
        if not self._token:
            raise MarketAccountError("Вход не выполнен.", code="not_logged_in")
        resp = self._send("GET", "/v2/me", auth="bearer")
        status = self._status(resp)
        if not (200 <= status < 300):
            raise self._fail(resp)
        user = _user_from(self._json(resp))
        if user:
            self._user = user
            self._persist()
        return dict(user or {})

    def my_orders(self) -> list[dict[str, Any]]:
        """``GET /v2/orders/my`` — own orders (visible + hidden), read-only."""
        if not self._token:
            raise MarketAccountError("Вход не выполнен.", code="not_logged_in")
        resp = self._send("GET", "/v2/orders/my", auth="bearer")
        status = self._status(resp)
        if not (200 <= status < 300):
            raise self._fail(resp)
        # Stage 6: a malformed/partial payload must be an error, never an empty
        # success (which would make every own order look «sold»).
        return parse_orders_strict(self._json(resp))

    # ------------------------------------------------------------------ write: sell orders (0.4.3)
    def _require_login(self) -> None:
        if not self._token:
            raise MarketAccountError("Вход не выполнен.", code="not_logged_in")

    def _write(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        """Authenticated mutation (POST/PATCH/DELETE) on ``/v2`` -> response ``data``.

        No automatic retry: a timeout on a write is ambiguous (the order may or may
        not exist) — the caller re-reads ``/v2/orders/my`` and reconciles.
        """
        self._require_login()
        resp = self._send(method, path, auth="bearer", body=body)
        status = self._status(resp)
        payload = self._json(resp)
        if not (200 <= status < 300):
            message = error_message(payload)
            codes = error_codes(payload)
            if message:
                raise MarketAccountError(message, code=codes[0] if codes else "order_error")
            raise self._fail(resp)
        data = _order_data(payload)
        return data if data else (dict(payload) if isinstance(payload, Mapping) else {})

    def create_sell_order(
        self,
        item_id: str,
        platinum: int,
        quantity: int,
        *,
        visible: bool = True,
        rank: Optional[int] = None,
        per_trade: Optional[int] = None,
    ) -> dict[str, Any]:
        """``POST /v2/order`` — list one item for sale (0.4.3).

        ``platinum`` is the price **per trade** (a batch of ``per_trade`` items; for
        non-bulk items it is the per-item price).  ``visible=True`` is sent explicitly:
        Warframe.Market creates hidden orders by default.

        0.8.3: ``per_trade`` is sent whenever it is passed explicitly — including
        ``per_trade=1`` (arcanes: our orders are per-unit, ``perTrade: 1``; WFM treats
        arcanes as bulk-tradable and may require the field).  ``per_trade=None`` (all
        old callers) does not add the key at all.  For ``per_trade > 1`` the quantity
        must be divisible by it.
        """
        qty = int(quantity)
        body: dict[str, Any] = {
            "itemId": str(item_id),
            "type": "sell",
            "platinum": int(platinum),
            "quantity": qty,
            "visible": bool(visible),
        }
        if rank is not None:
            body["rank"] = int(rank)
        if per_trade is not None:
            pt = max(1, int(per_trade))
            if pt > 1 and qty % pt:
                raise MarketAccountError(
                    "Количество должно делиться на размер пачки.",
                    code="app.form.quantityShouldBeDivisibleByPerTrade",
                )
            body["perTrade"] = pt
        return self._write("POST", "/v2/order", body)

    def update_order(
        self,
        order_id: str,
        *,
        platinum: Optional[int] = None,
        quantity: Optional[int] = None,
        visible: Optional[bool] = None,
    ) -> dict[str, Any]:
        """``PATCH /v2/order/{id}`` — change price / quantity / visibility (0.4.3)."""
        body: dict[str, Any] = {}
        if platinum is not None:
            body["platinum"] = int(platinum)
        if quantity is not None:
            body["quantity"] = int(quantity)
        if visible is not None:
            body["visible"] = bool(visible)
        if not body:
            raise MarketAccountError("Нечего менять в ордере.", code="input")
        return self._write("PATCH", f"/v2/order/{urlquote(str(order_id), safe='')}", body)

    def set_order_visible(self, order_id: str, visible: bool) -> dict[str, Any]:
        """Hide / show one order (``PATCH {visible: bool}``)."""
        return self.update_order(order_id, visible=bool(visible))

    def delete_order(self, order_id: str) -> dict[str, Any]:
        """``DELETE /v2/order/{id}`` — remove the order.

        404 means it is already gone (deleted elsewhere / sold out) — treated as
        success: ``{"already_gone": True}``.
        """
        self._require_login()
        path = f"/v2/order/{urlquote(str(order_id), safe='')}"
        resp = self._send("DELETE", path, auth="bearer")
        status = self._status(resp)
        payload = self._json(resp)
        if status == 404:
            return {"already_gone": True, "id": str(order_id)}
        if not (200 <= status < 300):
            message = error_message(payload)
            codes = error_codes(payload)
            if message:
                raise MarketAccountError(message, code=codes[0] if codes else "order_error")
            raise self._fail(resp)
        data = _order_data(payload)
        if data:
            return data
        return {"deleted": True, "id": str(order_id)}

    def signout(self) -> None:
        """Best-effort ``POST /v1/auth/signout`` + drop the stored token."""
        if self._token:
            try:
                self._send("POST", "/v1/auth/signout", auth="jwt")
            except Exception:
                pass
        self._token = ""
        self._user = None
        self._persist()
