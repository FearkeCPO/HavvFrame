"""0.6.0 LedgerX — InventoryLedger core (snapshots, deltas, reconcile events, dedupe)."""
from __future__ import annotations

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import InventoryLedger

KUVA = "/Lotus/Types/Items/MiscItems/Kuva"
RELIC = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"
PRIME_BP = "/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"


def _make_db(tmp_path, catalog_path):
    return Database(tmp_path / "ledger.sqlite", catalog_path=catalog_path)


def _snap(kuva=5, relic=3, credits=1000, bp=0):
    s = InventorySnapshot()
    s.stacks = {KUVA: kuva, RELIC: relic}
    if bp:
        s.stacks[PRIME_BP] = bp
    s.credits = credits
    s.platinum = 25
    s.last_sync = "sync-1"
    s.player_level = 17
    return s


def test_ledger_snapshot_then_reward_then_reconcile(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 1000.0)
        assert led.stats()["has_state"] is False
        assert led.to_snapshot().is_empty()

        r = led.apply_snapshot(_snap(), "alecaframe", ts=1000.0)
        assert r["first"] is True and r["changed"] == 0
        st = led.stats()
        assert st["items"] == 2 and st["total"] == 8
        assert st["last_snapshot_ts"] == 1000.0 and st["last_snapshot_source"] == "alecaframe"
        snap = led.to_snapshot()
        assert snap.stacks[KUVA] == 5 and snap.stacks[RELIC] == 3
        assert snap.relic_counts == {RELIC: 3}
        assert snap.credits == 1000 and snap.platinum == 25 and snap.player_level == 17
        assert snap.source == "ledgerx"

        # EE.log: relic reward +1
        assert led.add_event("stack", PRIME_BP, 1, "reward", "ee_log", "/Lotus/StoreItems/...",
                             ts=1010.0) is True
        assert led.to_snapshot().stacks[PRIME_BP] == 1
        ev = led.events()
        assert ev[0]["reason"] == "reward" and ev[0]["delta"] == 1
        assert ev[0]["ref"] == PRIME_BP
        assert led.stats()["events"] == 1

        # next AlecaFrame snapshot: it already contains the reward (bp=1) and one relic was
        # consumed (3 -> 2) without our event: only the unexplained diff becomes an event.
        r2 = led.apply_snapshot(_snap(relic=2, bp=1), "alecaframe", ts=2000.0)
        assert r2["first"] is False and r2["changed"] == 1
        assert r2["removed"] == 1
        ev = led.events()
        assert ev[0]["reason"] == "snapshot" and ev[0]["ref"] == RELIC and ev[0]["delta"] == -1
        assert len(ev) == 2
        assert led.to_snapshot().relic_counts == {RELIC: 2}
        assert led.to_snapshot().stacks[PRIME_BP] == 1
    finally:
        db.close()


def test_ledger_dedupe_and_clamp(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 500.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=500.0)
        assert led.add_event("stack", KUVA, 1, "reward", dedupe="d1") is True
        assert led.add_event("stack", KUVA, 1, "reward", dedupe="d1") is False
        assert led.state()["stack"][KUVA] == 6
        assert led.stats()["events"] == 1

        # cannot go below zero: the event delta is the *actual* change (6 → 0 = −6),
        # while the requested −100 stays in the detail for the audit trail.
        assert led.add_event("stack", KUVA, -100, "manual") is True
        assert KUVA not in led.state()["stack"]
        assert KUVA not in led.to_snapshot().stacks
        assert led.events()[0]["delta"] == -6
        assert "запрошено: -100" in led.events()[0]["detail"]
        # nothing left to remove → not applied, no zero-delta/false event
        assert led.add_event("stack", KUVA, -1, "manual") is False
        assert led.stats()["events"] == 2
    finally:
        db.close()


def test_ledger_clear_and_event_limit(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db)
        led.apply_snapshot(_snap(), "alecaframe")
        for i in range(7):
            led.add_event("stack", KUVA, 1, "reward", ts=100.0 + i)
        assert len(led.events(limit=3)) == 3
        assert led.events(limit=3)[0]["delta"] == 1
        led.clear()
        assert led.stats()["has_state"] is False
        assert led.events() == []
        # a snapshot after clear is «first» again (no reconcile spam)
        r = led.apply_snapshot(_snap(), "alecaframe")
        assert r["first"] is True and r["changed"] == 0
    finally:
        db.close()


