"""LedgerX mode is a live inventory read model; AlecaFrame is an isolated archive."""
from __future__ import annotations

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.inventory.normalizer import FULL_INVENTORY_SECTIONS
from havvframe.inventory.service import InventoryService
from havvframe.ui.data import inventory_rows

PRIME_SLUG = "redeemer_prime_blade"
ARCANE_SLUG = "arcane_barrier"
ARCANE_REF = "/Lotus/Upgrades/CosmeticEnhancers/Defensive/InstantShieldOnDamage"


def _payload(*, stacks=None, pending=(), upgrades=None, raw_upgrades=None) -> dict:
    raw: dict = {
        "Recipes": [{"ItemType": ref, "ItemCount": int(n)} for ref, n in (stacks or {}).items()],
        "PendingRecipes": [
            {
                "ItemType": ref,
                "CompletionDate": {"$date": {"$numberLong": "1000000000000"}},
                "ItemId": {"$oid": f"pending-{i}"},
            }
            for i, ref in enumerate(pending)
        ],
        "Upgrades": list(upgrades or []),
        "RawUpgrades": list(raw_upgrades or []),
    }
    for section in FULL_INVENTORY_SECTIONS:
        raw.setdefault(section, [])
    return raw


def _app(mode: str = "alecaframe") -> HavvFrameApp:
    cfg = AppConfig(inventory_mode=mode)
    cfg.overlay_enabled = False
    return HavvFrameApp(cfg, create_overlay=False)


def _item(app: HavvFrameApp, slug: str) -> dict:
    item = app.catalog.get_item_by_slug(slug)
    assert isinstance(item, dict)
    return item


def _archive(app: HavvFrameApp):
    """Read the AlecaFrame/import archive directly (no LedgerX live view)."""
    return InventoryService(app.db, app.catalog).load_snapshot(refresh=True)


def _ledger_rows(app: HavvFrameApp, tab: str) -> dict[str, dict]:
    return {r["id"]: r for r in inventory_rows(app.db, tab, mode="ledgerx")}


def _aleca_rows(app: HavvFrameApp, tab: str) -> dict[str, dict]:
    return {r["id"]: r for r in inventory_rows(app.db, tab)}


@pytest.fixture
def app(temp_data_dir):
    instance = _app()
    yield instance
    try:
        instance.shutdown()
    except Exception:  # noqa: BLE001
        pass


def test_ledgerx_ui_rows_snapshot_marks_and_sell_limit_follow_every_mutation(app):
    prime = _item(app, PRIME_SLUG)
    ref = prime["game_ref"]
    app._apply_inventory(_payload(stacks={ref: 2}), "alecaframe")
    assert _aleca_rows(app, "prime")[prime["id"]]["count"] == 2
    # Change the ledger only: the archive (and its UI rows) stays at 2.
    assert app.manual_set_qty(ref, 5)
    assert _aleca_rows(app, "prime")[prime["id"]]["count"] == 2
    assert app.ledger.state()["stack"][ref] == 5

    app.set_inventory_mode("ledgerx")
    assert app.inventory_mode() == "ledgerx"
    assert _ledger_rows(app, "prime")[prime["id"]]["count"] == 5
    snap = app.inventory.load_snapshot()
    assert snap.source == "ledgerx" and snap.stacks[ref] == 5
    assert app.snapshot.source == "ledgerx" and app.snapshot.stacks[ref] == 5
    assert app.inventory.summary()["source"] == "ledgerx"
    marks = app.inventory.marks_for_item(prime["id"])
    assert marks.owned is True and marks.owned_count == 5
    assert app._sellable_quantity(prime["id"]) == 5
    # The AlecaFrame archive kept the old raw snapshot.
    assert _archive(app).stacks[ref] == 2

    # LedgerX reward (+1) refreshes snapshot, marks, sell limit and UI rows.
    app._ledger_record_reward(ref)
    assert app.ledger.state()["stack"][ref] == 6
    assert _ledger_rows(app, "prime")[prime["id"]]["count"] == 6
    assert app.inventory.load_snapshot().stacks[ref] == 6
    assert app.snapshot.stacks[ref] == 6
    assert app.inventory.marks_for_item(prime["id"]).owned_count == 6
    assert app._sellable_quantity(prime["id"]) == 6

    # LedgerX WFM sale (-2) refreshes the same view.
    order = {"id": "o1", "itemId": prime["id"], "platinum": 10, "quantity": 2, "type": "sell"}
    app._ledger_wf_sale(order, 2, explicit=True)
    assert app.ledger.state()["stack"][ref] == 4
    assert _ledger_rows(app, "prime")[prime["id"]]["count"] == 4
    assert app.inventory.load_snapshot().stacks[ref] == 4
    assert app.snapshot.stacks[ref] == 4
    assert app.inventory.marks_for_item(prime["id"]).owned_count == 4
    assert app._sellable_quantity(prime["id"]) == 4

    # Manual set_qty refreshes the same view.
    assert app.manual_set_qty(ref, 9)
    assert _ledger_rows(app, "prime")[prime["id"]]["count"] == 9
    assert app.inventory.load_snapshot().stacks[ref] == 9
    assert app.snapshot.stacks[ref] == 9
    assert app.inventory.marks_for_item(prime["id"]).owned_count == 9
    assert app._sellable_quantity(prime["id"]) == 9
    assert _archive(app).stacks[ref] == 2


