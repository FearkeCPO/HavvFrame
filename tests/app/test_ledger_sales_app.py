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
        "WHERE is_prime = 1 AND game_ref IS NOT NULL AND game_ref != '' LIMIT 1"
    )
    assert row is not None
    return row


def test_wf_sale_decrements_ledger_and_records_platinum(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.clear()
        app.ledger.apply_snapshot(snap, "seed")
        order = {"id": "o1", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 2, "visible": True}
        app._orders_fetched_at = int(time.time()) - 300
        app._my_orders = [order]
        app._handle_account_result("orders", [])  # ордер исчез → продажа
        assert app.ledger.state()["stack"].get(ref) == 3
        ev = app.ledger.events(limit=3)
        assert ev[0]["reason"] == "sale" and ev[0]["delta"] == -2
        tx = app.ledger.plat_tx()
        assert tx and tx[0]["delta"] == 14 and tx[0]["qty"] == 2 and tx[0]["unit_price"] == 7
        assert tx[0]["category"] == "prime_junk"
    finally:
        app.shutdown()


def test_wf_sale_after_snapshot_resolves_deficit(temp_data_dir):
    """Снимок уже списал предмет → продажа не списывает второй раз, а закрывает недостачу."""
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.apply_snapshot(snap, "seed")
        snap2 = InventorySnapshot()
        snap2.stacks = {ref: 3}
        app.ledger.apply_snapshot(snap2, "alecaframe", recipes=app.recipes)
        un = app.ledger.unresolved()
        assert len(un) == 1 and un[0]["delta"] == -2
        order = {"id": "o2", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 2, "visible": True}
        app._orders_fetched_at = int(time.time()) - 300
        app._my_orders = [order]
        app._handle_account_result("orders", [])
        assert app.ledger.unresolved() == []
        assert app.ledger.state()["stack"].get(ref) == 3  # не 1
        ev = [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"]
        assert ev and ev[0]["delta"] == -2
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
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        app.ledger.apply_snapshot(snap, "seed")
        app._orders_fetched_at = int(time.time()) - 300
        app._my_orders = [{"id": "o4", "itemId": item["id"], "type": "sell",
                           "platinum": 3, "quantity": 4, "visible": True}]
        app._handle_account_result(
            "orders",
            [{"id": "o4", "itemId": item["id"], "type": "sell", "platinum": 3,
              "quantity": 1, "visible": True}],
        )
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
        app._market_order_work = lambda action, fn: calls.append(action)
        app.market_mark_sold("s1")
        assert calls == ["sold"]
        assert app._wf_sold_pending and app._wf_sold_pending["id"] == "s1"
        # DELETE на WFM прошёл → продажа записана
        app._handle_account_result("order_ok", {"action": "sold", "order": None})
        assert app.ledger.state()["stack"].get(ref) == 2
        tx = app.ledger.plat_tx()
        assert len(tx) == 1 and tx[0]["delta"] == 18 and tx[0]["qty"] == 2
        assert app._wf_sold_pending is None and "s1" in app._wf_order_removed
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
        app._market_order_work = lambda action, fn: None
        app.market_mark_sold("s2")
        app._handle_account_result("order_err", {"action": "sold", "message": "boom"})
        assert app._wf_sold_pending is None
        assert app.ledger.state()["stack"].get(ref) == 4  # не списали
        assert app.ledger.plat_tx() == []
    finally:
        app.shutdown()


def test_market_mark_sold_unknown_order_reports_error(temp_data_dir):
    app = _app()
    try:
        errs: list[str] = []
        app.error.connect(lambda s: errs.append(str(s)))
        app._market_order_work = lambda action, fn: (_ for _ in ()).throw(AssertionError("no call"))
        app.market_mark_sold("nope")
        assert errs and "не найден" in errs[-1]
        assert app._wf_sold_pending is None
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