def test_ledger_reconcile_queue_and_resolution(tmp_path, catalog_path):
    """0.7.0/0.7.1: недостача со снимка попадает в «Сверку»; приход — drop (не в «Сверку»)."""
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(kuva=5, relic=3), "alecaframe", ts=100.0)
        # unexplained snapshot diff: relic 3 -> 1 (loss), bp +2 (gain)
        led.apply_snapshot(_snap(kuva=5, relic=1, bp=2), "alecaframe", ts=200.0)
        un = led.unresolved()
        # 0.7.1: приход (+2 bp) — это drop; в «Сверке» только недостача (−2 relic).
        assert len(un) == 1
        assert un[0]["ref"] == RELIC and un[0]["delta"] == -2 and un[0]["reason"] == "snapshot"
        assert led.stats()["unresolved"] == 1
        ev = {e["ref"]: e for e in led.events(limit=10) if e["reason"] in ("drop", "snapshot")}
        assert ev[PRIME_BP]["delta"] == 2 and ev[PRIME_BP]["reason"] == "drop"
        # reward events are already «explained» and do not clutter the queue
        led.add_event("stack", KUVA, 1, "reward")
        assert len(led.unresolved()) == 1
        # user says: the −2 relic is a craft
        assert led.resolve_event(un[0]["id"], "craft") is True
        assert led.unresolved() == [] and led.stats()["unresolved"] == 0
        ev = {e["id"]: e for e in led.events(limit=10)}
        assert ev[un[0]["id"]]["reason"] == "craft"
        assert led.resolve_event(999999, "x") is False
    finally:
        db.close()


def test_ledger_positive_backlog_auto_drop(tmp_path, catalog_path):
    """0.7.1: старые «плюсы» в очереди сверки (0.7.0) при первом старте → drop, resolved."""
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(kuva=5, relic=3), "alecaframe", ts=100.0)
        led.add_event("stack", KUVA, 3, "snapshot", "alecaframe", resolved=0)  # old-style +
        led.add_event("stack", RELIC, -1, "snapshot", "alecaframe", resolved=0)
        assert led.unresolved_count() == 2
        assert led.resolve_positive_backlog() == 1
        left = led.unresolved()
        assert len(left) == 1 and left[0]["ref"] == RELIC
        ev = {e["ref"]: e for e in led.events(limit=10)}
        assert ev[KUVA]["reason"] == "drop" and ev[KUVA]["delta"] == 3
        assert led.resolve_positive_backlog() == 0  # nothing left to move
    finally:
        db.close()


def test_ledger_manual_set_qty(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 300.0)
        led.apply_snapshot(_snap(kuva=5, relic=3), "alecaframe", ts=100.0)
        assert led.set_qty(KUVA, 10) is True
        assert led.state()["stack"][KUVA] == 10
        ev = led.events(limit=1)[0]
        assert ev["reason"] == "manual" and ev["delta"] == 5 and ev["source"] == "manual"
        # no-op when the quantity is already right
        assert led.set_qty(KUVA, 10) is True and led.stats()["events"] == 1
        # set to 0 removes the item
        assert led.set_qty(KUVA, 0) is True
        assert KUVA not in led.state()["stack"]
        assert led.set_qty(KUVA, -5) is True  # clamps to 0
        assert KUVA not in led.state()["stack"]
    finally:
        db.close()


def test_catalog_relics_for_reward(catalog, catalog_db):
    """0.7.0: по награде находим релики, в чьей дроп-таблице она есть."""
    row = catalog_db.query_one("SELECT relic_uid, game_ref FROM relic_rewards LIMIT 1")
    assert row is not None
    found = catalog.relics_for_reward(row["game_ref"])
    assert row["relic_uid"] in found
    assert catalog.relics_for_reward("") == []


