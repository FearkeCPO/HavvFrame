"""Stage 6: persistent last-seen Warframe.Market sell orders + pending sales.

WFM's public API has no trade history: ``GET /v2/orders/my`` only returns the
*current* orders (hidden included).  A missing or smaller order may be a sale —
or an external cancel / expiry / price edit / visibility change.  We therefore
never auto-credit a sale from a diff.  Instead:

* ``wf_orders_seen`` is the persistent, settled baseline of our own sell orders
  per **stable WFM user id** (never a nickname or slug);
* a decrease (including disappearance, observed=0) opens exactly one **pending**
  observation per account+order in ``wf_sale_observations``;
* the user explicitly confirms ("Продано") or rejects ("Не продажа") it in the
  app.  Only a confirmation writes to LedgerX, in one transaction with the
  observation claim and a ``wf_sale_applied`` idempotency row;
* a re-appearing order (qty >= baseline), an own action (DELETE / quantity PATCH
  / manual «Продано» / batch) obsoletes the pending observation.

These tables live in the main app DB next to the ledger, but outside the
``ledger_*`` tables: ``InventoryLedger.clear()`` must never wipe WFM evidence.
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable, Iterable, Mapping, Optional

from .account import validate_orders_list

__all__ = ["WfOrderStore", "WF_ORDER_STORE_SQL", "sale_total"]


def sale_total(platinum: Any, per_trade: Any, qty: Any) -> int:
    """WFM sale total: ``platinum`` is the price per trade of ``per_trade`` copies."""
    try:
        price = max(0, int(platinum))
    except (TypeError, ValueError):
        price = 0
    try:
        pt = max(1, int(per_trade))
    except (TypeError, ValueError):
        pt = 1
    try:
        q = max(0, int(qty))
    except (TypeError, ValueError):
        q = 0
    return int(price) * int(q) // int(pt)


WF_ORDER_STORE_SQL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS wf_order_accounts (
      account        TEXT PRIMARY KEY,
      seeded_at      REAL NOT NULL,
      last_reconcile REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wf_orders_seen (
      account       TEXT NOT NULL,
      order_id      TEXT NOT NULL,
      item_id       TEXT NOT NULL,
      type          TEXT NOT NULL DEFAULT 'sell',
      rank          INTEGER,
      per_trade     INTEGER NOT NULL DEFAULT 1,
      platinum      INTEGER NOT NULL DEFAULT 0,
      baseline_qty  INTEGER NOT NULL DEFAULT 0,
      quantity      INTEGER NOT NULL DEFAULT 0,
      visible       INTEGER NOT NULL DEFAULT 1,
      created_at    TEXT,
      updated_at    TEXT,
      first_seen    REAL NOT NULL,
      last_seen     REAL NOT NULL,
      state         TEXT NOT NULL DEFAULT 'active',
      source        TEXT NOT NULL DEFAULT 'poll',
      PRIMARY KEY (account, order_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wf_sale_observations (
      id             INTEGER PRIMARY KEY AUTOINCREMENT,
      account        TEXT NOT NULL,
      order_id       TEXT NOT NULL,
      item_id        TEXT NOT NULL,
      rank           INTEGER,
      per_trade      INTEGER NOT NULL DEFAULT 1,
      platinum       INTEGER NOT NULL DEFAULT 0,
      baseline_qty   INTEGER NOT NULL DEFAULT 0,
      observed_qty   INTEGER NOT NULL DEFAULT 0,
      delta_qty      INTEGER NOT NULL DEFAULT 0,
      state          TEXT NOT NULL DEFAULT 'pending',
      evidence       TEXT,
      reason         TEXT NOT NULL DEFAULT '',
      first_detected REAL NOT NULL,
      last_checked   REAL NOT NULL,
      confirmed_at   REAL,
      confirmed_qty  INTEGER NOT NULL DEFAULT 0,
      sale_key       TEXT,
      order_json     TEXT NOT NULL DEFAULT '{}'
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS ux_wf_sale_obs_pending
      ON wf_sale_observations(account, order_id) WHERE state = 'pending'
    """,
    "CREATE INDEX IF NOT EXISTS idx_wf_sale_obs_state ON wf_sale_observations(account, state)",
    """
    CREATE TABLE IF NOT EXISTS wf_sale_applied (
      sale_key   TEXT PRIMARY KEY,
      account    TEXT NOT NULL,
      order_id   TEXT NOT NULL,
      obs_id     INTEGER,
      qty        INTEGER NOT NULL,
      platinum   INTEGER NOT NULL DEFAULT 0,
      total      INTEGER NOT NULL DEFAULT 0,
      applied_at REAL NOT NULL
    )
    """,
)

