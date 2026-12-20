"""Tests for havvframe.core.catalog.Catalog on the shipped catalog copy."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from havvframe.core.catalog import (
    Catalog,
    CatalogError,
    game_ref_basename,
    normalize_game_ref,
)
from havvframe.core.db import Database

MESO_Y2_INTACT_UID = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"
MESO_Y2_UIDS = (
    "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBSilver",
    "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBGold",
    "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze",
    "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBPlatinum",
)
MESO_Y2_SLUGS = {
    "gyre_prime_systems_blueprint",
    "lex_prime_blueprint",
    "bronco_prime_receiver",
    "daikyu_prime_upper_limb",
    "styanax_prime_chassis_blueprint",
    "yareli_prime_neuroptics_blueprint",
}
SPECIAL_IDS = {
    "__special_forma_blueprint",
    "__special_exilus_weapon_adapter_blueprint",
    "__special_kuva",
    "__special_riven_sliver",
}
GYRE_SET_SLUG = "gyre_prime_set"
GYRE_SET_ID = "6939aa405d9ebda239125d25"
GYRE_SYSTEMS_BP_REF = "/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"
GYRE_SYSTEMS_BP_REF_STORE = "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"


# --------------------------------------------------------------------------- ref normalisation
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (GYRE_SYSTEMS_BP_REF, GYRE_SYSTEMS_BP_REF),
        (GYRE_SYSTEMS_BP_REF_STORE, GYRE_SYSTEMS_BP_REF),
        ("  " + GYRE_SYSTEMS_BP_REF + "/  ", GYRE_SYSTEMS_BP_REF),
        (r"\Lotus\Types\Recipes\WarframeRecipes\GyrePrimeSystemsBlueprint", GYRE_SYSTEMS_BP_REF),
        (GYRE_SYSTEMS_BP_REF + "?x=1#frag", GYRE_SYSTEMS_BP_REF),
        ('"' + GYRE_SYSTEMS_BP_REF + '"', GYRE_SYSTEMS_BP_REF),
        ("//Lotus//Types//Recipes//Components//FormaBlueprint", "/Lotus/Types/Recipes/Components/FormaBlueprint"),
        ("GyrePrimeSystemsBlueprint", "GyrePrimeSystemsBlueprint"),
        ("", ""),
        ("   ", ""),
        (None, ""),
        (123, ""),
    ],
)
def test_normalize_game_ref(raw, expected):
    assert normalize_game_ref(raw) == expected


def test_game_ref_basename():
    assert game_ref_basename(GYRE_SYSTEMS_BP_REF) == "GyrePrimeSystemsBlueprint"
    assert game_ref_basename(GYRE_SYSTEMS_BP_REF_STORE) == "GyrePrimeSystemsBlueprint"
    assert game_ref_basename("GyrePrimeSystemsBlueprint") == "GyrePrimeSystemsBlueprint"
    assert game_ref_basename("") == ""
    assert game_ref_basename(None) == ""


# --------------------------------------------------------------------------- items
def test_get_item_and_get_item_by_slug(catalog: Catalog):
    gyre = catalog.get_item_by_slug("gyre_prime_systems_blueprint")
    assert gyre is not None
    assert gyre["slug"] == "gyre_prime_systems_blueprint"
    assert gyre["ru_name"] == "Джайра Прайм: Система (Чертеж)"
    assert gyre["is_blueprint"] == 1 and gyre["is_reward"] == 1
    assert "blueprint" in gyre["tags"] and "warframe" in gyre["tags"]
    assert gyre["in_market"] is True

    assert catalog.get_item(gyre["id"]) == gyre
    assert catalog.get_item("nope") is None
    assert catalog.get_item("") is None and catalog.get_item(None) is None and catalog.get_item(42) is None
    assert catalog.get_item_by_slug("nope") is None
    assert catalog.get_item_by_slug("") is None and catalog.get_item_by_slug(None) is None

    # returned dicts are copies: mutating them must not poison the cache
    gyre["ru_name"] = "mutated"
    gyre["tags"].append("mutated")
    again = catalog.get_item_by_slug("gyre_prime_systems_blueprint")
    assert again["ru_name"] == "Джайра Прайм: Система (Чертеж)"
    assert "mutated" not in again["tags"]


def test_special_items_have_no_slug_but_are_findable_by_id(catalog: Catalog):
    forma = catalog.get_item("__special_forma_blueprint")
    assert forma is not None
    assert forma["ru_name"] == "Чертёж: Форма"
    assert forma["slug"] is None and forma["in_market"] is False
    assert forma["is_blueprint"] == 1 and forma["is_reward"] == 1
    assert catalog.get_item_by_slug("__special_forma_blueprint") is None
    assert catalog.get_item("__special_kuva")["ru_name"] == "Кува"
    assert catalog.get_item("__special_riven_sliver")["ru_name"] == "Осколок разлома"


def test_all_rewards_are_618_reward_items(catalog: Catalog):
    rewards = catalog.all_rewards()
    assert len(rewards) == 618
    assert len({item["id"] for item in rewards}) == 618
    assert all(item["is_reward"] == 1 for item in rewards)
    assert all(isinstance(item["tags"], list) for item in rewards)
    by_slug = {item["slug"] for item in rewards if item["slug"]}
    assert len(by_slug) == 614
    assert {item["id"] for item in rewards if item["slug"] is None} == SPECIAL_IDS
    assert MESO_Y2_SLUGS <= by_slug

    # returned list/items are copies - mutating them does not affect the cache
    rewards[0]["ru_name"] = "mutated"
    assert catalog.all_rewards()[0]["ru_name"] != "mutated"


# --------------------------------------------------------------------------- game ref lookup
@pytest.mark.parametrize(
    "ref",
    [
        GYRE_SYSTEMS_BP_REF,
        GYRE_SYSTEMS_BP_REF_STORE,
        "GyrePrimeSystemsBlueprint",
        "  " + GYRE_SYSTEMS_BP_REF + "  ",
        "gyreprimesystemsblueprint",
    ],
)
def test_find_item_by_game_ref_normalizes_storeitems_basename_and_case(catalog: Catalog, ref: str):
    item = catalog.find_item_by_game_ref(ref)
    assert item is not None
    assert item["slug"] == "gyre_prime_systems_blueprint"


def test_find_item_by_game_ref_prefers_non_set_for_shared_game_ref(catalog: Catalog):
    shared_ref = "/Lotus/Types/Sentinels/SentinelPowersuits/PrismaShadePowerSuit"
    all_matches = catalog.find_items_by_game_ref(shared_ref)
    assert [item["slug"] for item in all_matches] == ["prisma_shade", "prisma_shade_set"]
    assert all_matches[0]["is_set"] == 0 and all_matches[1]["is_set"] == 1
    assert catalog.find_item_by_game_ref(shared_ref)["slug"] == "prisma_shade"
    assert catalog.find_item_by_game_ref("/Lotus/StoreItems" + shared_ref)["slug"] == "prisma_shade"


def test_find_item_by_game_ref_unknown_and_invalid_inputs(catalog: Catalog):
    for ref in ("/Lotus/Types/DoesNotExist/Thing", "TotallyUnknownThing", "", "   ", None, 123, [], {}):
        assert catalog.find_item_by_game_ref(ref) is None
        assert catalog.find_items_by_game_ref(ref) == []


def test_knows_ref(catalog: Catalog):
    assert catalog.knows_ref(GYRE_SYSTEMS_BP_REF)
    assert catalog.knows_ref(GYRE_SYSTEMS_BP_REF_STORE)
    assert catalog.knows_ref("GyrePrimeSystemsBlueprint")
    assert catalog.knows_ref("/Lotus/Powersuits/Gyre/GyrePrime")            # set root
    assert catalog.knows_ref(MESO_Y2_INTACT_UID)                            # relic uid
    assert catalog.knows_ref("/Lotus/Types/Recipes/WarframeRecipes/ChromaPrimeChassisComponent")  # recipe product
    assert catalog.knows_ref("/Lotus/Types/Recipes/WarframeRecipes/ChromaPrimeChassisBlueprint")  # recipe blueprint
    assert not catalog.knows_ref("/Lotus/Types/Items/MiscItems/SomeUnknownResource")
    assert not catalog.knows_ref("")
    assert not catalog.knows_ref(None)


# --------------------------------------------------------------------------- relics
def test_relic_uids_and_relic_by_uid(catalog: Catalog):
    uids = catalog.relic_uids()
    assert len(uids) == 3361
    assert MESO_Y2_INTACT_UID in uids
    uids.clear()  # returned copy: must not affect the catalog
    assert len(catalog.relic_uids()) == 3361

    relic = catalog.relic_by_uid(MESO_Y2_INTACT_UID)
    assert relic is not None
    assert relic["name"] == "Meso Y2 Intact"
    assert relic["base_name"] == "Meso Y2"
    assert relic["era"] == "Meso" and relic["code"] == "Y2" and relic["tier"] == "Intact"
    assert relic["market_slug"] == "meso_y2_relic"
    # /StoreItems spelling, basename and full uid all resolve
    assert catalog.relic_by_uid("/Lotus/StoreItems" + MESO_Y2_INTACT_UID)["uid"] == MESO_Y2_INTACT_UID
    assert catalog.relic_by_uid("T2VoidProjectionStyanaxPrimeBBronze")["uid"] == MESO_Y2_INTACT_UID
    assert catalog.relic_by_uid("nope") is None
    assert catalog.relic_by_uid("") is None and catalog.relic_by_uid(None) is None


def test_reward_pool_for_meso_y2_is_six_items(catalog: Catalog):
    pool = catalog.reward_pool([MESO_Y2_INTACT_UID])
    assert len(pool) == 6
    assert {item["slug"] for item in pool} == MESO_Y2_SLUGS
    assert all(item["is_reward"] == 1 for item in pool)
    assert all(isinstance(item["tags"], list) for item in pool)
    # drop info is attached and sorted by chance descending
    chances = [item["chance"] for item in pool]
    assert all(isinstance(chance, float) for chance in chances)
    assert chances == sorted(chances, reverse=True)
    assert all(item["rarity"] in ("Common", "Uncommon", "Rare") for item in pool)

    # all refinement tiers of the relic give the same 6 rewards
    assert {item["slug"] for item in catalog.reward_pool(MESO_Y2_UIDS)} == MESO_Y2_SLUGS
    # base name, dict row, single string and a generator are accepted too
    assert {item["slug"] for item in catalog.reward_pool("Meso Y2")} == MESO_Y2_SLUGS
    assert {item["slug"] for item in catalog.reward_pool([catalog.relic_by_uid(MESO_Y2_INTACT_UID)])} == MESO_Y2_SLUGS
    assert {item["slug"] for item in catalog.reward_pool(MESO_Y2_INTACT_UID)} == MESO_Y2_SLUGS
    assert {item["slug"] for item in catalog.reward_pool(u for u in [MESO_Y2_INTACT_UID])} == MESO_Y2_SLUGS

    # returned items are copies (cache safe)
    pool[0]["ru_name"] = "mutated"
    assert catalog.reward_pool([MESO_Y2_INTACT_UID])[0]["ru_name"] != "mutated"


def test_reward_pool_default_and_fallbacks(catalog: Catalog):
    expected_ids = {item["id"] for item in catalog.all_rewards()}
    assert {item["id"] for item in catalog.reward_pool()} == expected_ids
    assert {item["id"] for item in catalog.reward_pool(None)} == expected_ids
    assert {item["id"] for item in catalog.reward_pool([])} == expected_ids
    assert {item["id"] for item in catalog.reward_pool(["not-a-relic-uid"])} == expected_ids
    assert {item["id"] for item in catalog.reward_pool("nope")} == expected_ids

    # two relics -> union of their drop tables (no duplicates)
    other_uid = "/Lotus/Types/Game/Projections/T4VoidProjectionKullervoPrimeCBronze"
    other = catalog.reward_pool([other_uid])
    assert other and {i["slug"] for i in other} != MESO_Y2_SLUGS
    union = catalog.reward_pool([MESO_Y2_INTACT_UID, other_uid])
    union_slugs = {i["slug"] for i in union}
    assert MESO_Y2_SLUGS <= union_slugs
    assert {i["slug"] for i in other} <= union_slugs
    assert len(union_slugs) == len(union)  # deduplicated by item


def test_relic_uids_for_item(catalog: Catalog):
    meso = catalog.get_item_by_slug("meso_y2_relic")
    assert meso is not None and meso["is_relic"] == 1
    uids = catalog.relic_uids_for_item(meso)
    assert len(uids) == 4 and set(uids) == set(MESO_Y2_UIDS)
    assert catalog.relic_uids_for_item(catalog.get_item_by_slug("gyre_prime_systems_blueprint")) == []


# --------------------------------------------------------------------------- sets
def test_get_set_and_set_parts(catalog: Catalog):
    by_slug = catalog.get_set(GYRE_SET_SLUG)
    by_id = catalog.get_set(GYRE_SET_ID)
    assert by_slug is not None and by_id is not None
    assert by_slug["id"] == GYRE_SET_ID and by_id["slug"] == GYRE_SET_SLUG
    assert by_slug["ru_name"] == "Джайра Прайм: Комплект"
    assert by_slug["game_ref"] == "/Lotus/Powersuits/Gyre/GyrePrime"
    assert by_slug["parts_total"] == 4
    assert catalog.get_set("nope") is None and catalog.get_set("") is None and catalog.get_set(None) is None

    parts = catalog.set_parts(GYRE_SET_SLUG)
    assert len(parts) == 5  # root + 4 parts
    assert parts[0]["is_root"] == 1 and parts[0]["slug"] == GYRE_SET_SLUG
    non_root = parts[1:]
    assert all(p["is_root"] == 0 for p in non_root)
    assert len(non_root) == by_slug["parts_total"] == 4
    assert {p["slug"] for p in non_root} == {
        "gyre_prime_blueprint",
        "gyre_prime_chassis_blueprint",
        "gyre_prime_neuroptics_blueprint",
        "gyre_prime_systems_blueprint",
    }
    assert all(p["qty_required"] >= 1 and isinstance(p["qty_required"], int) for p in parts)
    assert all(p["set_id"] == GYRE_SET_ID for p in parts)
    assert catalog.set_parts(GYRE_SET_ID) == parts
    assert catalog.set_parts(GYRE_SET_SLUG, include_root=False) == non_root
    assert catalog.set_parts("nope") == [] and catalog.set_parts("") == [] and catalog.set_parts(None) == []

    # a weapon set where a part has qty_required > 1 (Orthos Prime: 2 blades)
    orthos_parts = {p["slug"]: p for p in catalog.set_parts("orthos_prime_set", include_root=False)}
    assert orthos_parts["orthos_prime_blade"]["qty_required"] == 2
    assert orthos_parts["orthos_prime_handle"]["qty_required"] == 1


# --------------------------------------------------------------------------- recipes
def test_recipe_product_and_item_for_product(catalog: Catalog):
    bp_ref = "/Lotus/Types/Recipes/WarframeRecipes/ChromaPrimeChassisBlueprint"
    product_ref = "/Lotus/Types/Recipes/WarframeRecipes/ChromaPrimeChassisComponent"
    row = catalog.recipe_product(bp_ref)
    assert row is not None
    assert row["blueprint_game_ref"] == bp_ref
    assert row["product_game_ref"] == product_ref
    assert row["method"] == "export-plus"
    # /StoreItems spelling, basename and blueprint item id resolve to the same row
    assert catalog.recipe_product("/Lotus/StoreItems" + bp_ref) == row
    assert catalog.recipe_product("ChromaPrimeChassisBlueprint") == row
    assert catalog.recipe_product(row["blueprint_item_id"]) == row
    assert catalog.recipe_product("/Lotus/Types/Recipes/DoesNotExist") is None
    assert catalog.recipe_product("") is None and catalog.recipe_product(None) is None

    item = catalog.item_for_product(product_ref)
    assert item is not None
    assert item["slug"] == "chroma_prime_chassis_blueprint"
    assert item["id"] == row["blueprint_item_id"]
    assert catalog.item_for_product("/Lotus/StoreItems" + product_ref)["slug"] == "chroma_prime_chassis_blueprint"
    assert catalog.item_for_product("ChromaPrimeChassisComponent")["slug"] == "chroma_prime_chassis_blueprint"
    assert catalog.item_for_product("/Lotus/Types/Nope") is None
    assert catalog.item_for_product("") is None and catalog.item_for_product(None) is None

    # main blueprint -> built warframe root
    main_bp = catalog.item_for_product("/Lotus/Powersuits/Dragon/ChromaPrime")
    assert main_bp is not None and main_bp["slug"] == "chroma_prime_blueprint"

    # special rewards have recipe rows too (Forma BP -> built Forma)
    forma_row = catalog.recipe_product("/Lotus/Types/Recipes/Components/FormaBlueprint")
    assert forma_row is not None
    assert forma_row["product_game_ref"] == "/Lotus/Types/Items/MiscItems/Forma"

    assert {i["slug"] for i in catalog.items_for_product(product_ref)} == {"chroma_prime_chassis_blueprint"}
    assert catalog.items_for_product("/Lotus/Types/Nope") == []


# --------------------------------------------------------------------------- alternate db handles
def test_catalog_accepts_raw_sqlite_connection(catalog_path: Path, tmp_path: Path):
    copy_path = tmp_path / "catalog.sqlite"
    copy_path.write_bytes(catalog_path.read_bytes())
    conn = sqlite3.connect(copy_path)
    try:
        cat = Catalog(conn)
        assert cat.get_item_by_slug("gyre_prime_systems_blueprint")["ru_name"] == "Джайра Прайм: Система (Чертеж)"
        assert len(cat.reward_pool([MESO_Y2_INTACT_UID])) == 6
        assert cat.find_item_by_game_ref(GYRE_SYSTEMS_BP_REF_STORE)["slug"] == "gyre_prime_systems_blueprint"
    finally:
        conn.close()


def test_catalog_rejects_wrong_db_without_catalog(tmp_path: Path):
    db = Database(tmp_path / "empty.sqlite", catalog_path=tmp_path / "missing.sqlite")
    try:
        cat = Catalog(db)
        with pytest.raises(CatalogError):
            cat.all_rewards()
        with pytest.raises(CatalogError):
            cat.get_item("whatever")
        with pytest.raises(CatalogError):
            cat.reward_pool()
    finally:
        db.close()
    with pytest.raises(TypeError):
        Catalog(object())