# --------------------------------------------------------------------------- 0.6.3: крафт
RECIPE = "/Lotus/Types/Recipes/Components/BronzeSpectreBlueprint"
RESULT = "/Lotus/Types/Restoratives/Consumable/BronzeSpectre"
ING1 = "/Lotus/Types/Items/MiscItems/Salvage"
ING2 = "/Lotus/Types/Items/MiscItems/Ferrite"
CRAFT_RECIPES = {RECIPE: {"result": RESULT, "num": 10, "ingredients": [[ING1, 7500], [ING2, 5000]]}}


def test_ledger_craft_start_and_claim(tmp_path, catalog_path):
    """0.6.3: старт крафта → −чертёж/−ингредиенты (craft_start); claim → +результат."""
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        s0 = InventorySnapshot()
        s0.stacks = {RECIPE: 1, ING1: 10000, ING2: 6000}
        led.apply_snapshot(s0, "alecaframe", ts=100.0, recipes=CRAFT_RECIPES)

        # крафт начат: списаны чертёж и ингредиенты, появился PendingRecipes
        s1 = InventorySnapshot()
        s1.stacks = {ING1: 2500, ING2: 1000}
        s1.pending = {RECIPE: 123456}
        led.apply_snapshot(s1, "alecaframe", ts=200.0, recipes=CRAFT_RECIPES)
        assert led.unresolved() == []  # крафт объяснён, в «Сверку» не попал
        ev = {e["ref"]: e for e in led.events(limit=10)}
        assert ev[RECIPE]["reason"] == "craft_start" and ev[RECIPE]["delta"] == -1
        assert ev[ING1]["delta"] == -7500 and ev[ING1]["reason"] == "craft_start"
        assert ev[ING2]["delta"] == -5000 and ev[ING2]["reason"] == "craft_start"

        # крафт получен: рецепт ушёл из PendingRecipes, пришло +10 результата
        s2 = InventorySnapshot()
        s2.stacks = {ING1: 2500, ING2: 1000, RESULT: 10}
        led.apply_snapshot(s2, "alecaframe", ts=300.0, recipes=CRAFT_RECIPES)
        assert led.unresolved() == []
        ev2 = {e["ref"]: e for e in led.events(limit=10)}
        assert ev2[RESULT]["reason"] == "craft_claim" and ev2[RESULT]["delta"] == 10
        assert led.to_snapshot().stacks.get(RESULT) == 10
    finally:
        db.close()


def test_ledger_craft_without_recipes_stays_unresolved(tmp_path, catalog_path):
    """Без рецепта (или рецепт неизвестен) крафт не угадываем — недостача в «Сверке»."""
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        s0 = InventorySnapshot()
        s0.stacks = {RECIPE: 1, ING1: 10000}
        led.apply_snapshot(s0, "alecaframe", ts=100.0)
        s1 = InventorySnapshot()
        s1.stacks = {ING1: 2500}
        s1.pending = {RECIPE: 1}
        led.apply_snapshot(s1, "alecaframe", ts=200.0)  # recipes не передали
        un = led.unresolved()
        assert len(un) == 2 and all(e["reason"] == "snapshot" for e in un)
    finally:
        db.close()


def test_recipes_asset_loaded():
    from havvframe.core.recipes import load_recipes

    recipes = load_recipes()
    assert len(recipes) > 1000
    info = recipes.get(RECIPE)
    assert info is not None and info["num"] == 10
    assert info["result"] == RESULT
    assert [ING1, 7500] in info["ingredients"]


def test_ledger_craft_inferred_without_pending(tmp_path, catalog_path):
    """0.6.4: крафт целиком между снимками (pending не виден) — выводим по диффам."""
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        s0 = InventorySnapshot()
        s0.stacks = {RECIPE: 1, ING1: 10000, ING2: 6000}
        led.apply_snapshot(s0, "alecaframe", ts=100.0, recipes=CRAFT_RECIPES)
        # ни одного pending-снимка: сразу результат — все расходники ушли, результат пришёл
        s1 = InventorySnapshot()
        s1.stacks = {ING1: 2500, ING2: 1000, RESULT: 10}
        led.apply_snapshot(s1, "alecaframe", ts=200.0, recipes=CRAFT_RECIPES)
        assert led.unresolved() == []
        ev = {e["ref"]: e for e in led.events(limit=10)}
        assert ev[RECIPE]["reason"] == "craft_start" and ev[RECIPE]["delta"] == -1
        assert ev[ING1]["reason"] == "craft_start" and ev[ING1]["delta"] == -7500
        assert ev[ING2]["reason"] == "craft_start" and ev[ING2]["delta"] == -5000
        assert ev[RESULT]["reason"] == "craft_claim" and ev[RESULT]["delta"] == 10
    finally:
        db.close()