# A settled full removal (our DELETE / full manual sale / confirmed sale) must
# never be resurrected by a late poll that still lists the order.  The baseline
# stays 0 for such order ids (WFM ids are unique and never reused).
_NEVER_RESURRECT_SOURCES = ("own_delete", "own_sold", "confirmed_sale")


def _int(value: Any) -> Optional[int]:
    """Strict-ish integer coercion: no bools, only integral numbers/strings."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip() and (
        value.strip().lstrip("-").isdigit()
    ):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _order_json(order: Mapping[str, Any]) -> str:
    data: dict[str, Any] = {}
    for key in (
        "id",
        "itemId",
        "type",
        "platinum",
        "quantity",
        "perTrade",
        "rank",
        "visible",
        "createdAt",
        "updatedAt",
    ):
        if key in order and order.get(key) is not None:
            data[key] = order.get(key)
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


class WfOrderStore:
    """Persistence + transactional state machine for WFM order observations."""

    def __init__(self, db: Any, *, clock: Optional[Callable[[], float]] = None) -> None:
        self.db = db
        self._clock = clock or time.time
        self.ensure_schema()

    # ------------------------------------------------------------------ schema
    def ensure_schema(self) -> None:
        """Create the WFM tables/indexes if missing (idempotent, one transaction)."""
        with self.db.transaction():
            for statement in WF_ORDER_STORE_SQL:
                self.db.execute(statement)

    # ------------------------------------------------------------------ helpers
    def _now(self, now: Optional[float]) -> float:
        return float(self._clock() if now is None else now)

    @staticmethod
    def _valid_seen(row: Mapping[str, Any]) -> bool:
        base = row.get("baseline_qty")
        qty = row.get("quantity")
        if not isinstance(base, int) or isinstance(base, bool) or base < 0:
            return False
        if not isinstance(qty, int) or isinstance(qty, bool) or qty < 0:
            return False
        if not str(row.get("item_id") or "").strip():
            return False
        pt = row.get("per_trade")
        if not isinstance(pt, int) or isinstance(pt, bool) or pt < 1:
            return False
        if not isinstance(row.get("platinum"), int) or isinstance(row.get("platinum"), bool):
            return False
        return str(row.get("order_id") or "").strip() != ""

    @staticmethod
    def _clean_orders(orders: Iterable[Any]) -> dict[str, dict[str, Any]]:
        """Only sell orders, keyed by id — via the same strict validator as the API."""
        if not isinstance(orders, list):
            try:
                orders = list(orders)
            except TypeError:
                orders = orders  # let validate_orders_list raise its own error
        validated = validate_orders_list(orders)
        out: dict[str, dict[str, Any]] = {}
        for raw in validated:
            if str(raw.get("type") or "") != "sell":
                continue
            oid = str(raw["id"])
            if oid in out:
                raise ValueError(f"duplicate order id: {oid}")
            out[oid] = {
                "id": oid,
                "itemId": str(raw["itemId"]),
                "type": "sell",
                "platinum": int(raw["platinum"]),
                "quantity": int(raw["quantity"]),
                "perTrade": int(raw.get("perTrade") or 1),
                "rank": raw.get("rank"),
                "visible": True if raw.get("visible") is None else bool(raw.get("visible")),
                "createdAt": raw.get("createdAt"),
                "updatedAt": raw.get("updatedAt"),
            }
        return out

    def _upsert_seen(
        self,
        account: str,
        order: Mapping[str, Any],
        *,
        baseline: int,
        quantity: int,
        state: str,
        source: str,
        now: float,
    ) -> None:
        oid = str(order.get("id") or "")
        iid = str(order.get("itemId") or order.get("item_id") or "")
        pt = _int(order.get("perTrade") if order.get("perTrade") is not None else order.get("per_trade"))
        if pt is None or pt < 1:
            pt = 1
        platinum = _int(order.get("platinum"))
        if platinum is None or platinum < 0:
            platinum = 0
        rank = _int(order.get("rank"))
        visible = order.get("visible")
        visible_i = 1 if (visible is None or bool(visible)) else 0
        created = order.get("createdAt")
        updated = order.get("updatedAt")
        self.db.execute(
            "INSERT INTO wf_orders_seen (account, order_id, item_id, type, rank, per_trade, "
            "platinum, baseline_qty, quantity, visible, created_at, updated_at, first_seen, "
            "last_seen, state, source) VALUES (?, ?, ?, 'sell', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(account, order_id) DO UPDATE SET item_id=excluded.item_id, "
            "type='sell', rank=excluded.rank, per_trade=excluded.per_trade, "
            "platinum=excluded.platinum, baseline_qty=excluded.baseline_qty, "
            "quantity=excluded.quantity, visible=excluded.visible, "
            "created_at=excluded.created_at, updated_at=excluded.updated_at, "
            "last_seen=excluded.last_seen, state=excluded.state, source=excluded.source",
            (
                account,
                oid,
                iid,
                rank,
                int(pt),
                int(platinum),
                int(baseline),
                int(quantity),
                visible_i,
                None if created is None else str(created),
                None if updated is None else str(updated),
                now,
                now,
                state,
                source,
            ),
        )

    def _get_pending(self, account: str, order_id: str) -> Optional[dict[str, Any]]:
        return self.db.query_one(
            "SELECT * FROM wf_sale_observations WHERE account=? AND order_id=? AND state='pending'",
            (account, str(order_id)),
        )

    @staticmethod
    def _pending_baseline(pend: Mapping[str, Any]) -> int:
        base = _int(pend.get("baseline_qty"))
        if base is None or base < 0:
            obs = _int(pend.get("observed_qty")) or 0
            delta = _int(pend.get("delta_qty")) or 0
            base = max(0, int(obs) + int(delta))
        return int(base)

    def _seen_from_pending(
        self, account: str, order_id: str, pend: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Synthetic baseline row from a pending observation (corrupt/missing seen row).

        Re-seeding from ``observed`` would mask a still-unconfirmed possible sale;
        the baseline therefore comes from the observation itself so the usual
        decrease handling (and a later confirm) stays valid.
        """
        return {
            "account": account,
            "order_id": str(order_id),
            "item_id": str(pend.get("item_id") or ""),
            "type": "sell",
            "rank": pend.get("rank"),
            "per_trade": int(_int(pend.get("per_trade")) or 1),
            "platinum": int(_int(pend.get("platinum")) or 0),
            "baseline_qty": self._pending_baseline(pend),
            "quantity": int(_int(pend.get("observed_qty")) or 0),
            "visible": 1,
            "created_at": None,
            "updated_at": None,
            "state": "active",
            "source": "pending_reseed",
        }

    def _insert_pending(
        self,
        account: str,
        order: Mapping[str, Any],
        *,
        baseline: int,
        observed: int,
        delta: int,
        reason: str,
        evidence: Mapping[str, Any],
        now: float,
        first_detected: Optional[float] = None,
    ) -> int:
        oid = str(order.get("id") or "")
        iid = str(order.get("itemId") or order.get("item_id") or "")
        pt = _int(order.get("perTrade") if order.get("perTrade") is not None else order.get("per_trade"))
        if pt is None or pt < 1:
            pt = 1
        platinum = _int(order.get("platinum"))
        if platinum is None or platinum < 0:
            platinum = 0
        rank = _int(order.get("rank"))
        self.db.execute(
            "INSERT INTO wf_sale_observations (account, order_id, item_id, rank, per_trade, "
            "platinum, baseline_qty, observed_qty, delta_qty, state, evidence, reason, "
            "first_detected, last_checked, order_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "'pending', ?, ?, ?, ?, ?)",
            (
                account,
                oid,
                iid,
                rank,
                int(pt),
                int(platinum),
                int(baseline),
                int(observed),
                int(delta),
                json.dumps(dict(evidence), ensure_ascii=False, sort_keys=True),
                reason,
                float(now if first_detected is None else first_detected),
                now,
                _order_json(order),
            ),
        )
        row = self.db.query_one("SELECT last_insert_rowid() AS id")
        return int((row or {}).get("id") or 0)

    def _update_pending(
        self,
        obs_id: int,
        order: Mapping[str, Any],
        *,
        observed: int,
        delta: int,
        reason: str,
        evidence: Mapping[str, Any],
        now: float,
    ) -> None:
        oid_pt = _int(order.get("perTrade") if order.get("perTrade") is not None else order.get("per_trade"))
        if oid_pt is None or oid_pt < 1:
            oid_pt = 1
        platinum = _int(order.get("platinum"))
        if platinum is None or platinum < 0:
            platinum = 0
        self.db.execute(
            "UPDATE wf_sale_observations SET observed_qty=?, delta_qty=?, reason=?, evidence=?, "
            "platinum=?, per_trade=?, rank=?, last_checked=?, order_json=? "
            "WHERE id=? AND state='pending'",
            (
                int(observed),
                int(delta),
                reason,
                json.dumps(dict(evidence), ensure_ascii=False, sort_keys=True),
                int(platinum),
                int(oid_pt),
                _int(order.get("rank")),
                now,
                _order_json(order),
                int(obs_id),
            ),
        )

    def _obsolete_pending(self, account: str, order_id: str, now: float) -> list[int]:
        rows = self.db.query(
            "SELECT id FROM wf_sale_observations WHERE account=? AND order_id=? AND state='pending'",
            (account, str(order_id)),
        )
        ids = [int(r["id"]) for r in rows]
        if ids:
            self.db.execute(
                "UPDATE wf_sale_observations SET state='obsolete', last_checked=? "
                "WHERE account=? AND order_id=? AND state='pending'",
                (now, account, str(order_id)),
            )
        return ids

    # ------------------------------------------------------------------ reconcile
    def reconcile(
        self,
        account: str,
        orders: Iterable[Any],
        *,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        """Compare a **full successful** own-orders list with the settled baseline.

        Returns ``{"seeded", "pending_new", "pending_obsolete", "pending_updated"}``;
        never writes LedgerX / platinum — only observations.  Raises on invalid
        input / DB error (the whole transaction is rolled back).
        """
        acct = str(account or "").strip()
        if not acct:
            raise ValueError("stable WFM account id is required")
        when = self._now(now)
        clean = self._clean_orders(orders)
        result: dict[str, Any] = {
            "seeded": False,
            "pending_new": [],
            "pending_obsolete": [],
            "pending_updated": [],
        }
        with self.db.transaction():
            mark = self.db.query_one(
                "SELECT account FROM wf_order_accounts WHERE account=?", (acct,)
            )
            rows = self.db.query(
                "SELECT * FROM wf_orders_seen WHERE account=? AND type='sell' ORDER BY order_id",
                (acct,),
            )
            seen: dict[str, dict[str, Any]] = {}
            corrupt_ids: list[str] = []
            for row in rows:
                if not self._valid_seen(row):
                    corrupt_ids.append(str(row.get("order_id") or ""))
                    continue
                seen[str(row["order_id"])] = row
            # A corrupt baseline row is discarded.  If the same order has a pending
            # observation, the suspected sale must survive: its baseline is rebuilt
            # from the observation (not from observed), so the decrease stays visible
            # and confirmable instead of being obsoleted/masked by a re-seed.
            for oid in corrupt_ids:
                if oid:
                    self.db.execute(
                        "DELETE FROM wf_orders_seen WHERE account=? AND order_id=?", (acct, oid)
                    )
                    pend = self._get_pending(acct, oid)
                    if pend is not None:
                        reseeded = self._seen_from_pending(acct, oid, pend)
                        seen[oid] = reseeded
                        # Persist the rebuilt baseline immediately: if the order is
                        # already absent from this list the absent-branch below only
                        # updates an existing row.
                        self._upsert_seen(
                            acct,
                            {
                                "id": oid,
                                "itemId": reseeded["item_id"],
                                "platinum": reseeded["platinum"],
                                "perTrade": reseeded["per_trade"],
                                "rank": reseeded["rank"],
                                "quantity": reseeded["quantity"],
                            },
                            baseline=int(reseeded["baseline_qty"]),
                            quantity=int(reseeded["quantity"]),
                            state="active",
                            source="pending_reseed",
                            now=when,
                        )
            if mark is None:
                # First valid full list for this account: seed only, no observations.
                for oid, order in clean.items():
                    qty = int(order["quantity"])
                    base = qty
                    pend = self._get_pending(acct, oid)
                    if pend is not None:
                        pbase = self._pending_baseline(pend)
                        if pbase > qty:
                            base = pbase  # never mask an unconfirmed possible sale
                    self._upsert_seen(
                        acct,
                        order,
                        baseline=base,
                        quantity=qty,
                        state="active",
                        source="seed",
                        now=when,
                    )
                self.db.execute(
                    "INSERT INTO wf_order_accounts (account, seeded_at, last_reconcile) "
                    "VALUES (?, ?, ?) ON CONFLICT(account) DO UPDATE SET last_reconcile=excluded.last_reconcile",
                    (acct, when, when),
                )
                result["seeded"] = True
                return result
            self.db.execute(
                "UPDATE wf_order_accounts SET last_reconcile=? WHERE account=?", (when, acct)
            )
            for oid, order in clean.items():
                qty = int(order["quantity"])
                row = seen.get(oid)
                if row is None:
                    pend = self._get_pending(acct, oid)
                    if pend is not None:
                        # A pending possible sale exists but its seen row is gone
                        # (e.g. corrupt/removed): rebuild from the observation.
                        row = self._seen_from_pending(acct, oid, pend)
                        seen[oid] = row
                    else:
                        # New order id: a baseline, never a sale.
                        self._upsert_seen(
                            acct,
                            order,
                            baseline=qty,
                            quantity=qty,
                            state="active",
                            source="poll",
                            now=when,
                        )
                        continue
                base = int(row["baseline_qty"])
                if (
                    base == 0
                    and str(row.get("state") or "") == "gone"
                    and str(row.get("source") or "") in _NEVER_RESURRECT_SOURCES
                ):
                    # Stale poll / server lag: this order was already settled as gone.
                    continue
                if qty >= base:
                    # No decrease (qty growth / equal / return): not a sale.  Baseline
                    # catches up to the observed quantity so a later drop is measured
                    # from what was really listed.
                    obs_ids = self._obsolete_pending(acct, oid, when)
                    result["pending_obsolete"].extend(obs_ids)
                    self._upsert_seen(
                        acct,
                        order,
                        baseline=qty,
                        quantity=qty,
                        state="active",
                        source="poll",
                        now=when,
                    )
                    continue
                delta = base - qty
                evidence = {
                    "kind": "quantity_reduced",
                    "baseline_qty": base,
                    "observed_qty": qty,
                    "source": "orders_my",
                }
                pend = self._get_pending(acct, oid)
                if pend is not None:
                    self._update_pending(
                        int(pend["id"]),
                        order,
                        observed=qty,
                        delta=delta,
                        reason="quantity_reduced",
                        evidence=evidence,
                        now=when,
                    )
                    result["pending_updated"].append(int(pend["id"]))
                else:
                    pid = self._insert_pending(
                        acct,
                        order,
                        baseline=base,
                        observed=qty,
                        delta=delta,
                        reason="quantity_reduced",
                        evidence=evidence,
                        now=when,
                    )
                    result["pending_new"].append(pid)
                self._upsert_seen(
                    acct,
                    order,
                    baseline=base,
                    quantity=qty,
                    state="active",
                    source="poll",
                    now=when,
                )
            for oid, row in seen.items():
                if oid in clean:
                    continue
                base = int(row["baseline_qty"])
                if base <= 0:
                    self.db.execute(
                        "UPDATE wf_orders_seen SET quantity=0, state='gone', last_seen=? "
                        "WHERE account=? AND order_id=?",
                        (when, acct, oid),
                    )
                    continue
                order = {
                    "id": oid,
                    "itemId": str(row.get("item_id") or ""),
                    "type": "sell",
                    "platinum": int(row.get("platinum") or 0),
                    "quantity": base,
                    "perTrade": int(row.get("per_trade") or 1),
                    "rank": row.get("rank"),
                    "visible": bool(row.get("visible")),
                    "createdAt": row.get("created_at"),
                    "updatedAt": row.get("updated_at"),
                }
                evidence = {
                    "kind": "disappeared",
                    "baseline_qty": base,
                    "observed_qty": 0,
                    "source": "orders_my",
                }
                pend = self._get_pending(acct, oid)
                if pend is not None:
                    self._update_pending(
                        int(pend["id"]),
                        order,
                        observed=0,
                        delta=base,
                        reason="disappeared",
                        evidence=evidence,
                        now=when,
                    )
                    result["pending_updated"].append(int(pend["id"]))
                else:
                    pid = self._insert_pending(
                        acct,
                        order,
                        baseline=base,
                        observed=0,
                        delta=base,
                        reason="disappeared",
                        evidence=evidence,
                        now=when,
                    )
                    result["pending_new"].append(pid)
                self.db.execute(
                    "UPDATE wf_orders_seen SET quantity=0, state='gone', last_seen=? "
                    "WHERE account=? AND order_id=?",
                    (when, acct, oid),
                )
        return result

    # ------------------------------------------------------------------ queries
    def pending_rows(self, account: str) -> list[dict[str, Any]]:
        acct = str(account or "").strip()
        if not acct:
            return []
        rows = self.db.query(
            "SELECT * FROM wf_sale_observations WHERE account=? AND state='pending' "
            "ORDER BY first_detected, id",
            (acct,),
        )
        return rows

    def pending_count(self, account: str) -> int:
        acct = str(account or "").strip()
        if not acct:
            return 0
        row = self.db.query_one(
            "SELECT COUNT(*) AS n FROM wf_sale_observations WHERE account=? AND state='pending'",
            (acct,),
        )
        return int((row or {}).get("n") or 0)

    def get_pending(self, obs_id: Any, account: str) -> Optional[dict[str, Any]]:
        oid = _int(obs_id)
        if oid is None:
            return None
        return self.db.query_one(
            "SELECT * FROM wf_sale_observations WHERE id=? AND account=? AND state='pending'",
            (oid, str(account or "").strip()),
        )

    def get_pending_for_order(self, account: str, order_id: str) -> Optional[dict[str, Any]]:
        acct = str(account or "").strip()
        oid = str(order_id or "").strip()
        if not acct or not oid:
            return None
        return self._get_pending(acct, oid)

    def has_applied(self, sale_key: str) -> bool:
        """True when this sale idempotency key is already in the journal."""
        key = str(sale_key or "").strip()
        if not key:
            return False
        return (
            self.db.query_one(
                "SELECT sale_key FROM wf_sale_applied WHERE sale_key=?", (key,)
            )
            is not None
        )

    # ------------------------------------------------------------------ explicit user decisions
    def claim_pending(
        self, obs_id: int, account: str, qty: int, sale_key: str, now: float
    ) -> bool:
        """pending → applied (rowcount=1); a repeated confirm is a no-op (False)."""
        n = self.db.execute(
            "UPDATE wf_sale_observations SET state='applied', confirmed_qty=?, confirmed_at=?, "
            "sale_key=? WHERE id=? AND account=? AND state='pending'",
            (int(qty), float(now), sale_key, int(obs_id), str(account)),
        )
        return n == 1

    def record_applied(
        self,
        sale_key: str,
        account: str,
        order_id: str,
        obs_id: Any,
        qty: int,
        platinum: int,
        total: int,
        now: float,
    ) -> None:
        """Insert the idempotency journal row (PK sale_key; duplicate raises)."""
        self.db.execute(
            "INSERT INTO wf_sale_applied (sale_key, account, order_id, obs_id, qty, platinum, "
            "total, applied_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sale_key,
                str(account),
                str(order_id),
                None if obs_id is None else int(obs_id),
                int(qty),
                int(platinum),
                int(total),
                float(now),
            ),
        )

    def reduce_baseline(self, obs: Mapping[str, Any], qty: int, now: float) -> None:
        """baseline_qty -= qty for the confirmed part (seen row must stay consistent)."""
        acct = str(obs["account"])
        oid = str(obs["order_id"])
        row = self.db.query_one(
            "SELECT * FROM wf_orders_seen WHERE account=? AND order_id=?", (acct, oid)
        )
        if row is not None and self._valid_seen(row):
            base = max(0, int(row["baseline_qty"]) - int(qty))
            quantity = int(row["quantity"])
            state = "active" if quantity > 0 else "gone"
            self.db.execute(
                "UPDATE wf_orders_seen SET baseline_qty=?, quantity=?, state=?, last_seen=?, "
                "source='confirmed_sale' WHERE account=? AND order_id=?",
                (base, quantity, state, now, acct, oid),
            )
            return
        # The baseline row is missing/corrupt: rebuild the settled baseline from the
        # observation itself (still no loss of the remaining pending quantity).
        base = max(0, int(obs.get("baseline_qty") or 0) - int(qty))
        order = {
            "id": oid,
            "itemId": str(obs.get("item_id") or ""),
            "platinum": int(obs.get("platinum") or 0),
            "quantity": base,
            "perTrade": int(obs.get("per_trade") or 1),
            "rank": obs.get("rank"),
        }
        self._upsert_seen(
            acct,
            order,
            baseline=base,
            quantity=int(obs.get("observed_qty") or 0),
            state="active" if int(obs.get("observed_qty") or 0) > 0 else "gone",
            source="confirmed_sale",
            now=now,
        )

    def insert_remainder(
        self, obs: Mapping[str, Any], remaining: int, qty_done: int, now: float
    ) -> int:
        """After a partial confirm, open a fresh pending row for the unexplained rest."""
        acct = str(obs["account"])
        order = self._order_from_obs(obs)
        evidence = {
            "kind": "remaining_after_partial_confirm",
            "parent_obs_id": int(obs["id"]),
            "confirmed_qty": int(qty_done),
            "remaining_qty": int(remaining),
            "source": "confirm",
        }
        return self._insert_pending(
            acct,
            order,
            baseline=int(obs.get("baseline_qty") or 0) - int(qty_done),
            observed=int(obs.get("observed_qty") or 0),
            delta=int(remaining),
            reason=str(obs.get("reason") or ""),
            evidence=evidence,
            now=now,
        )

    @staticmethod
    def _order_from_obs(obs: Mapping[str, Any]) -> dict[str, Any]:
        base: dict[str, Any] = {}
        raw = obs.get("order_json")
        if isinstance(raw, str) and raw:
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, Mapping):
                base.update(parsed)
        base.update(
            {
                "id": str(obs.get("order_id") or base.get("id") or ""),
                "itemId": str(obs.get("item_id") or base.get("itemId") or ""),
                "type": "sell",
                "platinum": int(obs.get("platinum") or 0),
                "perTrade": int(obs.get("per_trade") or 1),
                "quantity": int(obs.get("baseline_qty") or 0),
                "rank": obs.get("rank"),
            }
        )
        if base.get("visible") is None:
            base["visible"] = True
        return base

    def reject(self, obs_id: int, account: str, now: float) -> bool:
        """pending → rejected; baseline := observed (the user says «this is not a sale»)."""
        acct = str(account or "").strip()
        with self.db.transaction():
            obs = self.get_pending(obs_id, acct)
            if obs is None:
                return False
            n = self.db.execute(
                "UPDATE wf_sale_observations SET state='rejected', confirmed_at=?, confirmed_qty=0 "
                "WHERE id=? AND account=? AND state='pending'",
                (float(now), int(obs_id), acct),
            )
            if n != 1:
                return False
            observed = int(obs.get("observed_qty") or 0)
            self.db.execute(
                "UPDATE wf_orders_seen SET baseline_qty=?, quantity=?, state=?, last_seen=?, "
                "source='rejected' WHERE account=? AND order_id=?",
                (
                    observed,
                    observed,
                    "active" if observed > 0 else "gone",
                    float(now),
                    acct,
                    str(obs["order_id"]),
                ),
            )
            return True

    # ------------------------------------------------------------------ own actions (suppression)
    def mark_own_removed(self, account: str, order_id: str, *, now: Optional[float] = None) -> list[int]:
        """Our successful DELETE (NOT a 404): baseline=0 and pending observations obsoleted."""
        acct = str(account or "").strip()
        oid = str(order_id or "").strip()
        if not acct or not oid:
            return []
        when = self._now(now)
        with self.db.transaction():
            ids = self._obsolete_pending(acct, oid, when)
            self.db.execute(
                "UPDATE wf_orders_seen SET baseline_qty=0, quantity=0, state='gone', "
                "last_seen=?, source='own_delete' WHERE account=? AND order_id=?",
                (when, acct, oid),
            )
            return ids

    def mark_own_updated(
        self,
        account: str,
        order_id: str,
        quantity: int,
        *,
        order: Optional[Mapping[str, Any]] = None,
        now: Optional[float] = None,
    ) -> list[int]:
        """Our successful quantity PATCH: baseline=quantity and pending obsoleted."""
        acct = str(account or "").strip()
        oid = str(order_id or "").strip()
        qty = _int(quantity)
        if not acct or not oid or qty is None or qty < 0:
            raise ValueError("invalid own order update")
        when = self._now(now)
        with self.db.transaction():
            ids = self._obsolete_pending(acct, oid, when)
            row = self.db.query_one(
                "SELECT * FROM wf_orders_seen WHERE account=? AND order_id=?", (acct, oid)
            )
            if row is not None and order is not None:
                merged = dict(self._row_to_order(row))
                merged.update(dict(order))
                merged["quantity"] = qty
                self._upsert_seen(
                    acct,
                    merged,
                    baseline=qty,
                    quantity=qty,
                    state="active" if qty > 0 else "gone",
                    source="own_update",
                    now=when,
                )
            else:
                self.db.execute(
                    "UPDATE wf_orders_seen SET baseline_qty=?, quantity=?, state=?, last_seen=?, "
                    "source='own_update' WHERE account=? AND order_id=?",
                    (qty, qty, "active" if qty > 0 else "gone", when, acct, oid),
                )
            return ids

    def mark_own_sold(
        self,
        account: str,
        order: Mapping[str, Any],
        sold: int,
        *,
        remaining: Optional[int] = None,
        now: Optional[float] = None,
    ) -> list[int]:
        """Our explicit «Продано» (DELETE or PATCH): baseline=remaining, pending obsoleted."""
        acct = str(account or "").strip()
        oid = str(order.get("id") or "").strip()
        if not acct or not oid:
            return []
        when = self._now(now)
        with self.db.transaction():
            ids = self._obsolete_pending(acct, oid, when)
            row = self.db.query_one(
                "SELECT * FROM wf_orders_seen WHERE account=? AND order_id=?", (acct, oid)
            )
            if remaining is not None:
                new_base = max(0, int(remaining))
            elif row is not None and self._valid_seen(row):
                new_base = max(0, int(row["baseline_qty"]) - max(0, int(sold)))
            else:
                new_base = max(0, int(order.get("quantity") or 0) - max(0, int(sold)))
            merged = dict(order)
            merged["id"] = oid
            merged["quantity"] = new_base
            self._upsert_seen(
                acct,
                merged,
                baseline=new_base,
                quantity=new_base,
                state="active" if new_base > 0 else "gone",
                source="own_sold",
                now=when,
            )
            return ids

    @staticmethod
    def _row_to_order(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": str(row.get("order_id") or ""),
            "itemId": str(row.get("item_id") or ""),
            "type": "sell",
            "platinum": int(row.get("platinum") or 0),
            "quantity": int(row.get("quantity") or 0),
            "perTrade": int(row.get("per_trade") or 1),
            "rank": row.get("rank"),
            "visible": bool(row.get("visible")),
            "createdAt": row.get("created_at"),
            "updatedAt": row.get("updated_at"),
        }
