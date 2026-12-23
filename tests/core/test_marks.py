"""Tests for havvframe.inventory.marks.compute_marks / aggregate_marks.

Expected labels/counts come from the research audit of the real inventory
(research/data/real_inventory_marks_output.txt, docs/research/market-data.md §6.3-6.4).
The fixture is only read through the session-scoped normalized snapshot.
"""
from __future__ import annotations

import pytest

from havvframe.core.catalog import Catalog
from havvframe.core.models import InventorySnapshot, ItemMarks
from havvframe.inventory.marks import (
    MAX_MASTERY_RANK,
    WARFRAME_TAGS,
    aggregate_marks,
    compute_marks,
    rank_from_xp,
)

from .conftest import snapshot_fingerprint

GYRE_ROOT = "/Lotus/Powersuits/Gyre/GyrePrime"
LEX_ROOT = "/Lotus/Weapons/Tenno/Pistols/PrimeLex/PrimeLex"
MESO_Y2_RELIC_SLUG = "meso_y2_relic"
CHROMA_NEUROPTICS_BP_ID = "5ba9f2024567de01415f6389"  # ChromaPrimeHelmetBlueprint


def _marks(catalog: Catalog, snapshot: InventorySnapshot, key: str) -> ItemMarks:
    """Compute marks by item id / slug / game ref (whatever the key is)."""
    return compute_marks(key, snapshot, catalog)


# --------------------------------------------------------------------------- real snapshot: Meso Y2 pool
def test_gyre_systems_blueprint_marks(catalog: Catalog, real_snapshot: InventorySnapshot):
    m = _marks(catalog, real_snapshot, "gyre_prime_systems_blueprint")
    assert m.owned is True
    assert m.owned_count == 2
    assert m.owned_label == "Уже есть: 2 шт. (чертёж)"
    assert m.in_foundry is False and m.foundry_label == ""
    assert m.set_name == "Джайра Прайм: Комплект"
    assert (m.set_have, m.set_total) == (2, 4)
    assert m.set_complete is False
    assert m.set_label == (
        "Не хватает для сета (2 из 4): Джайра Прайм (Чертеж), Джайра Прайм: Каркас (Чертеж)"
    )
    assert m.mastered is False and m.mastery_label == ""
    assert m.summary_lines == [
        "Уже есть: 2 шт. (чертёж)",
        "Не хватает для сета (2 из 4): Джайра Прайм (Чертеж), Джайра Прайм: Каркас (Чертеж)",
    ]


def test_lex_blueprint_marks(catalog: Catalog, real_snapshot: InventorySnapshot):
    m = _marks(catalog, real_snapshot, "lex_prime_blueprint")
    assert m.owned is False and m.owned_count == 0 and m.owned_label == ""
    assert m.in_foundry is False
    assert (m.set_have, m.set_total) == (1, 3)
    assert m.set_complete is False
    assert m.set_label == "Не хватает для сета (2 из 3): Лекс Прайм (Чертеж), Лекс Прайм: Ствол"
    assert m.summary_lines == [m.set_label]


def test_bronco_receiver_marks(catalog: Catalog, real_snapshot: InventorySnapshot):
    m = _marks(catalog, real_snapshot, "bronco_prime_receiver")
    assert m.owned is True and m.owned_count == 1
    assert m.owned_label == "Уже есть: 1 шт."
    assert (m.set_have, m.set_total) == (2, 3)
    assert m.set_complete is False
    assert m.set_label == "Не хватает для сета (1 из 3): Бронко Прайм (Чертеж)"
    assert m.summary_lines == ["Уже есть: 1 шт.", "Не хватает для сета (1 из 3): Бронко Прайм (Чертеж)"]