def test_ledger_craft_inference_needs_result(tmp_path, catalog_path):
    """Без прихода результата это не крафт: недостача остаётся в «Сверке»."""
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        s0 = InventorySnapshot()
        s0.stacks = {RECIPE: 1, ING1: 10000, ING2: 6000}
        led.apply_snapshot(s0, "alecaframe", ts=100.0, recipes=CRAFT_RECIPES)
        s1 = InventorySnapshot()
        s1.stacks = {ING1: 2500, ING2: 1000}  # без RESULT
        led.apply_snapshot(s1, "alecaframe", ts=200.0, recipes=CRAFT_RECIPES)
        assert len(led.unresolved()) == 3
    finally:
        db.close()


def test_ledger_plat_tx(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        assert led.add_plat(delta=14, category="prime_junk", item="X", qty=2, unit_price=7, note="t", ts=100.0) > 0
        assert led.add_plat(delta=0) == 0
        tx = led.plat_tx()
        assert len(tx) == 1 and tx[0]["delta"] == 14 and tx[0]["category"] == "prime_junk"
        assert tx[0]["qty"] == 2 and tx[0]["unit_price"] == 7
    finally:
        db.close()


def test_platinum_report_buckets(tmp_path, catalog_path):
    """0.6.6: platinum_report — сегодня / неделя / месяц / по дням / последние."""
    import time as _time

    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db)
        # 2026-12-23 — среда; неделя с понедельника 21.12, месяц с 01.12
        now = _time.mktime((2026, 12, 23, 15, 0, 0, 0, 0, -1))
        led.add_plat(14, "prime_junk", "X", 2, 7, ts=now - 3600)           # сегодня
        led.add_plat(30, "trade", "Y", 1, 30, ts=now - 1800)              # сегодня
        led.add_plat(-20, "purchase", "Z", 1, 20, ts=now - 600)           # сегодня (расход)
        led.add_plat(40, "trade", "W", 1, 40, ts=now - 2 * 86400)         # пн этой недели
        led.add_plat(10, "prime_junk", "V", 1, 10, ts=now - 10 * 86400)   # этот месяц (13.12)
        led.add_plat(99, "trade", "U", 1, 99, ts=now - 40 * 86400)        # прошлый месяц
        rep = led.platinum_report(now=now, days=14)
        assert rep["has_data"] is True
        t = rep["today"]
        assert (t["earned"], t["spent"], t["net"], t["count"]) == (44, 20, 24, 3)
        assert t["categories"] == {"prime_junk": 14, "trade": 30}
        w = rep["week"]
        assert (w["earned"], w["spent"], w["count"]) == (84, 20, 4)
        m = rep["month"]
        assert (m["earned"], m["spent"], m["count"]) == (94, 20, 5)
        assert rep["all_time"]["earned"] == 193
        # по дням: 14 точек, последняя — сегодня
        assert len(rep["series"]) == 14
        assert rep["series"][-1]["day"] == "23.12" and rep["series"][-1]["earned"] == 44
        assert rep["series"][-3]["day"] == "21.12" and rep["series"][-3]["earned"] == 40
        # последние — свежие первыми
        assert rep["recent"][0]["delta"] == -20 and rep["recent"][0]["item"] == "Z"
        # топ предметов за месяц
        top = {x["name"]: x for x in m["top"]}
        assert top["W"]["total"] == 40 and top["X"]["qty"] == 2 and top["X"]["count"] == 1
        # пустой отчёт
        empty = InventoryLedger(_make_db(tmp_path / "e", catalog_path)).platinum_report(now=now)
        assert empty["has_data"] is False and empty["today"]["earned"] == 0
    finally:
        db.close()


