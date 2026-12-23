"""0.9.x: live platinum wallet + immediate sale state decrement through the app."""
from __future__ import annotations

import sqlite3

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


def test_manual_plat_updates_live_view_profile_and_report(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 2}
        snap.platinum = 100
        snap.credits = 500
        snap.player_level = 12
        app.ledger.apply_snapshot(snap, "alecaframe", ts=100.0)
        # profile: even in alecaframe mode status() carries the live ledger wallet
        st = app.status()["inventory"]
        assert st["platinum"] == 100 and st["loaded"] is True
        assert app.ledger.platinum_report()["balance_now"] == 100
        # ledgerx: the service summary and snapshot read the same live number
        app.set_inventory_mode("ledgerx")
        assert app.inventory.summary()["platinum"] == 100
        assert app.snapshot.platinum == 100
        # manual income → live everywhere immediately (no new snapshot needed)
        assert app.add_manual_plat(25, "trade", "X", "") is True
        assert app.ledger.to_snapshot().platinum == 125
        assert app.ledger.balance_now() == 125
        assert app.inventory.summary()["platinum"] == 125
        assert app.snapshot.platinum == 125
        st = app.status()["inventory"]
        assert st["platinum"] == 125
        assert st["platinum_source"] == "snapshot+pending"
        assert st["platinum_confidence"] == "derived"
        rep = app.platinum_report()
        assert rep["balance_now"] == 125
        assert rep["balance_now_source"] == "snapshot+pending"
        # other currencies stay the last snapshot and are stamped as such
        assert app.inventory.summary()["credits"] == 500
        assert app.inventory.summary()["scalars_as_of"] == 100
        # a snapshot that already includes the manual op confirms it: no double add
        snap2 = InventorySnapshot()
        snap2.stacks = {ref: 2}
        snap2.platinum = 125
        snap2.credits = 500
        app.ledger.apply_snapshot(snap2, "alecaframe", ts=200.0)
        app._apply_inventory_view()
        assert app.snapshot.platinum == 125
        assert app.ledger.wallet_state()["pending"] == []
        assert app.ledger.platinum_report()["balance_now"] == 125
        # manual expense → live again
        assert app.add_manual_plat(-5, "purchase", "Y", "") is True
        assert app.snapshot.platinum == 120
        assert app.platinum_report()["balance_now"] == 120
        assert app.status()["inventory"]["platinum"] == 120
    finally:
        app.shutdown()


def test_manual_plat_without_anchor_is_unknown_live_not_zero(temp_data_dir):
    app = _app()
    try:
        app.ledger.clear()
        assert app.add_manual_plat(25, "trade", "X", "") is True
        assert app.ledger.to_snapshot().platinum is None
        assert app.ledger.balance_now() is None
        assert app.platinum_report()["balance_now"] is None
        assert app.status()["inventory"]["platinum"] is None
        assert app.inventory.summary()["platinum"] is None
        assert [p["delta"] for p in app.ledger.wallet_state()["pending"]] == [25]
        # the first snapshot anchors absolute B; pre-anchor pending is not added
        snap = InventorySnapshot()
        snap.stacks = {"/x": 1}
        snap.platinum = 200
        app.ledger.apply_snapshot(snap, "alecaframe")
        assert app.ledger.balance_now() == 200
        assert app.ledger.to_snapshot().platinum == 200
        conflict = app.ledger.wallet_state()["conflict"]
        assert conflict["reason"] == "no_anchor"
        assert conflict["pending"][0]["delta"] == 25
    finally:
        app.shutdown()