def test_daikyu_and_styanax_and_yareli_marks(catalog: Catalog, real_snapshot: InventorySnapshot):
    daikyu = _marks(catalog, real_snapshot, "daikyu_prime_upper_limb")
    assert daikyu.owned is False
    assert (daikyu.set_have, daikyu.set_total) == (1, 5)
    assert daikyu.set_complete is False
    assert daikyu.set_label == (
        "Не хватает для сета (4 из 5): Дайкю Прайм (Чертеж), Дайкю Прайм: Верхнее Плечо, "
        "Дайкю Прайм: Нижнее Плечо, Дайкю Прайм: Рукоять"
    )
    assert daikyu.summary_lines == [daikyu.set_label]

    styanax = _marks(catalog, real_snapshot, "styanax_prime_chassis_blueprint")
    assert styanax.owned is False
    assert (styanax.set_have, styanax.set_total) == (0, 4)
    assert styanax.set_label == (
        "Не хватает для сета (4 из 4): Стинакс Прайм (Чертеж), Стинакс Прайм: Каркас (Чертеж), "
        "Стинакс Прайм: Нейрооптика (Чертеж), Стинакс Прайм: Система (Чертеж)"
    )
    assert styanax.summary_lines == [styanax.set_label]

    yareli = _marks(catalog, real_snapshot, "yareli_prime_neuroptics_blueprint")
    assert yareli.owned is False
    assert (yareli.set_have, yareli.set_total) == (0, 4)
    assert yareli.set_label == (
        "Не хватает для сета (4 из 4): Ярели Прайм (Чертеж), Ярели Прайм: Каркас (Чертеж), "
        "Ярели Прайм: Нейрооптика (Чертеж), Ярели Прайм: Система (Чертеж)"
    )
    assert yareli.summary_lines == [yareli.set_label]


# --------------------------------------------------------------------------- real: crafted components / pending
def test_crafted_warframe_components_count_as_owned(catalog: Catalog, real_snapshot: InventorySnapshot):
    # Chroma Prime: Chassis & Neuroptics blueprints were consumed; built components are in MiscItems.
    for key in ("chroma_prime_chassis_blueprint", CHROMA_NEUROPTICS_BP_ID):
        m = compute_marks(key, real_snapshot, catalog)
        assert m.owned is True and m.owned_count == 1, key
        assert m.owned_label == "Уже есть: 1 шт. (собранный компонент)", key
        # The System blueprint is still in the foundry: the set waits for it.
        assert m.set_complete is False, key
        assert m.set_label == (
            "Сет почти собран; в кузнице: Хрома Прайм: Система (Чертеж)"
        ), key
        assert m.set_name == "Хрома Прайм: Комплект", key
        assert (m.set_have, m.set_total) == (3, 4), key
        assert m.summary_lines == [
            "Уже есть: 1 шт. (собранный компонент)",
            "Сет почти собран; в кузнице: Хрома Прайм: Система (Чертеж)",
        ]


def test_pending_component_blueprint_is_in_foundry_and_set_waits(catalog: Catalog, real_snapshot: InventorySnapshot):
    m = _marks(catalog, real_snapshot, "chroma_prime_systems_blueprint")
    assert m.owned is False and m.owned_count == 0
    assert m.owned_label == ""
    assert m.in_foundry is True and m.foundry_label == "В кузнице"
    assert m.set_complete is False
    assert m.set_label == "Сет почти собран; в кузнице: Хрома Прайм: Система (Чертеж)"
    assert (m.set_have, m.set_total) == (3, 4)
    assert m.summary_lines == [
        "В кузнице",
        "Сет почти собран; в кузнице: Хрома Прайм: Система (Чертеж)",
    ]


def test_chroma_main_blueprint(catalog: Catalog, real_snapshot: InventorySnapshot):
    m = _marks(catalog, real_snapshot, "chroma_prime_blueprint")
    assert m.owned is True and m.owned_count == 1
    assert m.owned_label == "Уже есть: 1 шт. (чертёж)"
    assert m.set_complete is False
    assert m.set_label == "Сет почти собран; в кузнице: Хрома Прайм: Система (Чертеж)"