def test_inventory_page_reload_reads_ledger_state_in_ledgerx(qapp, app):
    from havvframe.ui.pages_inventory import InventoryPage

    prime = _item(app, PRIME_SLUG)
    ref = prime["game_ref"]
    app._apply_inventory(_payload(stacks={ref: 2}), "alecaframe")
    assert app.manual_set_qty(ref, 7)
    app.set_inventory_mode("ledgerx")
    page = InventoryPage(app)
    try:
        assert [r["id"] for r in page._all_rows] == [prime["id"]]
        assert page._all_rows[0]["count"] == 7  # ledger_state, not archive 2
        app.manual_set_qty(ref, 4)
        page.reload()
        assert page._all_rows[0]["count"] == 4
        # Switching back shows the untouched AlecaFrame archive again.
        app.set_inventory_mode("alecaframe")
        page.reload()
        assert page._all_rows[0]["count"] == 2
    finally:
        page._timer.stop()
        page._resize_timer.stop()
        page._ratio_timer.stop()
        page.hide()
        page.deleteLater()
        qapp.processEvents()


def test_ledgerx_rows_reserve_pending_and_hide_pending_only(app):
    prime = _item(app, PRIME_SLUG)
    ref = prime["game_ref"]
    app._apply_inventory(_payload(stacks={ref: 3}, pending=[ref, ref]), "alecaframe")
    app.set_inventory_mode("ledgerx")
    assert _ledger_rows(app, "prime")[prime["id"]]["count"] == 1
    snap = app.inventory.load_snapshot()
    assert snap.stacks[ref] == 3 and snap.pending_counts[ref] == 2
    assert snap.available_count(ref) == 1
    assert app.inventory.marks_for_item(prime["id"]).owned_count == 1
    assert app._sellable_quantity(prime["id"]) == 1

    # Pending-only: the row disappears from the ledgerx view and the sale limit is 0.
    assert app.manual_set_qty(ref, 2)
    assert prime["id"] not in _ledger_rows(app, "prime")
    marks = app.inventory.marks_for_item(prime["id"])
    assert marks.owned is False and marks.owned_count == 0 and marks.in_foundry is True
    assert app._sellable_quantity(prime["id"]) == 0
    # The AlecaFrame archive still has its own raw 3 / pending 2 snapshot.
    assert _aleca_rows(app, "prime")[prime["id"]]["count"] == 1
    assert _archive(app).pending_counts[ref] == 2


def test_alecaframe_payload_is_a_noop_in_ledgerx(app):
    prime = _item(app, PRIME_SLUG)
    ref = prime["game_ref"]
    app._apply_inventory(_payload(stacks={ref: 2}), "alecaframe")
    app.set_inventory_mode("ledgerx")

    archive_before = _archive(app)
    state_before = app.ledger.state()
    events_before = len(app.ledger.events(limit=1000))
    snapshot_before = app.snapshot
    view_before = app.inventory.load_snapshot()
    seen: dict[str, list] = {"inventory_changed": [], "status_changed": [], "notice": []}
    app.inventory_changed.connect(seen["inventory_changed"].append)
    app.status_changed.connect(lambda: seen["status_changed"].append(True))
    app.notice.connect(seen["notice"].append)

    intruder = _payload(stacks={ref: 99})
    app._handle_aleca_payload(intruder)
    app._handle_import_payload(intruder)
    app._aleca_payload.emit(intruder)  # already queued when the mode switched
    app._import_payload.emit(intruder)

    assert app.ledger.state() == state_before
    assert len(app.ledger.events(limit=1000)) == events_before
    archive_after = _archive(app)
    assert archive_after.stacks == archive_before.stacks
    assert archive_after.upgrades == archive_before.upgrades
    assert app.snapshot is snapshot_before
    assert app.inventory.load_snapshot() is view_before
    assert _ledger_rows(app, "prime")[prime["id"]]["count"] == 2
    assert seen == {"inventory_changed": [], "status_changed": [], "notice": []}