def test_platinum_report_balance_and_stats(tmp_path, catalog_path):
    """0.6.7: баланс из снимков (Δ, неучтено) + рекорды/серии/средний чек."""
    import time as _time

    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db)
        now = _time.mktime((2026, 12, 23, 15, 0, 0, 0, 0, -1))
        # продажи: сегодня 14+30, вчера 40, позавчера 12; расход сегодня −20
        led.add_plat(14, "prime_junk", "X", 2, 7, ts=now - 3600)
        led.add_plat(30, "trade", "Y", 1, 30, ts=now - 1800)
        led.add_plat(40, "trade", "W", 1, 40, ts=now - 86400)
        led.add_plat(12, "trade", "Q", 1, 12, ts=now - 2 * 86400)
        led.add_plat(-20, "purchase", "Z", 1, 20, ts=now - 600)
        # балансы из снимков: 400 (3 дня назад) → 486 (минуту назад)
        s = InventorySnapshot()
        s.stacks = {"/x": 1}
        s.platinum = 400
        led.apply_snapshot(s, "alecaframe", ts=now - 3 * 86400)
        s2 = InventorySnapshot()
        s2.stacks = {"/x": 1}
        s2.platinum = 486
        led.apply_snapshot(s2, "alecaframe", ts=now - 60)
        rep = led.platinum_report(now=now)
        assert rep["balance_now"] == 486
        t = rep["today"]
        assert (t["earned"], t["spent"], t["income_count"], t["expense_count"]) == (44, 20, 2, 1)
        assert t["balance_start"] == 400 and t["balance_end"] == 486
        assert t["balance_delta"] == 86
        assert t["unexplained"] == 86 - (44 - 20)  # 62 — неучтено (например, покупки)
        st = rep["stats"]
        assert st["avg_check_month"] == 24.0  # 96 / 4 продажи
        assert st["best_sale"]["delta"] == 40 and st["best_sale"]["item"] == "W"
        assert st["best_day"]["earned"] == 44 and st["best_day"]["day"] == "23.12"
        assert st["streak"] == 3 and st["best_streak"] == 3
        # месяц: те же 96, баланс 400 → 486
        assert rep["month"]["earned"] == 96 and rep["month"]["balance_delta"] == 86
        assert rep["month"]["balance_partial"] is True  # снимка до 1-го числа нет
        assert t["balance_partial"] is False
        assert t["expense_categories"] == {"purchase": 20}
    finally:
        db.close()


def test_platinum_report_partial_balance_window(tmp_path, catalog_path):
    """0.6.10: при частичном балансе «неучтено» считается только по окну с первого снимка."""
    import time as _time

    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db)
        now = _time.mktime((2026, 12, 23, 15, 0, 0, 0, 0, -1))
        led.add_plat(14, "prime_junk", "X", 1, 14, ts=now - 3600)  # до первого снимка
        s = InventorySnapshot()
        s.stacks = {"/x": 1}
        s.platinum = 514
        led.apply_snapshot(s, "alecaframe", ts=now - 1800)  # первый снимок (частичный период)
        rep = led.platinum_report(now=now)
        t = rep["today"]
        assert t["balance_partial"] is True and t["balance_start"] == 514
        assert t["balance_delta"] == 0 and t["earned"] == 14
        assert t["unexplained"] == 0  # окно с первого снимка: операций после него нет
        assert t["elapsed_days"] == 1
        # продажа +20 после снимка и новый снимок 534 → окно полностью объяснено
        led.add_plat(20, "trade", "Y", 1, 20, ts=now - 600)
        s2 = InventorySnapshot()
        s2.stacks = {"/x": 1}
        s2.platinum = 534
        led.apply_snapshot(s2, "alecaframe", ts=now - 300)
        rep2 = led.platinum_report(now=now)
        t2 = rep2["today"]
        assert t2["earned"] == 34 and t2["balance_delta"] == 20 and t2["unexplained"] == 0
        assert rep2["week"]["elapsed_days"] == 3 and rep2["month"]["elapsed_days"] == 23
    finally:
        db.close()