# --------------------------------------------------------------------------- real: specials
def test_special_rewards(catalog: Catalog, real_snapshot: InventorySnapshot):
    forma = _marks(catalog, real_snapshot, "__special_forma_blueprint")
    # 9 blueprints in Recipes, 1 of them is reserved by PendingRecipes.
    assert forma.owned is True and forma.owned_count == 8
    assert forma.owned_label == "Уже есть: 8 шт. (чертёж)"
    assert forma.in_foundry is True and forma.foundry_label == "В кузнице"
    assert forma.summary_lines == ["Уже есть: 8 шт. (чертёж)", "В кузнице"]
    assert forma.set_name is None and forma.set_total == 0 and forma.set_complete is False
    assert forma.set_label == "" and forma.mastered is False

    exilus = _marks(catalog, real_snapshot, "__special_exilus_weapon_adapter_blueprint")
    assert exilus.owned is False and exilus.owned_count == 0
    assert exilus.in_foundry is False and exilus.summary_lines == []

    kuva = _marks(catalog, real_snapshot, "__special_kuva")
    assert kuva.owned is True and kuva.owned_count == 1250
    assert kuva.owned_label == "Уже есть: 1250 шт."
    assert kuva.summary_lines == ["Уже есть: 1250 шт."]

    sliver = _marks(catalog, real_snapshot, "__special_riven_sliver")
    assert sliver.owned is True and sliver.owned_count == 463
    assert sliver.owned_label == "Уже есть: 463 шт."
    assert sliver.set_name is None


# --------------------------------------------------------------------------- real: Requiem mods (Upgrades + RawUpgrades)
def test_requiem_mods_owned_from_upgrades_and_raw_upgrades(catalog: Catalog, real_snapshot: InventorySnapshot):
    expected = {"lohk": 3, "khra": 2, "xata": 3, "jahu": 2, "vome": 2, "ris": 1, "fass": 1, "netra": 2}
    for slug, count in expected.items():
        m = _marks(catalog, real_snapshot, slug)
        assert m.owned is True, slug
        assert m.owned_count == count, slug
        assert m.owned_label == f"Уже есть: {count} шт.", slug
        assert m.summary_lines == [m.owned_label], slug
        assert m.set_name is None and m.in_foundry is False, slug


# --------------------------------------------------------------------------- real: relics (all refinement tiers)
def test_meso_y2_relic_marks_sum_all_tiers(catalog: Catalog, real_snapshot: InventorySnapshot):
    m = _marks(catalog, real_snapshot, MESO_Y2_RELIC_SLUG)
    assert m.owned is True
    assert m.owned_count == 22  # 21 Intact + 1 Radiant
    assert m.owned_label == "Уже есть: 22 шт."
    assert m.summary_lines == ["Уже есть: 22 шт."]
    assert m.set_name is None and m.in_foundry is False and m.mastered is False


def test_every_relic_item_sums_its_owned_tiers(catalog: Catalog, real_snapshot: InventorySnapshot):
    relic_items = catalog.db.query("SELECT id FROM items WHERE is_relic = 1") if hasattr(catalog.db, "query") else []
    assert relic_items, "expected relic items in the catalog"
    owned_any = 0
    zero_any = 0
    for row in relic_items:
        item = catalog.get_item(row["id"])
        uids = catalog.relic_uids_for_item(item)
        assert uids, item["slug"]
        expected = sum(real_snapshot.relic_counts.get(uid, 0) for uid in uids)
        m = compute_marks(item, real_snapshot, catalog)
        assert m.owned_count == expected, item["slug"]
        assert m.owned is (expected > 0), item["slug"]
        if expected > 0:
            owned_any += 1
            assert m.owned_label == f"Уже есть: {expected} шт."
        else:
            zero_any += 1
            assert m.owned_label == "" and m.summary_lines == []
    assert owned_any > 0 and zero_any > 0


# --------------------------------------------------------------------------- real: mastery / built sets
def test_mastered_reward_part(catalog: Catalog, real_snapshot: InventorySnapshot):
    m = _marks(catalog, real_snapshot, "orthos_prime_blade")
    assert m.mastered is True
    assert m.mastery_label == "Освоено (ранг 30/30)"
    assert m.owned is True and m.owned_count == 1
    assert m.set_complete is False
    assert "Ортос Прайм: Клинок ×2" in m.set_label  # qty_required > 1 is rendered with ×N
    assert "Освоено (ранг 30/30)" in m.summary_lines
    assert m.summary_lines[0] == "Уже есть: 1 шт."


