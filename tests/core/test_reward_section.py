"""Reward section helper vs the shipped catalog's relic reward tables."""
from __future__ import annotations

from havvframe.inventory.normalizer import is_upgrade_ref


def test_upgrade_ref_normalizes_storeitems_and_slashes():
    assert is_upgrade_ref("/Lotus/Upgrades/Mods/Immortal/ImmortalOneMod") is True
    assert is_upgrade_ref("/Lotus/StoreItems/Upgrades/Mods/Immortal/ImmortalOneMod") is True
    assert is_upgrade_ref("\\Lotus\\Upgrades\\Mods\\Immortal\\ImmortalOneMod") is True
    assert is_upgrade_ref("/Lotus/Types/Items/MiscItems/Kuva") is False
    assert is_upgrade_ref("/Lotus/Types/Recipes/Components/FormaBlueprint") is False
    assert is_upgrade_ref("") is False
    assert is_upgrade_ref(None) is False


def test_catalog_mod_metadata_marks_nonupgrades_tree_ref_as_upgrade():
    # Mods are stored in Upgrades even when their historical ref is outside /Lotus/Upgrades/.
    assert is_upgrade_ref("/Lotus/Powersuits/Loki/DisarmAugmentCard",
                          {"category": "mod", "tags": ["augment", "mod"]}) is True
    assert is_upgrade_ref("/Lotus/Powersuits/Loki/DisarmAugmentCard",
                          {"category": "other", "tags": ["mod"]}) is True
    assert is_upgrade_ref("/Lotus/Types/Items/MiscItems/Kuva",
                          {"category": "other", "tags": []}) is False


def test_all_relic_reward_refs_classify_like_the_catalog(catalog_db):
    rows = catalog_db.query(
        "SELECT DISTINCT rr.game_ref AS ref, i.category AS category "
        "FROM relic_rewards rr JOIN items i ON i.id = rr.item_id"
    )
    assert rows
    refs = {str(r["ref"]) for r in rows if r.get("ref")}
    assert refs
    categories = {str(r["category"]) for r in rows}
    # No relic reward is equipment (Suits/LongGuns/...): normalization yields
    # stacks (prime parts/blueprints, Forma blueprints, resources) or upgrades.
    assert categories == {"prime_part", "prime_blueprint", "blueprint", "other", "mod"}
    upgrade_refs = {str(r["ref"]) for r in rows if is_upgrade_ref(r["ref"])}
    assert upgrade_refs, "Requiem /Lotus/Upgrades mods must be upgrades"
    assert all(ref.startswith("/Lotus/Upgrades/") for ref in upgrade_refs)
    # Every upgrade-classified relic reward is a catalog 'mod' (the 8 Requiem mods);
    # every other reward ref is a stack.
    assert all(
        str(r["category"]) == "mod" for r in rows if str(r["ref"]) in upgrade_refs
    )
    assert all(
        str(r["category"]) != "mod" for r in rows if str(r["ref"]) not in upgrade_refs
    )
    assert len(upgrade_refs) == 8
