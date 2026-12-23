"""Relic/mission reward → LedgerX: Requiem mods land in ``upgrade``, not ``stack``.

The normalized inventory stores Upgrades/RawUpgrades refs (``/Lotus/Upgrades/...``)
in the ``upgrade`` section.  A reward written to ``stack`` produced a false
``stack REQ −1 snapshot`` deficit plus an ``upgrade REQ +1 drop`` on the next
AlecaFrame payload.  Regular rewards (resources, blueprints, parts) stay in
``stack``; relic consumption and platinum accounting are unchanged.
"""
from __future__ import annotations

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot


def _app():
    return HavvFrameApp(AppConfig(), create_overlay=False)


def _requiem_ref(app) -> str:
    row = app.db.query_one(
        "SELECT rr.game_ref AS ref FROM relic_rewards rr JOIN items i ON i.id = rr.item_id "
        "WHERE i.category = 'mod' AND rr.game_ref LIKE '/Lotus/Upgrades/%' "
        "GROUP BY rr.game_ref ORDER BY rr.game_ref LIMIT 1"
    )
    assert row is not None
    return str(row["ref"])


def test_requiem_mod_reward_goes_to_upgrade_and_next_snapshot_is_clean(temp_data_dir):
    app = _app()
    try:
        req = _requiem_ref(app)
        app.ledger.clear()
        app._ledger_record_reward(req)

        state = app.ledger.state()
        assert state.get("upgrade", {}).get(req) == 1
        assert req not in state.get("stack", {})
        reward = [e for e in app.ledger.events(limit=10) if e["reason"] == "reward"]
        assert len(reward) == 1
        assert reward[0]["section"] == "upgrade" and reward[0]["delta"] == 1
        assert reward[0]["ref"] == req and reward[0]["source"] == "ee_log"
        assert app.ledger.plat_tx() == []  # a reward is not a sale/platinum credit

        # Next AlecaFrame snapshot has the mod in Upgrades → no deficit/false events.
        snap = InventorySnapshot()
        snap.upgrades = {req: 1}
        app.ledger.apply_snapshot(snap, "alecaframe")
        assert app.ledger.unresolved() == []
        events = app.ledger.events(limit=20)
        assert not [e for e in events if e["ref"] == req and e["section"] == "stack"]
        assert not [e for e in events if e["ref"] == req and e["reason"] == "snapshot"]
        assert app.ledger.state().get("upgrade", {}).get(req) == 1

        # A second reward adds one upgrade copy; the matching snapshot stays clean too.
        app._ledger_record_reward(req)
        assert app.ledger.state()["upgrade"][req] == 2
        snap2 = InventorySnapshot()
        snap2.upgrades = {req: 2}
        app.ledger.apply_snapshot(snap2, "alecaframe")
        assert app.ledger.unresolved() == []
        assert app.ledger.state()["upgrade"][req] == 2
    finally:
        app.shutdown()


def test_requiem_mod_reward_still_consumes_the_opened_relic(temp_data_dir):
    app = _app()
    try:
        req = _requiem_ref(app)
        uid = next(u for u in app.catalog.relics_for_reward(req) if u)
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {uid: 2}
        app.ledger.apply_snapshot(snap, "seed")
        app.state_machine.relic_uids = [uid]

        app._ledger_record_reward(req)

        state = app.ledger.state()
        assert state.get("stack", {}).get(uid) == 1  # relic_open −1 in stack
        assert state.get("upgrade", {}).get(req) == 1  # reward +1 in upgrade
        assert req not in state.get("stack", {})
        reasons = [(e["section"], e["reason"], e["delta"]) for e in app.ledger.events(limit=20)]
        assert ("stack", "relic_open", -1) in reasons
        assert ("upgrade", "reward", 1) in reasons
        assert app.ledger.plat_tx() == []
    finally:
        app.shutdown()


@pytest.mark.parametrize("category", ["prime_blueprint", "prime_part", "blueprint", "other"])
def test_ordinary_relic_reward_stays_stack(temp_data_dir, category):
    app = _app()
    try:
        row = app.db.query_one(
            "SELECT DISTINCT rr.game_ref AS ref FROM relic_rewards rr "
            "JOIN items i ON i.id = rr.item_id "
            "WHERE i.category = ? AND rr.game_ref NOT LIKE '/Lotus/Upgrades/%' "
            "ORDER BY rr.game_ref LIMIT 1",
            (category,),
        )
        assert row is not None, category
        ref = str(row["ref"])
        app.ledger.clear()
        app._ledger_record_reward(ref)

        state = app.ledger.state()
        assert state.get("stack", {}).get(ref) == 1
        assert ref not in state.get("upgrade", {})
        reward = [e for e in app.ledger.events(limit=10) if e["reason"] == "reward"]
        assert reward and reward[0]["section"] == "stack" and reward[0]["delta"] == 1

        # The matching stack snapshot is not reported as an unexplained change.
        snap = InventorySnapshot()
        snap.stacks = {ref: 1}
        app.ledger.apply_snapshot(snap, "alecaframe")
        assert app.ledger.unresolved() == []
        assert app.ledger.state().get("stack", {}).get(ref) == 1
        assert app.ledger.plat_tx() == []
    finally:
        app.shutdown()


def test_requiem_reward_updates_ledgerx_inventory_view(temp_data_dir):
    app = _app()
    try:
        req = _requiem_ref(app)
        app.config.inventory_mode = "ledgerx"
        app.ledger.clear()
        app._apply_inventory_view()
        got: list = []
        app.inventory_changed.connect(lambda snap: got.append(snap))

        app._ledger_record_reward(req)

        assert got, "ledgerx reward must refresh the inventory view"
        assert got[-1].upgrades.get(req) == 1
        view = app.inventory.load_snapshot()
        assert view.upgrades.get(req) == 1
        assert not view.stacks.get(req)
        assert app.ledger.plat_tx() == []
    finally:
        app.shutdown()