def test_built_and_mastered_warframe_set(catalog: Catalog, real_snapshot: InventorySnapshot):
    m = _marks(catalog, real_snapshot, "trinity_prime_neuroptics_blueprint")
    assert m.owned is False and m.owned_count == 0
    assert m.mastered is True and m.mastery_label == "Освоено (ранг 30/30)"
    assert m.set_complete is True
    assert m.set_label == "Сет собран (предмет в инвентаре)"
    assert (m.set_have, m.set_total) == (4, 4)
    assert m.summary_lines == ["Освоено (ранг 30/30)", "Сет собран (предмет в инвентаре)"]


def test_not_mastered_reward(catalog: Catalog, real_snapshot: InventorySnapshot):
    m = _marks(catalog, real_snapshot, "gyre_prime_systems_blueprint")
    assert m.mastered is False and m.mastery_label == ""
    assert "Освоено" not in " ".join(m.summary_lines)


# --------------------------------------------------------------------------- real: aggregate
def test_aggregate_over_all_618_rewards_matches_research(catalog: Catalog, real_snapshot: InventorySnapshot):
    agg = aggregate_marks(real_snapshot, catalog)
    # reference audit (research/data/real_inventory_marks_output.txt) adjusted for
    # foundry reservations: pending blueprints with no spare copies are not owned.
    assert agg["owned"] == 66
    assert agg["in_foundry"] == 7
    assert agg["set_complete"] == 65
    assert agg["set_incomplete"] == 532
    assert agg["no_set"] == 13
    assert agg["set_almost"] == 8
    assert agg["mastered"] == 68
    assert agg["set_complete"] + agg["set_incomplete"] + agg["set_almost"] + agg["no_set"] == 618


def test_marks_invariants_over_all_rewards(catalog: Catalog, real_snapshot: InventorySnapshot):
    for item in catalog.all_rewards():
        m = compute_marks(item, real_snapshot, catalog)
        assert m.owned == (m.owned_count > 0), item["slug"]
        assert (m.owned_label != "") == m.owned, item["slug"]
        assert m.in_foundry == bool(m.foundry_label), item["slug"]
        assert m.in_foundry == (item["game_ref"] in real_snapshot.pending), item["slug"]
        if m.mastered:
            assert m.mastery_label == "Освоено (ранг 30/30)", item["slug"]
        else:
            assert m.mastery_label == "", item["slug"]
        if m.set_label:
            assert m.set_name is not None and m.set_total > 0, item["slug"]
            assert m.set_have <= m.set_total, item["slug"]
            if m.set_complete:
                assert m.set_label.startswith("Сет собран"), item["slug"]
        assert len(m.summary_lines) == len(set(m.summary_lines)), item["slug"]
        assert all(isinstance(line, str) and line.strip() for line in m.summary_lines), item["slug"]
        assert "None" not in " ".join(m.summary_lines), item["slug"]
        if m.set_name is None:
            assert m.set_total == 0 and m.set_complete is False and m.set_label == "", item["slug"]


# --------------------------------------------------------------------------- item resolution / robustness
def test_item_argument_forms_and_unknown_items(catalog: Catalog, real_snapshot: InventorySnapshot):
    by_slug = catalog.get_item_by_slug("gyre_prime_systems_blueprint")
    variants = [
        by_slug,
        by_slug["id"],
        by_slug["slug"],
        by_slug["game_ref"],
        {"id": by_slug["id"]},            # partial dict -> resolved via catalog
        {"id": by_slug["id"], "ru_name": ""},
    ]
    for variant in variants:
        m = compute_marks(variant, real_snapshot, catalog)
        assert m.owned_count == 2 and m.set_total == 4, variant

    # a caller-supplied mapping is not mutated
    partial = {"id": by_slug["id"]}
    compute_marks(partial, real_snapshot, catalog)
    assert partial == {"id": by_slug["id"]}

    for unknown in (None, "", "no-such-item", {"id": "no-such-id"}, {}):
        m = compute_marks(unknown, real_snapshot, catalog)
        assert isinstance(m, ItemMarks)
        assert m.owned is False and m.owned_count == 0 and m.summary_lines == []

    assert compute_marks(by_slug, None, catalog) == ItemMarks()
    assert compute_marks(by_slug, real_snapshot, None) == ItemMarks()