def test_refresh_and_import_do_not_read_aleca_or_touch_archive_in_ledgerx(
    app, monkeypatch, tmp_path
):
    prime = _item(app, PRIME_SLUG)
    ref = prime["game_ref"]
    app._apply_inventory(_payload(stacks={ref: 2}), "alecaframe")
    app.set_inventory_mode("ledgerx")
    archive_before = _archive(app)
    notes: list[str] = []
    errors: list[str] = []
    app.notice.connect(notes.append)
    app.error.connect(errors.append)
    called: list[object] = []
    monkeypatch.setattr("havvframe.app.read_alecaframe", lambda *a, **k: called.append(a))

    app.refresh_inventory()
    app.import_inventory_file(tmp_path / "missing.json")

    assert called == []  # no AlecaFrame read / no worker thread
    assert errors == []
    assert any("LedgerX" in n for n in notes)
    assert any("импорт" in n for n in notes)
    assert _archive(app).stacks == archive_before.stacks
    assert _ledger_rows(app, "prime")[prime["id"]]["count"] == 2


class _FakeWatcher:
    created: list["_FakeWatcher"] = []

    def __init__(self, path, on_payload, poll_interval=1.0, on_error=None):
        self.path = path
        self.on_payload = on_payload
        self.on_error = on_error
        self.started = 0
        self.stopped = 0
        self.running = False
        _FakeWatcher.created.append(self)

    def start(self):
        self.started += 1
        self.running = True
        return self

    def stop(self, timeout: float = 2.0):
        self.stopped += 1
        self.running = False

    def status(self):
        return {"running": self.running, "exists": False, "delivered": 0}


def test_watcher_lifecycle_follows_inventory_mode(monkeypatch, temp_data_dir):
    import havvframe.app as app_mod

    monkeypatch.setattr(app_mod, "AlecaFrameWatcher", _FakeWatcher)
    _FakeWatcher.created = []
    instance = _app()
    try:
        instance.start()
        assert len(_FakeWatcher.created) == 1
        first = _FakeWatcher.created[0]
        assert first.started == 1 and first.stopped == 0 and first.running

        instance.set_inventory_mode("ledgerx")
        assert first.stopped == 1 and not first.running
        assert instance._aleca_watcher is None
        # idempotent: no new watcher, no extra stop
        instance.set_inventory_mode("ledgerx")
        assert len(_FakeWatcher.created) == 1 and first.stopped == 1

        instance.set_inventory_mode("alecaframe")
        assert len(_FakeWatcher.created) == 2
        second = _FakeWatcher.created[1]
        assert second.started == 1 and second.stopped == 0 and second.running
        instance.set_inventory_mode("alecaframe")
        assert len(_FakeWatcher.created) == 2 and second.started == 1
    finally:
        instance.shutdown()
    assert second.stopped == 1


def test_start_in_ledgerx_never_starts_watcher(monkeypatch, temp_data_dir):
    import havvframe.app as app_mod

    monkeypatch.setattr(app_mod, "AlecaFrameWatcher", _FakeWatcher)
    _FakeWatcher.created = []
    instance = _app("ledgerx")
    try:
        instance.start()
        assert _FakeWatcher.created == []
        assert instance._aleca_watcher is None
        # Returning to AlecaFrame while running starts it; going back stops it.
        instance.set_inventory_mode("alecaframe")
        assert len(_FakeWatcher.created) == 1 and _FakeWatcher.created[0].started == 1
        instance.set_inventory_mode("ledgerx")
        assert _FakeWatcher.created[0].stopped == 1 and instance._aleca_watcher is None
    finally:
        instance.shutdown()


