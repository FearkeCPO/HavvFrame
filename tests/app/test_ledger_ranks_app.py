"""Rank-aware LedgerX upgrade read model, sales and sell-order reservations."""
from __future__ import annotations

import time

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot, PriceQuote
from havvframe.inventory.normalizer import FULL_INVENTORY_SECTIONS
from havvframe.ui.data import arcane_cells, inventory_rows

ARCANE_SLUG = "arcane_barrier"
MOD_SLUG = "creeping_bullseye"


def _app() -> HavvFrameApp:
    return HavvFrameApp(AppConfig(), create_overlay=False)


def _arcane(app: HavvFrameApp) -> dict:
    item = app.catalog.get_item_by_slug(ARCANE_SLUG)
    assert isinstance(item, dict) and item.get("game_ref")
    return item


def _payload(*, upgrades=None, raw_upgrades=None) -> dict:
    raw: dict = {
        "Upgrades": list(upgrades or []),
        "RawUpgrades": list(raw_upgrades or []),
    }
    for section in FULL_INVENTORY_SECTIONS:
        raw.setdefault(section, [])
    return raw


def _seed_arcane(
    app: HavvFrameApp,
    levels: dict | None,
    total: int | None = None,
    platinum: int | None = None,
) -> dict:
    """LedgerX-only seed: aggregate upgrade total + optional exact rank distribution."""
    arc = _arcane(app)
    ref = str(arc["game_ref"])
    if total is None:
        total = sum(int(v) for v in (levels or {}).values())
    app.config.inventory_mode = "ledgerx"
    app.ledger.clear()
    snap = InventorySnapshot()
    snap.upgrades = {ref: int(total)}
    snap.upgrade_levels = {ref: {int(k): int(v) for k, v in levels.items()}} if levels is not None else None
    if platinum is not None:
        snap.platinum = int(platinum)
    app.ledger.apply_snapshot(snap, "seed")
    app._apply_inventory_view()
    return arc