def test_special_item_by_id_works(catalog: Catalog, real_snapshot: InventorySnapshot):
    m = compute_marks("__special_forma_blueprint", real_snapshot, catalog)
    assert m.owned_count == 8 and m.in_foundry is True


# --------------------------------------------------------------------------- rank helpers
def test_rank_from_xp():
    assert rank_from_xp(0, 200) == 0 and rank_from_xp(0, 100) == 0
    assert rank_from_xp(-5, 100) == 0
    assert rank_from_xp(900_000, 200) == 30
    assert rank_from_xp(450_000, 100) == 30
    assert rank_from_xp(449_999, 100) == 29
    assert rank_from_xp(899_999, 200) == 29
    assert rank_from_xp(500, 100) == 1
    assert rank_from_xp(600_000, 200) == 24
    assert rank_from_xp(10_000_000, 100) == MAX_MASTERY_RANK  # capped
    assert MAX_MASTERY_RANK == 30
    assert "warframe" in WARFRAME_TAGS and "weapon" not in WARFRAME_TAGS


# --------------------------------------------------------------------------- synthetic snapshots
def test_synthetic_mastery_thresholds(catalog: Catalog):
    gyre = catalog.get_item_by_slug("gyre_prime_systems_blueprint")
    lex = catalog.get_item_by_slug("lex_prime_blueprint")

    warframe_xp = InventorySnapshot(mastery={GYRE_ROOT: 900_000})
    assert compute_marks(gyre, warframe_xp, catalog).mastered is True
    assert compute_marks(gyre, warframe_xp, catalog).mastery_label == "Освоено (ранг 30/30)"
    just_below = InventorySnapshot(mastery={GYRE_ROOT: 899_999})
    m = compute_marks(gyre, just_below, catalog)
    assert m.mastered is False and m.mastery_label == ""

    weapon_xp = InventorySnapshot(mastery={LEX_ROOT: 450_000})
    assert compute_marks(lex, weapon_xp, catalog).mastered is True
    weapon_low = InventorySnapshot(mastery={LEX_ROOT: 449_999})
    assert compute_marks(lex, weapon_low, catalog).mastered is False

    # a warframe needs 900k: 450k is only rank 21, not mastered
    half = InventorySnapshot(mastery={GYRE_ROOT: 450_000})
    assert compute_marks(gyre, half, catalog).mastered is False


def test_synthetic_built_set_completes_without_blueprints(catalog: Catalog):
    gyre = catalog.get_item_by_slug("gyre_prime_systems_blueprint")
    built = InventorySnapshot(equipment={GYRE_ROOT: 1})
    m = compute_marks(gyre, built, catalog)
    assert m.owned is False and m.owned_count == 0
    assert m.set_complete is True
    assert (m.set_have, m.set_total) == (4, 4)
    assert m.set_label == "Сет собран (предмет в инвентаре)"
    assert m.summary_lines == ["Сет собран (предмет в инвентаре)"]

    built_mastered = InventorySnapshot(equipment={GYRE_ROOT: 1}, mastery={GYRE_ROOT: 900_000})
    m2 = compute_marks(gyre, built_mastered, catalog)
    assert m2.mastered is True and m2.set_complete is True
    assert m2.summary_lines == ["Освоено (ранг 30/30)", "Сет собран (предмет в инвентаре)"]