def test_roundtrip_alecaframe_ledgerx_alecaframe_keeps_archive_and_hides_stale_ranks(app):
    prime = _item(app, PRIME_SLUG)
    ref = prime["game_ref"]
    arcane = _item(app, ARCANE_SLUG)
    aref = arcane["game_ref"]
    app._apply_inventory(
        _payload(
            stacks={ref: 3},
            pending=[ref],
            upgrades=[
                {"ItemType": aref, "UpgradeFingerprint": '{"lvl":5}'},
                {"ItemType": aref, "UpgradeFingerprint": '{"lvl":2}'},
            ],
            raw_upgrades=[{"ItemType": aref, "ItemCount": 1}],
        ),
        "alecaframe",
    )
    assert _aleca_rows(app, "prime")[prime["id"]]["count"] == 2
    aleca_arcane = _aleca_rows(app, "arcanes")[arcane["id"]]
    assert aleca_arcane["count"] == 3 and aleca_arcane["ranks"] == {5: 1, 2: 1, 0: 1}
    assert app.inventory.load_snapshot().upgrades[aref] == 3

    app.set_inventory_mode("ledgerx")
    # LedgerX now stores the exact rank distribution from the snapshot; the stale
    # archive table is still not used as the source for this view.
    led_arcane = _ledger_rows(app, "arcanes")[arcane["id"]]
    assert led_arcane["count"] == 3
    assert led_arcane["ranks"] == {5: 1, 2: 1, 0: 1}
    assert led_arcane["rank"] == 5 and led_arcane["ranks_known"] is True
    assert led_arcane["max_rank"] == int(arcane["max_rank"])
    led_snapshot = app.inventory.load_snapshot()
    assert led_snapshot.source == "ledgerx" and led_snapshot.upgrades[aref] == 3
    assert led_snapshot.upgrade_levels == {aref: {5: 1, 2: 1, 0: 1}}
    # The ledger moved away from the archive.
    assert app.manual_set_qty(ref, 5)
    assert _ledger_rows(app, "prime")[prime["id"]]["count"] == 4
    assert _aleca_rows(app, "prime")[prime["id"]]["count"] == 2
    # A rank-aware LedgerX sale changes only the ledger copy, never the archive.
    app._ledger_wf_sale(
        {"id": "r5", "itemId": arcane["id"], "type": "sell", "platinum": 10,
         "quantity": 1, "rank": 5},
        1,
        explicit=True,
    )
    assert app.ledger.to_snapshot().upgrade_levels == {aref: {2: 1, 0: 1}}
    assert _aleca_rows(app, "arcanes")[arcane["id"]]["ranks"] == {5: 1, 2: 1, 0: 1}

    # Back to AlecaFrame: the archive (raw stacks, pending, ranks) is intact.
    app.set_inventory_mode("alecaframe")
    back = app.inventory.load_snapshot(refresh=True)
    assert back.source == "db"
    assert back.stacks[ref] == 3 and back.pending_counts[ref] == 1
    assert back.upgrades[aref] == 3
    assert app.snapshot.stacks[ref] == 3
    assert _aleca_rows(app, "prime")[prime["id"]]["count"] == 2
    restored = _aleca_rows(app, "arcanes")[arcane["id"]]
    assert restored["count"] == 3 and restored["ranks"] == {5: 1, 2: 1, 0: 1}
    assert app.inventory.marks_for_item(prime["id"]).owned_count == 2
    assert app._sellable_quantity(prime["id"]) == 2

    # A fresh AlecaFrame payload updates the archive again (full replace clears the
    # old per-rank rows: the stale lvl 5 / 2 must not survive the new snapshot).
    app._apply_inventory(
        _payload(
            stacks={ref: 4},
            upgrades=[{"ItemType": aref, "UpgradeFingerprint": '{"lvl":0}'}],
        ),
        "alecaframe",
    )
    assert _aleca_rows(app, "prime")[prime["id"]]["count"] == 4
    fresh = _aleca_rows(app, "arcanes")[arcane["id"]]
    assert fresh["count"] == 1 and fresh["ranks"] == {0: 1}
    levels = {
        int(r["level"]): int(r["item_count"])
        for r in app.db.query(
            "SELECT level, item_count FROM inventory_upgrade_levels WHERE game_ref = ?",
            (aref,),
        )
    }
    assert levels == {0: 1}
    assert app.ledger.state()["stack"][ref] == 4


def test_first_start_and_restart_in_ledgerx_without_aleca_stays_empty(temp_data_dir):
    first = _app()
    prime = _item(first, PRIME_SLUG)
    ref = prime["game_ref"]
    try:
        first._apply_inventory(_payload(stacks={ref: 2}), "alecaframe")
        assert _aleca_rows(first, "prime")[prime["id"]]["count"] == 2
        first.ledger.clear()  # archive populated, ledger book empty
        first.config.inventory_mode = "ledgerx"
        first._persist_config()
    finally:
        first.shutdown()

    restarted = _app("ledgerx")
    try:
        # No seed from the AlecaFrame archive and no fallback rows in ledgerx.
        assert restarted.ledger.stats()["has_state"] is False
        snap = restarted.inventory.load_snapshot(refresh=True)
        assert snap.source == "ledgerx" and snap.is_empty()
        assert restarted.snapshot.source == "ledgerx" and restarted.snapshot.is_empty()
        assert restarted.inventory.summary()["loaded"] is False
        assert restarted.inventory.summary()["source"] == "ledgerx"
        assert _ledger_rows(restarted, "prime") == {}
        assert restarted._sellable_quantity(prime["id"]) == 0
        assert restarted.inventory.marks_for_item(prime["id"]).owned is False
        health = restarted.inventory_health()
        assert health["mode"] == "ledgerx" and health["fallback"] is False
        # The archive itself is still there for a later switch back to AlecaFrame.
        assert _aleca_rows(restarted, "prime")[prime["id"]]["count"] == 2
        # Same-mode switch is a no-op.
        assert restarted.set_inventory_mode("ledgerx") is None
        assert restarted.ledger.stats()["has_state"] is False
        assert _ledger_rows(restarted, "prime") == {}
    finally:
        restarted.shutdown()
