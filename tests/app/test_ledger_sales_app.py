"""0.6.4: продажи WFM → LedgerX (списание предмета, платина в ledger_plat), relic_open по owned."""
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
        "SELECT id, ru_name, game_ref FROM items "
        "WHERE is_prime = 1 AND game_ref IS NOT NULL AND game_ref != '' "
        "AND category IN ('prime_blueprint', 'prime_part') LIMIT 1"
    )
    assert row is not None
    return row


def test_wf_sale_decrements_ledger_and_records_platinum(temp_data_dir):
    """Stage 6: исчезновение ордера → pending (без списания); confirm применяет продажу."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.clear()
        app.ledger.apply_snapshot(snap, "seed")
        app._account_user = {"id": "acc-1", "ingame_name": "Tenno"}
        order = {"id": "o1", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 2, "visible": True}
        app._handle_account_result("orders", [order])  # первый валидный список — только seed
        assert app.market_pending_sales() == []
        assert app.ledger.state()["stack"].get(ref) == 5
        app._handle_account_result("orders", [])  # ордер исчез → pending, не продажа
        pending = app.market_pending_sales()
        assert len(pending) == 1 and pending[0]["delta_qty"] == 2
        assert pending[0]["reason"] == "disappeared" and pending[0]["name"]
        assert pending[0]["total"] == 14
        assert app.ledger.state()["stack"].get(ref) == 5
        assert app.ledger.plat_tx() == []
        assert app.market_confirm_wf_sale(pending[0]["id"]) is True
        assert app.market_pending_sales() == []
        assert app.ledger.state()["stack"].get(ref) == 3
        ev = app.ledger.events(limit=3)
        assert ev[0]["reason"] == "sale" and ev[0]["delta"] == -2
        tx = app.ledger.plat_tx()
        assert tx and tx[0]["delta"] == 14 and tx[0]["qty"] == 2 and tx[0]["unit_price"] == 7
        assert tx[0]["category"] == "prime_junk"
        # Повторный confirm / следующий poll не применяют продажу второй раз.
        assert app.market_confirm_wf_sale(pending[0]["id"]) is False
        app._handle_account_result("orders", [])
        assert app.market_pending_sales() == []
        assert len(app.ledger.plat_tx()) == 1
        assert app.ledger.state()["stack"].get(ref) == 3
    finally:
        app.shutdown()


def test_wf_sale_after_snapshot_decrements_live_state_and_keeps_deficit(temp_data_dir):
    """0.9.x/6: pending не меняет state; confirm уменьшает state и оставляет старую недостачу."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        snap.platinum = 100
        app.ledger.apply_snapshot(snap, "seed")
        snap2 = InventorySnapshot()
        snap2.stacks = {ref: 3}
        snap2.platinum = 100
        app.ledger.apply_snapshot(snap2, "alecaframe", recipes=app.recipes)
        un = app.ledger.unresolved()
        assert len(un) == 1 and un[0]["delta"] == -2
        app._account_user = {"id": "acc-2", "ingame_name": "Tenno"}
        order = {"id": "o2", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 2, "visible": True}
        app._handle_account_result("orders", [order])  # seed baseline
        app._handle_account_result("orders", [])
        pending = app.market_pending_sales()
        assert len(pending) == 1
        assert app.ledger.state()["stack"].get(ref) == 3  # pending ничего не списал
        assert app.ledger.plat_tx() == []
        assert app.market_confirm_wf_sale(pending[0]["id"]) is True
        # The sale decrements the current state at once (3 → 1); the old snapshot
        # deficit stays available for a separate explanation and is not consumed.
        assert app.ledger.state()["stack"].get(ref) == 1
        un = app.ledger.unresolved()
        assert len(un) == 1 and un[0]["delta"] == -2
        ev = [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"]
        assert ev and ev[0]["delta"] == -2
        # Known sale amount is credited in full once: live wallet = 100 + 14.
        assert app.ledger.platinum_report()["balance_now"] == 114
        assert len(app.ledger.plat_tx()) == 1 and app.ledger.plat_tx()[0]["delta"] == 14
        # The next snapshot reflects the actual post-sale count → no new deficit and
        # no negative state; the old deficit remains only as history.
        snap3 = InventorySnapshot()
        snap3.stacks = {ref: 1}
        snap3.platinum = 100  # this snapshot does not include the sale yet
        app.ledger.apply_snapshot(snap3, "alecaframe")
        assert app.ledger.state()["stack"].get(ref) == 1
        assert [e for e in app.ledger.events(limit=20) if e["reason"] == "snapshot"] == un
        assert app.ledger.platinum_report()["balance_now"] == 114
        snap4 = InventorySnapshot()
        snap4.stacks = {ref: 1}
        snap4.platinum = 114  # the snapshot now includes the sale
        app.ledger.apply_snapshot(snap4, "alecaframe")
        assert app.ledger.platinum_report()["balance_now"] == 114
        assert app.ledger.wallet_state()["pending"] == []
    finally:
        app.shutdown()


def test_wf_order_removed_by_us_is_not_a_sale(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.apply_snapshot(snap, "seed")
        order = {"id": "o3", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 2, "visible": True}
        app._orders_fetched_at = int(time.time()) - 300
        app._my_orders = [order]
        app._wf_order_removed.add("o3")
        app._handle_account_result("orders", [])
        assert app.ledger.state()["stack"].get(ref) == 5
        assert app.ledger.plat_tx() == []
    finally:
        app.shutdown()


def test_wf_partial_quantity_sale(temp_data_dir):
    """Stage 6: уменьшение количества → pending, confirm списывает только Δ."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.apply_snapshot(snap, "seed")
        app._account_user = {"id": "acc-4", "ingame_name": "Tenno"}
        app._handle_account_result(
            "orders",
            [{"id": "o4", "itemId": item["id"], "type": "sell", "platinum": 3,
              "quantity": 4, "visible": True}],
        )
        app._handle_account_result(
            "orders",
            [{"id": "o4", "itemId": item["id"], "type": "sell", "platinum": 3,
              "quantity": 1, "visible": True}],
        )
        pending = app.market_pending_sales()
        assert [(p["delta_qty"], p["baseline_qty"], p["observed_qty"]) for p in pending] == [
            (3, 4, 1)
        ]
        assert pending[0]["reason_text"] == "количество 4→1"
        assert app.ledger.state()["stack"].get(ref) == 5
        assert app.ledger.plat_tx() == []
        assert app.market_confirm_wf_sale(pending[0]["id"]) is True
        assert app.ledger.state()["stack"].get(ref) == 2  # продано 3
        assert app.ledger.plat_tx()[0]["delta"] == 9
    finally:
        app.shutdown()


def test_relic_open_ambiguity_narrowed_by_owned(temp_data_dir):
    """0.6.4: в пуле два релика с этой наградой, но в наличии только один → списываем его."""
    app = _app()
    try:
        row = app.db.query_one(
            "SELECT game_ref FROM relic_rewards GROUP BY game_ref "
            "HAVING COUNT(DISTINCT relic_uid) >= 2 LIMIT 1"
        )
        assert row is not None
        reward = row["game_ref"]
        cands = app.db.query(
            "SELECT DISTINCT relic_uid FROM relic_rewards WHERE game_ref = ?", (reward,)
        )
        uid = cands[0]["relic_uid"]
        other = cands[1]["relic_uid"]
        snap = InventorySnapshot()
        snap.stacks = {uid: 2}
        snap.relic_counts = {uid: 2}
        app.ledger.clear()
        app.ledger.apply_snapshot(snap, "seed")
        app.state_machine.relic_uids = [uid, other]
        path = reward.replace("/Lotus/", "/Lotus/StoreItems/", 1) if "/Recipes/" in reward else reward
        app._ledger_record_reward(path)
        assert app.ledger.state()["stack"].get(uid) == 1
        ev = [e for e in app.ledger.events(limit=6) if e["reason"] == "relic_open"]
        assert ev and ev[0]["delta"] == -1
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- 0.6.5: кнопка «Продано»
def test_market_mark_sold_records_sale_and_removes_order(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 4}
        app.ledger.apply_snapshot(snap, "seed")
        order = {"id": "s1", "itemId": item["id"], "type": "sell", "platinum": 9,
                 "quantity": 2, "visible": True}
        app._my_orders = [order]
        app._orders_fetched_at = int(time.time()) - 10
        app.refresh_my_orders = lambda quiet=False: None  # no network in tests
        calls: list[str] = []
        app._market_order_work = lambda action, fn, **kw: calls.append(action)
        app.market_mark_sold("s1")
        assert calls == ["sold"]
        assert "s1" in app._wf_sold_pending and app._wf_sold_pending["s1"]["sold"] == 2
        # DELETE на WFM прошёл → продажа записана
        app._handle_account_result("order_ok", {"action": "sold", "order": None})
        assert app.ledger.state()["stack"].get(ref) == 2
        tx = app.ledger.plat_tx()
        assert len(tx) == 1 and tx[0]["delta"] == 18 and tx[0]["qty"] == 2
        assert not app._wf_sold_pending and "s1" in app._wf_order_removed
        sale = [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"]
        assert sale and sale[0]["delta"] == -2
        # следующий refresh (ордер исчез) не записывает продажу второй раз
        app._my_orders = [order]
        app._orders_fetched_at = int(time.time()) - 10
        app._handle_account_result("orders", [])
        assert len(app.ledger.plat_tx()) == 1
        assert app.ledger.state()["stack"].get(ref) == 2
    finally:
        app.shutdown()


def test_market_mark_sold_error_records_nothing(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 4}
        app.ledger.apply_snapshot(snap, "seed")
        order = {"id": "s2", "itemId": item["id"], "type": "sell", "platinum": 9,
                 "quantity": 2, "visible": True}
        app._my_orders = [order]
        app._orders_fetched_at = int(time.time()) - 10
        app.refresh_my_orders = lambda quiet=False: None
        app._market_order_work = lambda action, fn, **kw: None
        app.market_mark_sold("s2")
        app._handle_account_result("order_err", {"action": "sold", "message": "boom"})
        assert not app._wf_sold_pending
        assert app.ledger.state()["stack"].get(ref) == 4  # не списали
        assert app.ledger.plat_tx() == []
    finally:
        app.shutdown()


def test_market_mark_sold_unknown_order_reports_error(temp_data_dir):
    app = _app()
    try:
        errs: list[str] = []
        app.error.connect(lambda s: errs.append(str(s)))
        app._market_order_work = lambda action, fn, **kw: (_ for _ in ()).throw(AssertionError("no call"))
        app.market_mark_sold("nope")
        assert errs and "не найден" in errs[-1]
        assert not app._wf_sold_pending
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- 0.6.7: цели, расходы, уведомления
def test_goal_notification_and_manual_expense(temp_data_dir):
    app = _app()
    notices: list[str] = []
    app.notice.connect(lambda s: notices.append(str(s)))
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.apply_snapshot(snap, "seed")
        app.set_platinum_goals(day=10)
        assert app.config.platinum_goal_day == 10
        notices.clear()
        # продажа на 14 пл. (7 × 2) → дневная цель (10) выполнена → уведомление
        app._ledger_wf_sale({"id": "g1", "itemId": item["id"], "platinum": 7, "quantity": 2}, 2, explicit=True)
        assert any("Дневная цель выполнена" in n for n in notices), notices
        # повторно за тот же день не уведомляет
        notices.clear()
        app._ledger_wf_sale({"id": "g2", "itemId": item["id"], "platinum": 1, "quantity": 1}, 1, explicit=True)
        assert not any("цель выполнена" in n for n in notices), notices
        # ручной расход → spent + категория purchase
        assert app.add_manual_plat(-20, "purchase", "Слоты", "") is True
        rep = app.platinum_report()
        assert rep["today"]["spent"] == 20
        assert rep["today"]["expense_categories"].get("purchase") == 20
        assert rep["today"]["expense_count"] == 1
    finally:
        app.shutdown()


def test_set_platinum_goal_below_earned_notifies_once(temp_data_dir):
    app = _app()
    notices: list[str] = []
    app.notice.connect(lambda s: notices.append(str(s)))
    try:
        item = _prime_item(app)
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {item["game_ref"]: 5}
        app.ledger.apply_snapshot(snap, "seed")
        app.add_manual_plat(25, "trade", "Продажа", "")
        notices.clear()
        app.set_platinum_goals(week=20)
        assert any("Недельная цель выполнена" in n for n in notices), notices
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- 0.6.10: «Продано» — сколько штук
class _FakeAcc:
    """Фейковый аккаунт для воркера market_mark_sold: свежий список ордеров + PATCH/DELETE."""

    def __init__(self, fresh: list[dict]) -> None:
        self.fresh = [dict(o) for o in fresh]
        self.called: list[tuple] = []

    def my_orders(self) -> list[dict]:
        return [dict(o) for o in self.fresh]

    def update_order(self, oid: str, **kw) -> dict:
        self.called.append(("update", oid, kw))
        return {"id": oid, **kw}

    def delete_order(self, oid: str) -> dict:
        self.called.append(("delete", oid))
        return {"id": oid}


def _capture_work(app) -> list:
    work: list = []
    app._market_order_work = lambda action, fn, **kw: work.append((action, fn, kw))
    app.refresh_my_orders = lambda quiet=False: None
    return work


def test_partial_sale_records_only_sold_and_keeps_lot(temp_data_dir):
    """0.6.10: продано 1 из 7 → −1, +8 пл., PATCH quantity=6 (лот остаётся), без двойного учёта."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 7}
        app.ledger.apply_snapshot(snap, "seed")
        order = {"id": "p1", "itemId": item["id"], "type": "sell", "platinum": 8,
                 "quantity": 7, "visible": True}
        app._my_orders = [order]
        app._orders_fetched_at = int(time.time()) - 10
        work = _capture_work(app)
        app.market_mark_sold("p1", 1)
        action, fn, kw = work[-1]
        assert action == "sold" and kw.get("order_id") == "p1"
        acc = _FakeAcc([order])
        res = fn(acc)
        assert res == {"id": "p1", "mode": "partial", "remaining": 6}
        assert acc.called == [("update", "p1", {"quantity": 6})]  # НЕ delete
        # PATCH прошёл → продажа записана только на 1 шт.
        app._handle_account_result("order_ok", {"action": "sold", "order": res, "id": "p1"})
        assert app.ledger.state()["stack"].get(ref) == 6
        tx = app.ledger.plat_tx()
        assert len(tx) == 1 and tx[0]["delta"] == 8 and tx[0]["qty"] == 1
        ev = [e for e in app.ledger.events(limit=6) if e["reason"] == "sale"]
        assert ev and ev[0]["delta"] == -1
        assert app._wf_update_expected.get("p1") == 6
        assert "p1" not in app._wf_order_removed
        # приходит список с quantity 6 → это наш PATCH, НЕ вторая продажа
        app._my_orders = [order]
        app._handle_account_result("orders", [dict(order, quantity=6)])
        assert len(app.ledger.plat_tx()) == 1
        assert app.ledger.state()["stack"].get(ref) == 6
        assert "p1" not in app._wf_update_expected
    finally:
        app.shutdown()


def test_partial_sale_uses_fresh_qty_when_cache_is_stale(temp_data_dir):
    """Кэш ордера устарел (1 шт.), а на WFM реально 7: 1 продано → PATCH 6, а не DELETE."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 7}
        app.ledger.apply_snapshot(snap, "seed")
        stale = {"id": "p2", "itemId": item["id"], "type": "sell", "platinum": 8,
                 "quantity": 1, "visible": True}
        app._my_orders = [stale]  # кэш отстал
        app._orders_fetched_at = int(time.time()) - 10
        work = _capture_work(app)
        app.market_mark_sold("p2", 1)  # «продал 1»
        _, fn, _kw = work[-1]
        acc = _FakeAcc([dict(stale, quantity=7)])  # свежий WFM: 7 шт.
        res = fn(acc)
        assert res == {"id": "p2", "mode": "partial", "remaining": 6}
        assert acc.called == [("update", "p2", {"quantity": 6})]
        app._handle_account_result("order_ok", {"action": "sold", "order": res, "id": "p2"})
        assert app.ledger.state()["stack"].get(ref) == 6
        assert app.ledger.plat_tx()[0]["delta"] == 8
    finally:
        app.shutdown()


def test_full_sale_when_qty_covers_fresh_order_uses_delete(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 2}
        app.ledger.apply_snapshot(snap, "seed")
        order = {"id": "p3", "itemId": item["id"], "type": "sell", "platinum": 8,
                 "quantity": 2, "visible": True}
        app._my_orders = [order]
        app._orders_fetched_at = int(time.time()) - 10
        work = _capture_work(app)
        app.market_mark_sold("p3", 2)
        _, fn, _kw = work[-1]
        acc = _FakeAcc([order])
        res = fn(acc)
        assert res == {"id": "p3", "mode": "full", "remaining": 0}
        assert acc.called == [("delete", "p3")]
        app._handle_account_result("order_ok", {"action": "sold", "order": res, "id": "p3"})
        assert not app.ledger.state()["stack"].get(ref)  # 0 → строки нет
        assert app.ledger.plat_tx()[0]["delta"] == 16 and app.ledger.plat_tx()[0]["qty"] == 2
        assert "p3" in app._wf_order_removed
    finally:
        app.shutdown()


def test_own_quantity_edit_is_not_a_sale(temp_data_dir):
    """0.6.10: правка количества через «Изменить» (PATCH) больше не пишет продажу."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.apply_snapshot(snap, "seed")
        order = {"id": "e1", "itemId": item["id"], "type": "sell", "platinum": 12,
                 "quantity": 5, "visible": True}
        app._my_orders = [order]
        app._orders_fetched_at = int(time.time()) - 10
        app.refresh_my_orders = lambda quiet=False: None
        app._market_order_work = lambda action, fn, **kw: None
        app.market_update_order("e1", platinum=12, quantity=2, visible=True)
        assert app._wf_update_expected.get("e1") == 2
        app._handle_account_result("order_ok", {"action": "update", "order": {"id": "e1"}})
        app._handle_account_result("orders", [dict(order, quantity=2)])
        assert app.ledger.state()["stack"].get(ref) == 5  # не списали
        assert app.ledger.plat_tx() == []
        assert [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"] == []
        assert "e1" not in app._wf_update_expected  # ожидание израсходовано
    finally:
        app.shutdown()


def test_overlapping_sold_actions_are_attributed_by_id(temp_data_dir):
    """0.6.10: два «Продано» подряд — каждый order_ok пишет свой ордер (pending по id)."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.apply_snapshot(snap, "seed")
        a = {"id": "A", "itemId": item["id"], "type": "sell", "platinum": 5,
             "quantity": 2, "visible": True}
        b = {"id": "B", "itemId": item["id"], "type": "sell", "platinum": 7,
             "quantity": 1, "visible": True}
        app._my_orders = [a, b]
        app._orders_fetched_at = int(time.time()) - 10
        work = _capture_work(app)
        app.market_mark_sold("A", 1)
        app.market_mark_sold("B", 1)
        assert set(app._wf_sold_pending) == {"A", "B"}
        # A: частичная (2→1)
        app._handle_account_result(
            "order_ok", {"action": "sold", "order": {"id": "A", "mode": "partial", "remaining": 1}, "id": "A"}
        )
        assert app.ledger.state()["stack"].get(ref) == 4
        assert app.ledger.plat_tx()[0]["delta"] == 5 and app.ledger.plat_tx()[0]["qty"] == 1
        assert app._wf_update_expected.get("A") == 1 and "B" in app._wf_sold_pending
        # B: полная
        app._handle_account_result(
            "order_ok", {"action": "sold", "order": {"id": "B", "mode": "full", "remaining": 0}, "id": "B"}
        )
        assert app.ledger.state()["stack"].get(ref) == 3
        assert app.ledger.plat_tx()[0]["delta"] == 7 and app.ledger.plat_tx()[0]["qty"] == 1
        assert "B" in app._wf_order_removed and not app._wf_sold_pending
        # A-шный PATCH отражается в списке (qty 1) → не продажа
        app._my_orders = [a, b]
        app._handle_account_result("orders", [dict(a, quantity=1)])
        assert app.ledger.state()["stack"].get(ref) == 3
        assert len(app.ledger.plat_tx()) == 2
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- 0.6.10: ещё фиксы из ревью
def test_bulk_order_per_trade_price(temp_data_dir):
    """perTrade: «platinum» — цена за пачку; 60 пл. за 6 шт × 12 шт = 120 пл. (а не 720)."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 30}
        app.ledger.apply_snapshot(snap, "seed")
        order = {"id": "b1", "itemId": item["id"], "type": "sell", "platinum": 60,
                 "perTrade": 6, "quantity": 12, "visible": True}
        app._ledger_wf_sale(order, 12, explicit=True)
        tx = app.ledger.plat_tx()[0]
        assert tx["delta"] == 120 and tx["qty"] == 12 and tx["unit_price"] == 10
        app._ledger_wf_sale(order, 6, explicit=True)  # частичная: 6 шт = одна пачка
        tx = app.ledger.plat_tx()[0]
        assert tx["delta"] == 60 and tx["qty"] == 6
        assert app.ledger.state()["stack"].get(ref) == 12
    finally:
        app.shutdown()


def test_cancel_404_already_gone_still_records_sale(temp_data_dir):
    """DELETE 404 (ордер уже исчез) не помечается «нашим снятием» → pending, не автосписание."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.apply_snapshot(snap, "seed")
        app._account_user = {"id": "acc-404", "ingame_name": "Tenno"}
        order = {"id": "del404", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 2, "visible": True}
        app._handle_account_result("orders", [order])  # seed baseline
        app.refresh_my_orders = lambda quiet=False: None
        app._market_order_work = lambda action, fn, **kw: None
        app.market_delete_order("del404")
        assert "del404" in app._wf_delete_pending
        app._handle_account_result(
            "order_ok", {"action": "delete", "order": {"already_gone": True, "id": "del404"}, "id": "del404"}
        )
        assert "del404" not in app._wf_order_removed and not app._wf_delete_pending
        app._handle_account_result("orders", [])
        pending = app.market_pending_sales()
        assert len(pending) == 1 and pending[0]["order_id"] == "del404"
        assert app.ledger.state()["stack"].get(ref) == 5
        assert app.ledger.plat_tx() == []
        assert app.market_confirm_wf_sale(pending[0]["id"]) is True
        assert app.ledger.state()["stack"].get(ref) == 3
        tx = app.ledger.plat_tx()
        assert tx and tx[0]["delta"] == 14 and tx[0]["qty"] == 2
    finally:
        app.shutdown()


def test_bulk_cancel_all_orders_is_not_a_sale(wait_until, temp_data_dir, qapp):
    """0.8.2: массовая «Отменить всё» — наше снятие; LedgerX не пишет продажу/платину."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.apply_snapshot(snap, "seed")
        order = {"id": "bulk1", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 2, "visible": True}
        app._my_orders = [order]
        app._orders_fetched_at = int(time.time()) - 10

        deleted: list[str] = []

        class _Acc:
            def delete_order(self, oid):
                deleted.append(oid)
                return {"deleted": True, "id": oid}

        app.account = _Acc()
        app.refresh_my_orders = lambda quiet=False: None
        done: list = []
        notices: list[str] = []
        app.orders_bulk_done.connect(done.append)
        app.notice.connect(notices.append)

        app.market_cancel_all_orders(["bulk1"])
        assert "bulk1" in app._wf_delete_pending
        assert wait_until(lambda: bool(done), timeout=5.0)
        assert deleted == ["bulk1"]
        assert "bulk1" in app._wf_order_removed and not app._wf_delete_pending
        assert any("отменено ордеров: 1" in n for n in notices)

        # Следующий опрос WFM: ордера нет, но это наше снятие, а не продажа.
        app._handle_account_result("orders", [])
        assert app.ledger.state()["stack"].get(ref) == 5
        assert app.ledger.plat_tx() == []
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- 0.6.11: сеты и очереди недостач
def test_set_sale_decrements_parts_not_built_root(temp_data_dir):
    """0.6.11: продажа «Комплекта» списывает его blueprint-части, а не built-root (собранный фрейм)."""
    app = _app()
    try:
        row = app.db.query_one("SELECT id, ru_name FROM items WHERE slug = 'frost_prime_set' LIMIT 1")
        assert row is not None
        set_id = row["id"]
        parts = app.catalog.set_parts(set_id, include_root=False)
        refs = [str(p["game_ref"]) for p in parts if p.get("game_ref")]
        assert len(refs) >= 2 and all(int(p.get("qty_required") or 1) == 1 for p in parts)
        root_ref = str((app.catalog.get_item(set_id) or {}).get("game_ref") or "")
        assert root_ref and root_ref not in refs
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {r: 1 for r in refs}
        snap.equipment = {root_ref: 1}
        app.ledger.apply_snapshot(snap, "seed")
        order = {"id": "set1", "itemId": set_id, "type": "sell", "platinum": 120, "quantity": 1}
        app._ledger_wf_sale(order, 1, explicit=True)
        st = app.ledger.state()
        for r in refs:
            assert not st.get("stack", {}).get(r), r  # все части списаны
        assert st.get("equip", {}).get(root_ref) == 1  # собранный фрейм не тронут
        evs = [e for e in app.ledger.events(limit=20) if e["reason"] == "sale"]
        assert len(evs) == len(refs)
        assert {e["ref"] for e in evs} == set(refs)
        assert all(e["delta"] == -1 for e in evs)
        assert app.ledger.plat_tx()[0]["delta"] == 120
        assert app.catalog.find_item_by_game_ref(root_ref) is not None
    finally:
        app.shutdown()


def test_set_sale_with_qty_required(temp_data_dir):
    """Комплект с парными частями (qty_required=2): продажа 1 сета списывает по 2 шт. каждой части."""
    app = _app()
    try:
        row = app.db.query_one(
            "SELECT sp.set_id AS id FROM set_parts sp WHERE sp.is_root = 0 AND sp.qty_required = 2 LIMIT 1"
        )
        assert row is not None
        set_id = row["id"]
        parts = app.catalog.set_parts(set_id, include_root=False)
        refs = {str(p["game_ref"]): int(p.get("qty_required") or 1) for p in parts if p.get("game_ref")}
        assert any(q == 2 for q in refs.values())
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = dict(refs)
        app.ledger.apply_snapshot(snap, "seed")
        name = str((app.catalog.get_item(set_id) or {}).get("ru_name") or "")
        order = {"id": "set2", "itemId": set_id, "type": "sell", "platinum": 50, "quantity": 1}
        app._ledger_wf_sale(order, 1, explicit=True)
        st = app.ledger.state()
        for r, need in refs.items():
            assert not st.get("stack", {}).get(r), (r, need, name)
        assert app.ledger.plat_tx()[0]["delta"] == 50
    finally:
        app.shutdown()


def test_set_sale_after_snapshot_keeps_deficits_and_credits_platinum_once(temp_data_dir):
    """0.9.x: снимок уже списал части сета → продажа сета не уходит ниже 0, недостачи остаются."""
    app = _app()
    try:
        row = app.db.query_one("SELECT id FROM items WHERE slug = 'frost_prime_set' LIMIT 1")
        set_id = row["id"]
        parts = app.catalog.set_parts(set_id, include_root=False)
        refs = [str(p["game_ref"]) for p in parts if p.get("game_ref")]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {r: 1 for r in refs}
        app.ledger.apply_snapshot(snap, "seed")
        snap2 = InventorySnapshot()  # части пропали → 4 недостачи
        snap2.stacks = {}
        app.ledger.apply_snapshot(snap2, "alecaframe")
        assert len(app.ledger.unresolved()) == len(refs)
        order = {"id": "set3", "itemId": set_id, "type": "sell", "platinum": 120, "quantity": 1}
        app._ledger_wf_sale(order, 1, explicit=True)
        # Snapshot already took the parts to zero: the clamp applies nothing, no
        # sale event is invented, and the old deficits stay in «Сверка».
        assert len(app.ledger.unresolved()) == len(refs)
        assert app.ledger.state().get("stack", {}) == {}
        assert [e for e in app.ledger.events(limit=20) if e["reason"] == "sale"] == []
        # The full known set price is still credited exactly once.
        assert [t["delta"] for t in app.ledger.plat_tx()] == [120]
    finally:
        app.shutdown()


def test_sale_after_aggregated_deficit_decrements_state_and_keeps_deficit(temp_data_dir):
    """0.9.x: снимок записал общую недостачу −2; продажи сразу уменьшают state, недостача остаётся."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.apply_snapshot(snap, "seed")
        snap2 = InventorySnapshot()
        snap2.stacks = {ref: 3}  # снимок уже списал 2
        app.ledger.apply_snapshot(snap2, "alecaframe")
        assert [e["delta"] for e in app.ledger.unresolved()] == [-2]
        order = {"id": "ag1", "itemId": item["id"], "type": "sell", "platinum": 7, "quantity": 1}
        app._ledger_wf_sale(order, 1, explicit=True)
        assert app.ledger.state()["stack"].get(ref) == 2  # 3 − 1: списание сразу
        un = app.ledger.unresolved()
        assert len(un) == 1 and un[0]["delta"] == -2  # старая недостача не тронута
        app._ledger_wf_sale(order, 1, explicit=True)
        assert app.ledger.state()["stack"].get(ref) == 1
        assert [e["delta"] for e in app.ledger.unresolved()] == [-2]
        evs = [e for e in app.ledger.events(limit=20) if e["reason"] == "sale"]
        assert len(evs) == 2 and sum(e["delta"] for e in evs) == -2
        assert [t["delta"] for t in app.ledger.plat_tx()] == [7, 7]
        # A snapshot of the actual post-sale count (1) adds no new deficit.
        snap3 = InventorySnapshot()
        snap3.stacks = {ref: 1}
        app.ledger.apply_snapshot(snap3, "alecaframe")
        assert app.ledger.state()["stack"].get(ref) == 1
        assert [e["delta"] for e in app.ledger.unresolved()] == [-2]
    finally:
        app.shutdown()


def test_sale_after_partial_deficit(temp_data_dir):
    """0.9.x: снимок записал −1, затем продажа 3 сразу уменьшает state 4 → 1; недостача остаётся."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.apply_snapshot(snap, "seed")
        snap2 = InventorySnapshot()
        snap2.stacks = {ref: 4}
        app.ledger.apply_snapshot(snap2, "alecaframe")
        assert [e["delta"] for e in app.ledger.unresolved()] == [-1]
        order = {"id": "pd1", "itemId": item["id"], "type": "sell", "platinum": 5, "quantity": 3}
        app._ledger_wf_sale(order, 3, explicit=True)
        assert app.ledger.state()["stack"].get(ref) == 1  # 4 − 3
        assert [e["delta"] for e in app.ledger.unresolved()] == [-1]
        evs = [e for e in app.ledger.events(limit=20) if e["reason"] == "sale"]
        assert sum(e["delta"] for e in evs) == -3
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- 0.7.0: онбординг
def test_welcome_seen_flag_and_mark(temp_data_dir):
    app = _app()
    try:
        assert app.config.welcome_seen is False  # по умолчанию приветствие покажется один раз
        app.mark_welcome_seen()
        assert app.config.welcome_seen is True
    finally:
        app.shutdown()