def test_synthetic_partial_set_missing_and_pending(catalog: Catalog):
    gyre = catalog.get_item_by_slug("gyre_prime_systems_blueprint")
    pending_only = InventorySnapshot(pending={"/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeBlueprint": 111})
    m = compute_marks(gyre, pending_only, catalog)
    assert m.set_complete is False
    assert (m.set_have, m.set_total) == (0, 4)
    assert m.set_label == (
        "Не хватает для сета (3 из 4): Джайра Прайм: Каркас (Чертеж), "
        "Джайра Прайм: Нейрооптика (Чертеж), Джайра Прайм: Система (Чертеж)"
    )
    # set-level pending is reported as an extra line; the item itself is not in the foundry
    assert m.in_foundry is False and m.foundry_label == ""
    assert m.summary_lines[-1] == "В кузнице: Джайра Прайм (Чертеж)"
    assert len(m.summary_lines) == 2

    # 3 parts pending/owned, nothing missing -> "almost ready"
    # (game refs of blueprint parts use internal names, e.g. GyrePrimeHelmetBlueprint = Neuroptics)
    gyre_parts = {p["slug"]: p for p in catalog.set_parts("gyre_prime_set", include_root=False)}
    almost = InventorySnapshot(
        stacks={gyre_parts["gyre_prime_systems_blueprint"]["game_ref"]: 1},
        pending={
            gyre_parts["gyre_prime_blueprint"]["game_ref"]: 111,
            gyre_parts["gyre_prime_chassis_blueprint"]["game_ref"]: 112,
            gyre_parts["gyre_prime_neuroptics_blueprint"]["game_ref"]: 113,
        },
    )
    m2 = compute_marks(gyre, almost, catalog)
    assert m2.owned is True and m2.owned_count == 1
    assert m2.set_complete is False
    assert (m2.set_have, m2.set_total) == (1, 4)
    assert m2.set_label.startswith("Сет почти собран; в кузнице: ")
    assert "Джайра Прайм (Чертеж)" in m2.set_label
    assert m2.summary_lines[0] == "Уже есть: 1 шт. (чертёж)"
    assert m2.summary_lines[1] == m2.set_label
    assert len(m2.summary_lines) == 2


def test_synthetic_qty_required_set(catalog: Catalog):
    parts = catalog.set_parts("orthos_prime_set", include_root=False)
    assert [p["qty_required"] for p in parts if p["slug"] == "orthos_prime_blade"] == [2]
    blade = catalog.get_item_by_slug("orthos_prime_blade")

    full_stacks = {p["game_ref"]: int(p["qty_required"]) for p in parts}
    ready = InventorySnapshot(stacks=full_stacks)
    m = compute_marks(blade, ready, catalog)
    assert m.owned is True and m.owned_count == 2
    assert m.set_complete is True and m.set_label == "Сет собран: можно крафтить"

    short = dict(full_stacks)
    blade_part = next(p for p in parts if p["slug"] == "orthos_prime_blade")
    short[blade_part["game_ref"]] = 1
    m2 = compute_marks(blade, InventorySnapshot(stacks=short), catalog)
    assert m2.owned is True and m2.owned_count == 1
    assert m2.set_complete is False
    assert m2.set_label.startswith("Не хватает для сета (1 из ")
    assert "Ортос Прайм: Клинок ×2" in m2.set_label


def test_empty_snapshot_yields_only_set_information(catalog: Catalog, real_payload):
    gyre = catalog.get_item_by_slug("gyre_prime_systems_blueprint")
    m = compute_marks(gyre, InventorySnapshot(), catalog)
    assert m.owned is False and m.in_foundry is False and m.mastered is False
    assert m.set_name == "Джайра Прайм: Комплект" and m.set_total == 4 and m.set_have == 0
    assert m.set_complete is False
    assert m.set_label.startswith("Не хватает для сета (4 из 4): ")
    assert m.summary_lines == [m.set_label]


def test_aggregate_marks_on_empty_snapshot(catalog: Catalog):
    agg = aggregate_marks(InventorySnapshot(), catalog)
    assert agg == {
        "owned": 0,
        "in_foundry": 0,
        "set_complete": 0,
        "set_incomplete": 605,  # every set is missing all of its parts
        "set_almost": 0,
        "no_set": 13,
        "mastered": 0,
    }
    assert aggregate_marks(None, catalog)["owned"] == 0
    assert aggregate_marks(InventorySnapshot(), None)["owned"] == 0


def test_compute_marks_is_deterministic_and_does_not_mutate_snapshot(catalog: Catalog, real_snapshot: InventorySnapshot):
    before = snapshot_fingerprint(real_snapshot)
    a = compute_marks("gyre_prime_systems_blueprint", real_snapshot, catalog)
    b = compute_marks("gyre_prime_systems_blueprint", real_snapshot, catalog)
    assert a == b
    assert snapshot_fingerprint(real_snapshot) == before