def test_sale_clamps_state_but_credits_full_platinum_and_refreshes_live(temp_data_dir):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.config.inventory_mode = "ledgerx"
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 1}
        snap.platinum = 100
        app.ledger.apply_snapshot(snap, "seed")
        app._apply_inventory_view()
        order = {"id": "o1", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 3, "visible": True}
        app._ledger_wf_sale(order, 3, explicit=True)
        assert app.ledger.state()["stack"].get(ref) is None  # 1 → 0 (row deleted)
        sale = [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"]
        assert len(sale) == 1 and sale[0]["delta"] == -1
        assert "запрошено: -3" in sale[0]["detail"]
        assert [t["delta"] for t in app.ledger.plat_tx()] == [21]  # full 7 × 3
        assert app.ledger.balance_now() == 121
        assert app.snapshot.platinum == 121
        assert app.inventory.summary()["platinum"] == 121
        assert app.platinum_report()["balance_now"] == 121
        assert app.status()["inventory"]["platinum"] == 121
    finally:
        app.shutdown()


def test_sale_rolls_back_state_and_platinum_together_on_db_error(temp_data_dir, monkeypatch):
    app = _app()
    try:
        item = _prime_item(app)
        ref = item["game_ref"]
        app.config.inventory_mode = "ledgerx"
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 2}
        snap.platinum = 100
        app.ledger.apply_snapshot(snap, "seed")
        app._apply_inventory_view()
        db = app.ledger.db
        real = db.execute

        def broken(sql, params=()):
            if sql.lstrip().startswith("INSERT INTO ledger_plat"):
                raise sqlite3.OperationalError("plat insert failed")
            return real(sql, params)

        monkeypatch.setattr(db, "execute", broken)
        order = {"id": "o2", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 1, "visible": True}
        app._ledger_wf_sale(order, 1, explicit=True)
        monkeypatch.setattr(db, "execute", real)
        assert app.ledger.state()["stack"].get(ref) == 2
        assert [e for e in app.ledger.events(limit=20) if e["reason"] == "sale"] == []
        assert app.ledger.plat_tx() == []
        assert app.ledger.balance_now() == 100
        assert app.ledger.wallet_state()["pending"] == []
        assert app.snapshot.platinum == 100
        # the same sale works once the DB is healthy (no phantom from the failed try)
        app._ledger_wf_sale(order, 1, explicit=True)
        assert app.ledger.state()["stack"].get(ref) == 1
        assert [t["delta"] for t in app.ledger.plat_tx()] == [7]
        assert app.ledger.balance_now() == 107
        assert app.snapshot.platinum == 107
    finally:
        app.shutdown()


def test_sale_state_and_live_wallet_survive_restart(temp_data_dir):
    first = _app()
    item = _prime_item(first)
    ref = item["game_ref"]
    try:
        first.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {ref: 5}
        snap.platinum = 100
        first.ledger.apply_snapshot(snap, "seed")
        order = {"id": "r1", "itemId": item["id"], "type": "sell", "platinum": 7,
                 "quantity": 2, "visible": True}
        first._ledger_wf_sale(order, 2, explicit=True)
        assert first.ledger.state()["stack"].get(ref) == 3
        assert first.ledger.balance_now() == 114
    finally:
        first.shutdown()
    second = _app()
    try:
        assert second.ledger.state()["stack"][ref] == 3
        assert second.ledger.balance_now() == 114
        assert second.ledger.to_snapshot().platinum == 114
        assert second.status()["inventory"]["platinum"] == 114
        assert [t["delta"] for t in second.ledger.plat_tx()] == [14]
        snap2 = InventorySnapshot()
        snap2.stacks = {ref: 3}
        snap2.platinum = 114
        second.ledger.apply_snapshot(snap2, "alecaframe")
        assert second.ledger.state()["stack"][ref] == 3
        assert second.ledger.balance_now() == 114
        assert second.ledger.wallet_state()["pending"] == []
        assert second.ledger.unresolved() == []
    finally:
        second.shutdown()


def test_report_page_shows_live_balance_after_manual_plat(temp_data_dir, qapp):
    from havvframe.ui.pages_report import ReportPage

    def wait_balance(page, needle):
        # Stage 7: the report is computed in a worker (latest-wins) and applied
        # on the Qt main thread — pump the event loop instead of expecting a
        # synchronous UI-thread computation.
        import time as _time

        deadline = _time.time() + 5.0
        while _time.time() < deadline:
            qapp.processEvents()
            if needle in page._balance_now_label.text():
                return
            _time.sleep(0.01)
        raise AssertionError(f"report balance {needle!r} was not applied in time")

    app = _app()
    page = None
    try:
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {"/x": 1}
        snap.platinum = 100
        app.ledger.apply_snapshot(snap, "alecaframe")
        assert app.add_manual_plat(25, "trade", "X", "") is True
        page = ReportPage(app)
        wait_balance(page, "125")
        assert "125" in page._hero_balance_label.text()
        assert "операции" in page._balance_now_label.toolTip()
        assert app.add_manual_plat(-5, "purchase", "Y", "") is True
        page.refresh()
        wait_balance(page, "120")
        assert "120" in page._hero_balance_label.text()
    finally:
        if page is not None:
            page.hide()
            page.deleteLater()
            qapp.processEvents()
        app.shutdown()