class _RankAccount:
    """Fake account recording the rank of every create_sell_order POST."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.created: list[dict] = []
        self.orders: list[dict] = []

    def create_sell_order(self, item_id, platinum, quantity, *, visible=True, rank=None, per_trade=None):
        if self.fail:
            raise TimeoutError("response lost after POST")
        order = {
            "id": f"new{len(self.created) + 1}",
            "itemId": item_id,
            "type": "sell",
            "platinum": int(platinum),
            "quantity": int(quantity),
            "visible": bool(visible),
        }
        if rank is not None:
            order["rank"] = int(rank)
        self.created.append(
            {
                "item_id": item_id,
                "quantity": int(quantity),
                "rank": rank,
                "per_trade": per_trade,
                "order": dict(order),
            }
        )
        self.orders.append(dict(order))
        return dict(order)

    def my_orders(self):
        return [dict(o) for o in self.orders]


def _rows(app: HavvFrameApp, tab: str = "arcanes") -> dict[str, dict]:
    return {r["id"]: r for r in inventory_rows(app.db, tab, mode="ledgerx")}


def _seed_mod(app: HavvFrameApp, levels: dict, total: int | None = None) -> dict:
    """LedgerX mod seed with exact rank buckets (same mechanism as ``_seed_arcane``)."""
    mod = app.catalog.get_item_by_slug(MOD_SLUG)
    assert isinstance(mod, dict) and mod.get("game_ref")
    ref = str(mod["game_ref"])
    if total is None:
        total = sum(int(v) for v in levels.values())
    app.config.inventory_mode = "ledgerx"
    app.ledger.clear()
    snap = InventorySnapshot()
    snap.upgrades = {ref: int(total)}
    snap.upgrade_levels = {ref: {int(k): int(v) for k, v in levels.items()}}
    app.ledger.apply_snapshot(snap, "seed")
    app._apply_inventory_view()
    return mod


class _ModMarket:
    """Non-rank quote for a mod (the client currently slices ranks for arcanes only)."""

    def __init__(self, item_id: str, price: float = 42.0) -> None:
        self.item_id = str(item_id)
        self.quote = PriceQuote(
            item_id=self.item_id,
            available=True,
            platinum=int(price),
            unit_price=float(price),
            per_trade=1,
        )
        self.prefetched: list[list[dict]] = []

    def cached_quote(self, item_id):
        return self.quote if str(item_id) == self.item_id else None

    def peek_quote(self, item_id):
        return self.cached_quote(item_id)

    def prefetch(self, items, force=False):
        self.prefetched.append([dict(it) for it in items])


def test_ledgerx_rows_expose_two_ranks_and_unknown_is_not_rank0(temp_data_dir):
    app = _app()
    try:
        arc = _seed_arcane(app, {5: 1, 2: 1, 0: 2}, 4)
        iid, ref = str(arc["id"]), str(arc["game_ref"])
        row = _rows(app)[iid]
        assert row["count"] == 4
        assert row["ranks"] == {5: 1, 2: 1, 0: 2}
        assert row["rank"] == 5 and row["max_rank"] == int(arc["max_rank"])
        assert row["ranks_known"] is True
        cells = {c["key"]: c for c in arcane_cells([row])}
        assert set(cells) == {f"{iid}:5", f"{iid}:2", f"{iid}:0"}
        assert cells[f"{iid}:5"]["count"] == 1
        assert cells[f"{iid}:5"]["is_maxed"] is True
        assert cells[f"{iid}:2"]["is_maxed"] is False
        assert cells[f"{iid}:0"]["count"] == 2
        assert app.ledger.to_snapshot().upgrade_levels == {ref: {5: 1, 2: 1, 0: 2}}
        assert app.inventory.load_snapshot().upgrades[ref] == 4

        # Unknown distribution: the aggregate survives, never a fake rank-0 copy.
        _seed_arcane(app, None, 4)
        row = _rows(app)[iid]
        assert row["count"] == 4
        assert row["ranks"] == {} and row["rank"] is None
        assert row["ranks_known"] is False
        assert row["max_rank"] == int(arc["max_rank"])
        unknown = arcane_cells([row])
        assert len(unknown) == 1
        assert unknown[0]["rank"] is None and unknown[0]["ranks"] == {}
        assert unknown[0]["ranks_known"] is False and unknown[0]["count"] == 4
        assert unknown[0]["key"] == iid
        assert app.inventory.load_snapshot().upgrade_levels == {}
        assert app._sellable_quantity(iid, rank=0) == 0
        assert app._sellable_quantity(iid, rank=5) == 0
        assert app._sellable_quantity(iid) == 0
    finally:
        app.shutdown()


def test_ledgerx_mods_rows_use_ledger_ranks_and_archive_keeps_old_shape(temp_data_dir):
    app = _app()
    try:
        mod = app.catalog.get_item_by_slug(MOD_SLUG)
        assert isinstance(mod, dict) and mod.get("game_ref")
        mref = str(mod["game_ref"])
        app.config.inventory_mode = "ledgerx"
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.upgrades = {mref: 1}
        snap.upgrade_levels = {mref: {3: 1}}
        app.ledger.apply_snapshot(snap, "seed")
        row = {r["id"]: r for r in inventory_rows(app.db, "mods", mode="ledgerx")}[mod["id"]]
        assert row["ranks"] == {3: 1} and row["rank"] == 3
        assert row["ranks_known"] is True
        # rarity comes from the catalog tags_json (not the mostly-NULL items.rarity)
        assert row["rarity"] == "rare" and "rare" in row["tags"]
        # Archive mods never carried a `ranks` field (old behaviour preserved).
        app.set_inventory_mode("alecaframe")
        app._apply_inventory(
            _payload(upgrades=[{"ItemType": mref, "UpgradeFingerprint": '{"lvl":2}'}]),
            "alecaframe",
        )
        archive_row = {r["id"]: r for r in inventory_rows(app.db, "mods")}[mod["id"]]
        assert archive_row["count"] == 1 and "ranks" not in archive_row
        assert archive_row["rarity"] == "rare" and "rare" in archive_row["tags"]
        # The same payload fed the ledger with the exact rank.
        app.set_inventory_mode("ledgerx")
        ledger_row = {
            r["id"]: r for r in inventory_rows(app.db, "mods", mode="ledgerx")
        }[mod["id"]]
        assert ledger_row["ranks"] == {2: 1} and ledger_row["rank"] == 2
    finally:
        app.shutdown()


def test_unknown_rank_arcane_ui_renders_without_price_selection_or_sale(
    qapp, wait_until, temp_data_dir
):
    from havvframe.ui.pages_inventory import InventoryPage

    app = _app()
    page = None
    try:
        arc = _seed_arcane(app, None, 3)
        iid = str(arc["id"])
        fake = _RankAccount()
        app.account = fake
        page = InventoryPage(app)
        page.set_tab("arcanes")
        assert len(page._all_rows) == 1
        cell = page._all_rows[0]
        assert cell["key"] == iid and cell["rank"] is None
        assert cell["ranks_known"] is False and cell["count"] == 3
        assert page._cell_price(cell) is None
        assert page._cell_unit(cell) is None
        assert page._cell_estimated(cell) is False
        assert page._has_stock(cell) is False
        assert page._rank_text(cell) == "ранг неизвестен"
        assert page._cell_short(cell) == "ранг неизвестен"
        badge = page._make_rank_badge(cell)
        assert badge is not None and "неизвестен" in badge.toolTip().lower()
        assert page._price_tooltip(cell) == "Ранг неизвестен — цена и продажа недоступны"
        labels = {key: lab.text() for key, _iid, _rank, lab in page._price_labels}
        assert labels.get(iid) == "—"
        # Selection click is ignored; forcing the key into the rail is filtered out.
        page._on_item_clicked(cell)
        assert page._selected == set()
        page._selected = {iid}
        assert page._selected_rows() == []
        calls: list = []
        app.market_batch_sell = lambda items: calls.append(items)
        page._on_sell_selected()
        assert calls == [] and fake.created == []
        assert app._sellable_quantity(iid, rank=0) == 0
        # No POST for an unknown distribution/rank; the local error is reported.
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))
        app.market_create_sell_order(iid, 100, 1, rank=0)
        assert actions and actions[-1][0] == "create" and actions[-1][1] is False
        assert fake.created == []
        assert app.ledger.state()["upgrade"][str(arc["game_ref"])] == 3
    finally:
        if page is not None:
            try:
                page._timer.stop()
                page._resize_timer.stop()
                page._ratio_timer.stop()
                page.hide()
                page.deleteLater()
                qapp.processEvents()
            except Exception:  # noqa: BLE001
                pass
        app.shutdown()


def test_create_sell_order_is_rank_aware_and_unknown_order_reserves_all_ranks(
    temp_data_dir, wait_until, qapp
):
    app = _app()
    try:
        arc = _seed_arcane(app, {5: 1, 0: 2}, 3)
        iid = str(arc["id"])
        assert app._sellable_quantity(iid, rank=5) == 1
        assert app._sellable_quantity(iid, rank=0) == 2
        assert app._sellable_quantity(iid, rank=3) == 0
        assert app._sellable_quantity(iid, rank=None) == 0
        assert app._sellable_quantity(iid) == 0

        fake = _RankAccount()
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        # Unknown/absent rank of a ranked item → local refusal, no POST.
        app.market_create_sell_order(iid, 100, 1, rank=3)
        assert actions and actions[-1][0] == "create" and actions[-1][1] is False
        assert fake.created == []

        # Known rank 5: quantity clamps to exactly that bucket.
        app.market_create_sell_order(iid, 100, 5, rank=5)
        assert wait_until(lambda: len(actions) >= 2, timeout=5.0)
        assert actions[-1][0] == "create" and actions[-1][1] is True
        assert [c["quantity"] for c in fake.created] == [1]
        assert [c["rank"] for c in fake.created] == [5]
        # A rank-5 reservation does not reduce rank 0.
        assert app._sellable_quantity(iid, rank=5) == 0
        assert app._sellable_quantity(iid, rank=0) == 2
        assert app._wf_sell_unreflected[0]["rank"] == 5
        app._handle_account_result("orders", [fake.orders[0]])
        assert app._wf_sell_unreflected == []
        assert app._sellable_quantity(iid, rank=5) == 0
        assert app._sellable_quantity(iid, rank=0) == 2

        # An active sell order WITHOUT a rank is unknown: reserves every rank.
        app._my_orders = [
            {"id": "legacy", "itemId": iid, "type": "sell", "quantity": 1, "visible": True}
        ]
        assert app._sellable_quantity(iid, rank=5) == 0
        assert app._sellable_quantity(iid, rank=0) == 1
        # Another explicit rank only affects its own bucket.
        app._my_orders = [
            {"id": "r0", "itemId": iid, "type": "sell", "quantity": 2, "visible": True, "rank": 0}
        ]
        assert app._sellable_quantity(iid, rank=0) == 0
        assert app._sellable_quantity(iid, rank=5) == 1
        # Buy orders never reserve anything.
        app._my_orders = [
            {"id": "buy", "itemId": iid, "type": "buy", "quantity": 5, "rank": 5}
        ]
        assert app._sellable_quantity(iid, rank=0) == 2
        assert app._sellable_quantity(iid, rank=5) == 1
    finally:
        app.shutdown()


def test_failed_create_is_ranked_uncertain_and_unreflected_success_is_ranked(
    temp_data_dir, wait_until, qapp
):
    app = _app()
    try:
        arc = _seed_arcane(app, {5: 1, 0: 1}, 2)
        iid = str(arc["id"])
        app.refresh_my_orders = lambda quiet=False: None
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))

        fake_fail = _RankAccount(fail=True)
        app.account = fake_fail
        app.market_create_sell_order(iid, 100, 1, rank=5)
        assert wait_until(lambda: bool(actions), timeout=5.0)
        assert actions[-1][0] == "create" and actions[-1][1] is False
        assert app._wf_sell_inflight == {}
        assert [(r["rank"], r["quantity"]) for r in app._wf_sell_uncertain] == [(5, 1)]
        assert app._sellable_quantity(iid, rank=5) == 0
        assert app._sellable_quantity(iid, rank=0) == 1
        # Authoritative refresh releases the uncertain rank-5 reservation only.
        app._handle_account_result("orders", [])
        assert app._wf_sell_uncertain == []
        assert app._sellable_quantity(iid, rank=5) == 1
        assert app._sellable_quantity(iid, rank=0) == 1

        fake_ok = _RankAccount()
        app.account = fake_ok
        actions.clear()
        app.market_create_sell_order(iid, 100, 5, rank=0)
        assert wait_until(lambda: bool(actions), timeout=5.0)
        assert actions[-1][1] is True
        assert [c["quantity"] for c in fake_ok.created] == [1]
        assert [(r["rank"], r["quantity"]) for r in app._wf_sell_unreflected] == [(0, 1)]
        assert app._sellable_quantity(iid, rank=0) == 0
        assert app._sellable_quantity(iid, rank=5) == 1
        app._handle_account_result("orders", [fake_ok.orders[0]])
        assert app._wf_sell_unreflected == []
        assert app._sellable_quantity(iid, rank=0) == 0
        assert app._sellable_quantity(iid, rank=5) == 1
    finally:
        app.shutdown()


def test_batch_sell_two_ranks_shares_only_the_per_rank_budget(
    temp_data_dir, wait_until, qapp
):
    app = _app()
    try:
        arc = _seed_arcane(app, {5: 1, 0: 1}, 2)
        iid = str(arc["id"])
        fake = _RankAccount()
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        done: list = []
        app.batch_sell_done.connect(done.append)
        app.market_batch_sell(
            [
                {"item_id": iid, "key": f"{iid}:5", "rank": 5, "per_trade": 1,
                 "name": "Мистика", "platinum": 100, "quantity": 3, "visible": True},
                {"item_id": iid, "key": f"{iid}:0", "rank": 0, "per_trade": 1,
                 "name": "Мистика", "platinum": 10, "quantity": 3, "visible": True},
                {"item_id": iid, "key": f"{iid}:5", "rank": 5, "per_trade": 1,
                 "name": "Мистика", "platinum": 100, "quantity": 1, "visible": True},
                {"item_id": iid, "key": f"{iid}:unknown", "rank": None, "per_trade": 1,
                 "name": "Мистика", "platinum": 10, "quantity": 1, "visible": True},
            ]
        )
        assert wait_until(lambda: bool(done), timeout=10.0)
        results = done[0]
        assert [r["quantity"] for r in results] == [1, 1, 0, 0]
        assert [r["ok"] for r in results] == [True, True, False, False]
        assert [r["rank"] for r in results] == [5, 0, 5, None]
        assert [c["rank"] for c in fake.created] == [5, 0]
        assert [c["quantity"] for c in fake.created] == [1, 1]
        assert all(c["per_trade"] == 1 for c in fake.created)
        assert app._sellable_quantity(iid, rank=5) == 0
        assert app._sellable_quantity(iid, rank=0) == 0
        # No local failure reached the API; only the two clamped lines were POSTed.
        assert len(fake.created) == 2
        assert app._wf_sell_inflight == {}
        assert sorted(r["rank"] for r in app._wf_sell_unreflected) == [0, 5]
    finally:
        app.shutdown()


def test_ledger_sale_decrements_exact_rank_and_keeps_other_rank_deficits(temp_data_dir):
    app = _app()
    try:
        arc = _seed_arcane(app, {5: 1, 0: 1}, 2)
        iid, ref = str(arc["id"]), str(arc["game_ref"])
        # First sale: rank 5 goes to zero, rank 0 stays.
        order = {"id": "o1", "itemId": iid, "type": "sell", "platinum": 10,
                 "quantity": 1, "rank": 5}
        app._ledger_wf_sale(order, 1, explicit=True)
        assert app.ledger.state()["upgrade"] == {ref: 1}
        assert app.ledger.to_snapshot().upgrade_levels == {ref: {0: 1}}
        assert app.ledger.plat_tx()[0]["delta"] == 10
        sale = [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"]
        assert [(e["delta"], e["rank"]) for e in sale] == [(-1, 5)]

        # A snapshot that lost the rank-5 copy → one ranked unresolved deficit.
        _seed_arcane(app, {5: 1, 0: 1}, 2)
        snap = InventorySnapshot()
        snap.upgrades = {ref: 1}
        snap.upgrade_levels = {ref: {0: 1}}
        app.ledger.apply_snapshot(snap, "alecaframe")
        app._apply_inventory_view()
        assert [(e["delta"], e["rank"]) for e in app.ledger.unresolved()] == [(-1, 5)]
        # A rank-0 sale must not explain the rank-5 deficit (and vice versa).
        order0 = {"id": "o0", "itemId": iid, "type": "sell", "platinum": 5,
                  "quantity": 1, "rank": 0}
        app._ledger_wf_sale(order0, 1, explicit=True)
        un = app.ledger.unresolved()
        assert [(e["delta"], e["rank"]) for e in un] == [(-1, 5)]
        assert app.ledger.state().get("upgrade", {}) == {}
        sale = [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"]
        assert [(e["delta"], e["rank"]) for e in sale] == [(-1, 0)]

        # The matching rank-5 sale cannot borrow the rank-0 copy: the ranked bucket
        # is empty → local refusal (no state/rank change, no sale event).  The old
        # rank-5 snapshot deficit stays in «Сверка»; platinum is still credited.
        _seed_arcane(app, {5: 1, 0: 1}, 2)
        app.ledger.apply_snapshot(snap, "alecaframe")
        app._apply_inventory_view()
        assert [(e["delta"], e["rank"]) for e in app.ledger.unresolved()] == [(-1, 5)]
        app._ledger_wf_sale(order, 1, explicit=True)
        assert [(e["delta"], e["rank"]) for e in app.ledger.unresolved()] == [(-1, 5)]
        assert app.ledger.state()["upgrade"] == {ref: 1}
        assert app.ledger.to_snapshot().upgrade_levels == {ref: {0: 1}}
        sale = [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"]
        assert sale == []
        assert app.ledger.plat_tx()[0]["delta"] == 10
    finally:
        app.shutdown()


def test_ranked_sale_clamps_its_bucket_and_credits_full_platinum(temp_data_dir):
    app = _app()
    try:
        arc = _seed_arcane(app, {5: 2, 0: 1}, 3, platinum=100)
        iid, ref = str(arc["id"]), str(arc["game_ref"])
        order = {"id": "o1", "itemId": iid, "type": "sell", "platinum": 10,
                 "quantity": 3, "rank": 5}
        app._ledger_wf_sale(order, 3, explicit=True)
        # Only the rank-5 bucket is touched, clamped to its 2 copies; rank 0 stays.
        assert app.ledger.state()["upgrade"] == {ref: 1}
        assert app.ledger.to_snapshot().upgrade_levels == {ref: {0: 1}}
        sale = [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"]
        assert [(e["delta"], e["rank"]) for e in sale] == [(-2, 5)]
        assert "запрошено: -3" in sale[0]["detail"]
        # The full 3 × 10 is credited once; live wallet = 100 + 30.
        assert [t["delta"] for t in app.ledger.plat_tx()] == [30]
        assert app.ledger.balance_now() == 130
        assert app.ledger.to_snapshot().platinum == 130
    finally:
        app.shutdown()


def test_ledger_sale_without_rank_or_wrong_rank_never_assumes_rank0(temp_data_dir):
    app = _app()
    try:
        arc = _seed_arcane(app, {5: 1, 0: 1}, 2)
        iid, ref = str(arc["id"]), str(arc["game_ref"])
        # Order without rank: aggregate change invalidates the breakdown honestly.
        order = {"id": "o1", "itemId": iid, "type": "sell", "platinum": 10,
                 "quantity": 1}
        app._ledger_wf_sale(order, 1, explicit=True)
        assert app.ledger.state()["upgrade"] == {ref: 1}
        assert app.ledger.to_snapshot().upgrade_levels == {}
        ev = [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"][0]
        assert ev["delta"] == -1 and ev["rank"] is None

        # Known distribution that has no such rank: no bucket is touched.
        _seed_arcane(app, {0: 1}, 1)
        wrong = {"id": "o2", "itemId": iid, "type": "sell", "platinum": 10,
                 "quantity": 1, "rank": 5}
        app._ledger_wf_sale(wrong, 1, explicit=True)
        assert app.ledger.state()["upgrade"] == {ref: 1}
        assert app.ledger.to_snapshot().upgrade_levels == {ref: {0: 1}}
        assert not [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"]

        # Rank-less snapshot state: a rank sale is refused, aggregate stays known-unknown.
        _seed_arcane(app, None, 2)
        app._ledger_wf_sale(wrong, 1, explicit=True)
        assert app.ledger.state()["upgrade"] == {ref: 2}
        assert app.ledger.to_snapshot().upgrade_levels == {}
        assert not [e for e in app.ledger.events(limit=10) if e["reason"] == "sale"]
    finally:
        app.shutdown()


def test_requiem_reward_is_rank0_and_survives_unknown_snapshot_same_total(temp_data_dir):
    app = _app()
    try:
        row = app.db.query_one(
            "SELECT rr.game_ref AS ref FROM relic_rewards rr JOIN items i ON i.id = rr.item_id "
            "WHERE i.category = 'mod' AND rr.game_ref LIKE '/Lotus/Upgrades/%' "
            "GROUP BY rr.game_ref ORDER BY rr.game_ref LIMIT 1"
        )
        assert row is not None
        req = str(row["ref"])
        app.ledger.clear()
        app._ledger_record_reward(req)
        assert app.ledger.state()["upgrade"][req] == 1
        assert app.ledger.to_snapshot().upgrade_levels == {req: {0: 1}}
        reward = [e for e in app.ledger.events(limit=10) if e["reason"] == "reward"][0]
        assert reward["rank"] == 0 and reward["delta"] == 1
        # An old-style snapshot with the same total keeps the learned rank-0 bucket.
        snap = InventorySnapshot()
        snap.upgrades = {req: 1}
        app.ledger.apply_snapshot(snap, "alecaframe")
        assert app.ledger.unresolved() == []
        assert app.ledger.to_snapshot().upgrade_levels == {req: {0: 1}}
        # A second reward goes to the same exact bucket.
        app._ledger_record_reward(req)
        assert app.ledger.state()["upgrade"][req] == 2
        assert app.ledger.to_snapshot().upgrade_levels == {req: {0: 2}}
    finally:
        app.shutdown()


def test_non_rankable_upgrade_item_keeps_aggregate_sale_in_both_modes(
    temp_data_dir, wait_until, qapp
):
    """Lenses/helmets live under /Lotus/Upgrades/ but are NOT ranked mods/arcanes."""
    app = _app()
    try:
        lens = app.db.query_one(
            "SELECT id, game_ref FROM items WHERE category = 'other' AND max_rank IS NULL "
            "AND game_ref LIKE '/Lotus/Upgrades/Focus/%' ORDER BY id LIMIT 1"
        )
        assert lens is not None
        lid, lref = str(lens["id"]), str(lens["game_ref"])
        assert app._item_is_rankable(lid) is False

        # LedgerX: the aggregate upgrade count is still sellable without a rank.
        app.config.inventory_mode = "ledgerx"
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.upgrades = {lref: 2}
        app.ledger.apply_snapshot(snap, "seed")
        app._apply_inventory_view()
        assert app._sellable_quantity(lid) == 2
        assert app._sellable_quantity(lid, rank=0) == 2
        items = {r["id"]: r for r in inventory_rows(app.db, "items", mode="ledgerx")}
        assert items[lid]["count"] == 2

        fake = _RankAccount()
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))
        # Batch payload for the «Предметы» tab carries no rank (old UI contract).
        done: list = []
        app.batch_sell_done.connect(done.append)
        app.market_batch_sell(
            [{"item_id": lid, "name": "Линза", "platinum": 10, "quantity": 5, "visible": True}]
        )
        assert wait_until(lambda: bool(done), timeout=5.0)
        assert done[0][0]["ok"] is True and done[0][0]["quantity"] == 2
        assert [(c["quantity"], c["rank"]) for c in fake.created] == [(2, None)]

        # AlecaFrame: the archive upgrade count also keeps the aggregate cap/sale.
        app._wf_sell_inflight.clear()
        app._wf_sell_unreflected.clear()
        app._wf_sell_uncertain.clear()
        app.set_inventory_mode("alecaframe")
        app._apply_inventory(
            _payload(raw_upgrades=[{"ItemType": lref, "ItemCount": 2}]), "alecaframe"
        )
        app.inventory.load_snapshot(refresh=True)
        assert app._sellable_quantity(lid) == 2
        assert app._sellable_quantity(lid, rank=None) == 2
        fake.created.clear()
        actions.clear()
        app.market_create_sell_order(lid, 10, 1)
        assert wait_until(lambda: bool(actions), timeout=5.0)
        assert actions[-1][1] is True
        assert [(c["quantity"], c["rank"]) for c in fake.created] == [(1, None)]
    finally:
        app.shutdown()


def test_alecaframe_old_archive_without_levels_keeps_aggregate_sell_and_rank0_ui(
    temp_data_dir, wait_until, qapp
):
    app = _app()
    try:
        arc = _arcane(app)
        iid, ref = str(arc["id"]), str(arc["game_ref"])
        app._apply_inventory(
            _payload(
                upgrades=[
                    {"ItemType": ref, "UpgradeFingerprint": '{"lvl":5}'},
                    {"ItemType": ref, "UpgradeFingerprint": '{"lvl":2}'},
                    {"ItemType": ref},
                ]
            ),
            "alecaframe",
        )
        assert app.inventory_mode() == "alecaframe"
        # Modern archive: exact buckets are used when the UI sends a rank.
        assert app._sellable_quantity(iid, rank=5) == 1
        assert app._sellable_quantity(iid, rank=0) == 1
        assert app._sellable_quantity(iid, rank=3) == 0

        # Simulate an old archive DB: the per-level table does not exist at all.
        app.db.execute("DROP TABLE inventory_upgrade_levels")
        snap = app.inventory.load_snapshot(refresh=True)
        assert snap.upgrades[ref] == 3 and snap.upgrade_levels == {}
        row = {r["id"]: r for r in inventory_rows(app.db, "arcanes")}[iid]
        assert row["count"] == 3 and row["ranks"] == {} and row["rank"] == 0
        assert "ranks_known" not in row
        cells = arcane_cells([row])
        assert len(cells) == 1 and cells[0]["rank"] == 0
        assert cells[0]["count"] == 3

        # Legacy contract: aggregate cap (not 0) even with the rank-0 UI cell.
        assert app._sellable_quantity(iid) == 3
        assert app._sellable_quantity(iid, rank=0) == 3
        fake = _RankAccount()
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        actions: list = []
        app.order_action_done.connect(lambda a, ok, m: actions.append((a, ok, m)))
        app.market_create_sell_order(iid, 10, 2, rank=0)
        assert wait_until(lambda: bool(actions), timeout=5.0)
        assert actions[-1][1] is True
        assert [(c["quantity"], c["rank"]) for c in fake.created] == [(2, 0)]

        # The SAME unknown breakdown in LedgerX is safely not sellable.
        app._wf_sell_inflight.clear()
        app._wf_sell_unreflected.clear()
        app._wf_sell_uncertain.clear()
        app.ledger.clear()
        unknown = InventorySnapshot()
        unknown.upgrades = {ref: 3}
        app.ledger.apply_snapshot(unknown, "seed")
        app.config.inventory_mode = "ledgerx"
        app._apply_inventory_view()
        assert app._sellable_quantity(iid, rank=0) == 0
        assert app._sellable_quantity(iid) == 0
        fake.created.clear()
        actions.clear()
        app.market_create_sell_order(iid, 10, 1, rank=0)
        assert actions and actions[-1][1] is False
        assert fake.created == []
    finally:
        app.shutdown()


def test_ledgerx_unknown_rank_mod_is_not_priced_prefetched_selected_or_sold(
    qapp, temp_data_dir
):
    from havvframe.ui.pages_inventory import InventoryPage

    app = _app()
    page = None
    try:
        mod = app.catalog.get_item_by_slug(MOD_SLUG)
        assert isinstance(mod, dict) and mod.get("game_ref")
        mid, mref = str(mod["id"]), str(mod["game_ref"])
        app.config.inventory_mode = "ledgerx"
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.upgrades = {mref: 2}
        app.ledger.apply_snapshot(snap, "seed")
        app._apply_inventory_view()
        row = {r["id"]: r for r in inventory_rows(app.db, "mods", mode="ledgerx")}[mid]
        assert row["count"] == 2 and row["ranks"] == {}
        assert row["rank"] is None and row["ranks_known"] is False

        class _Market:
            def __init__(self) -> None:
                self.prefetched: list = []
                self.quote = PriceQuote(
                    item_id=mid, available=True, platinum=42, unit_price=42.0, per_trade=1
                )

            def cached_quote(self, item_id):
                return self.quote if str(item_id) == mid else None

            def peek_quote(self, item_id):
                return self.cached_quote(item_id)

            def prefetch(self, items, force=False):
                self.prefetched.append([dict(it) for it in items])

        market = _Market()
        app.market = market
        page = InventoryPage(app)
        page.set_tab("mods")
        assert len(page._all_rows) == 1
        row = page._all_rows[0]
        assert row["id"] == mid and row["rank"] is None and row["ranks_known"] is False
        # A cached quote exists, but the unknown-rank mod must show no price.
        assert page._cell_price(row) is None
        assert page._cell_unit(row) is None
        assert page._cell_estimated(row) is False
        assert page._price_tooltip(row) == "Ранг неизвестен — цена и продажа недоступны"
        labels = {key: lab.text() for key, _iid, _rank, lab in page._price_labels}
        assert labels.get(mid) == "—"
        # Not prefetched at all (the unknown mod is not requested as rank-0/plain).
        page._prefetch_prices(page._rows)
        assert not any(
            any(str(it.get("id")) == mid for it in call) for call in market.prefetched
        )
        # Not selectable / not sellable.
        assert page._has_stock(row) is False
        page._on_item_clicked(row)
        assert page._selected == set()
        assert page._selected_rows() == []
        assert mid in page._unknown_rank_keys
        calls: list = []
        app.market_batch_sell = lambda items: calls.append(items)
        page._on_sell_selected()
        assert calls == []
        # The price timer must not paint the cached quote into the unknown row.
        page.isVisible = lambda: True  # exercise the timer offscreen
        page._tick()
        labels = {key: lab.text() for key, _iid, _rank, lab in page._price_labels}
        assert labels.get(mid) == "—"
    finally:
        if page is not None:
            try:
                page._timer.stop()
                page._resize_timer.stop()
                page._ratio_timer.stop()
                page.hide()
                page.deleteLater()
                qapp.processEvents()
            except Exception:  # noqa: BLE001
                pass
        app.shutdown()


def _cleanup_inventory_page(page, qapp):
    if page is None:
        return
    try:
        page._timer.stop()
        page._resize_timer.stop()
        page._ratio_timer.stop()
        page.hide()
        page.deleteLater()
        qapp.processEvents()
    except Exception:  # noqa: BLE001
        pass


def test_ui_ledgerx_mod_single_rank_sale_posts_exact_rank(qapp, wait_until, temp_data_dir):
    """A LedgerX mod bucket (rank 3) is sellable for its exact bucket — not 0 of 1."""
    from havvframe.ui.pages_inventory import InventoryPage

    app = _app()
    page = None
    try:
        mod = _seed_mod(app, {3: 1})
        mid = str(mod["id"])
        app.market = _ModMarket(mid)
        fake = _RankAccount()
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        app.market_account_status = lambda: {
            "available": True,
            "logged_in": True,
            "name": "Tenno",
            "verified": True,
            "orders": 0,
        }
        page = InventoryPage(app)
        page.set_tab("mods")
        assert [(r["key"], r["rank"], r["count"]) for r in page._all_rows] == [
            (f"{mid}:3", 3, 1)
        ]
        row = page._all_rows[0]
        assert page._cell_price(row) == 42.0
        page._on_item_clicked(row)
        assert page._selected == {f"{mid}:3"}
        page._on_sell_selected()
        dlg = page._batch_dialog
        assert dlg is not None
        try:
            assert dlg._kicker == "Моды"
            it = dlg._items[0]
            assert (it["key"], it["rank"], it["per_trade"], it["count"], it["price"]) == (
                f"{mid}:3",
                3,
                1,
                1,
                42,
            )
            assert app._sellable_quantity(mid, rank=3) == 1
            done: list = []
            app.batch_sell_done.connect(done.append)
            dlg._btn_sell.click()
            assert wait_until(lambda: bool(done), timeout=5.0)
            assert done[0][0]["ok"] is True and done[0][0]["quantity"] == 1
            assert [
                (c["item_id"], c["quantity"], c["rank"], c["per_trade"])
                for c in fake.created
            ] == [(mid, 1, 3, 1)]
            assert app._sellable_quantity(mid, rank=3) == 0  # reserved after the POST
        finally:
            dlg.close()
            page._batch_dialog = None
    finally:
        _cleanup_inventory_page(page, qapp)
        app.shutdown()


def test_ui_ledgerx_mod_batch_sale_multiple_rank_buckets(
    qapp, wait_until, temp_data_dir
):
    """Both owned buckets of one mod are selectable and POST with their exact counts/ranks."""
    from havvframe.ui.pages_inventory import InventoryPage

    app = _app()
    page = None
    try:
        mod = _seed_mod(app, {5: 1, 0: 2})
        mid = str(mod["id"])
        app.market = _ModMarket(mid)
        fake = _RankAccount()
        app.account = fake
        app.refresh_my_orders = lambda quiet=False: None
        app.market_account_status = lambda: {
            "available": True,
            "logged_in": True,
            "name": "Tenno",
            "verified": True,
            "orders": 0,
        }
        page = InventoryPage(app)
        page.set_tab("mods")
        assert {(r["key"], r["rank"], r["count"]) for r in page._all_rows} == {
            (f"{mid}:5", 5, 1),
            (f"{mid}:0", 0, 2),
        }
        for key in (f"{mid}:5", f"{mid}:0"):
            page._item_widgets[key][0].clicked.emit()
        assert page._selected == {f"{mid}:5", f"{mid}:0"}
        assert page._sel_label.text() == "2 позиции · 3 шт."
        page._on_sell_selected()
        dlg = page._batch_dialog
        assert dlg is not None
        try:
            assert dlg._kicker == "Моды"
            assert [
                (it["key"], it["rank"], it["count"], it["per_trade"])
                for it in dlg._items
            ] == [
                (f"{mid}:5", 5, 1, 1),
                (f"{mid}:0", 0, 2, 1),
            ]
            assert app._sellable_quantity(mid, rank=5) == 1
            assert app._sellable_quantity(mid, rank=0) == 2
            done: list = []
            app.batch_sell_done.connect(done.append)
            dlg._btn_sell.click()
            assert wait_until(lambda: bool(done), timeout=5.0)
            assert [r["ok"] for r in done[0]] == [True, True]
            assert [(c["quantity"], c["rank"], c["per_trade"]) for c in fake.created] == [
                (1, 5, 1),
                (2, 0, 1),
            ]
            assert app._sellable_quantity(mid, rank=5) == 0
            assert app._sellable_quantity(mid, rank=0) == 0
        finally:
            dlg.close()
            page._batch_dialog = None
    finally:
        _cleanup_inventory_page(page, qapp)
        app.shutdown()
