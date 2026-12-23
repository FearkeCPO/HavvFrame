"""Per-order foundry rows and per-instance equipment in InventorySnapshot."""
from __future__ import annotations

from havvframe.core.models import EquipmentInstance, InventorySnapshot, PendingOrder
from havvframe.inventory.normalizer import (
    is_equipment_ref,
    iter_equipment_instances,
    iter_pending_orders,
    normalize_payload,
    parse_completion_ms,
    recipe_product_section,
)

from .conftest import FIXED_NOW

BP_A = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeBlueprint"
BP_B = "/Lotus/Types/Recipes/Weapons/TestGunBlueprint"
SUIT = "/Lotus/Powersuits/Volt/VoltPrime"
GUN = "/Lotus/Weapons/Tenno/Rifle/TestRifle"


def _norm(raw):
    snapshot, _raw = normalize_payload(raw, "test", now=FIXED_NOW)
    return snapshot


# --------------------------------------------------------------------------- snapshot defaults / empty
def test_snapshot_detail_fields_default_to_legacy_none():
    snap = InventorySnapshot()
    assert snap.pending_orders is None
    assert snap.equipment_instances is None


def test_normalized_empty_payload_sets_actual_empty_tuples():
    snap = _norm({"PendingRecipes": [], "Suits": [], "LongGuns": []})
    assert snap.pending_orders == ()
    assert snap.equipment_instances == ()
    assert snap.pending == {} and snap.pending_counts == {} and snap.equipment == {}


# --------------------------------------------------------------------------- pending orders
def test_pending_orders_preserve_real_item_id_and_completion_variants():
    first = parse_completion_ms({"$date": {"$numberLong": "1700000000500"}})
    second = parse_completion_ms("2026-12-20T03:15:39.123Z")
    raw = {
        "PendingRecipes": [
            {
                "ItemType": BP_A,
                "ItemId": {"$oid": "job-1"},
                "CompletionDate": {"$date": {"$numberLong": "1700000000500"}},
            },
            {
                "ItemType": BP_A,
                "ItemId": "job-2",
                "CompletionDate": "2026-12-20T03:15:39.123Z",
            },
            {"ItemType": BP_B, "ItemId": {"$oid": "job-3"}},
            {"ItemType": BP_B, "ItemId": {"$oid": "job-4"}, "CompletionDate": 42},
        ]
    }
    snap = _norm(raw)
    expected = tuple(
        sorted(
            [
                PendingOrder(BP_A, "job-1", first, "job-1", True),
                PendingOrder(BP_A, "job-2", second, "job-2", True),
                PendingOrder(BP_B, "job-3", 0, "job-3", True),
                PendingOrder(BP_B, "job-4", 42, "job-4", True),
            ],
            key=lambda order: (order.blueprint_ref, order.job_id),
        )
    )
    assert snap.pending_orders == expected
    assert tuple(iter_pending_orders(raw)) == expected
    # The aggregate contract is untouched: one completion per blueprint (last row
    # wins) and the multiplicity counts every row.
    assert snap.pending == {BP_A: second, BP_B: 42}
    assert snap.pending_counts == {BP_A: 2, BP_B: 2}


def test_pending_orders_missing_item_id_get_deterministic_distinct_ids():
    raw = {
        "PendingRecipes": [
            {"ItemType": BP_A, "CompletionDate": 100},
            {"ItemType": BP_B, "CompletionDate": 200},
            {"ItemType": BP_A, "CompletionDate": 300},
        ]
    }
    snap = _norm(raw)
    orders = {(order.blueprint_ref, order.job_id): order for order in snap.pending_orders}
    assert set(orders) == {
        (BP_A, f"row:{BP_A}:0"),
        (BP_A, f"row:{BP_A}:1"),
        (BP_B, f"row:{BP_B}:0"),
    }
    assert all(order.item_id_known is False and order.item_id == "" for order in orders.values())
    assert orders[(BP_A, f"row:{BP_A}:0")].completion_ms == 100
    assert orders[(BP_A, f"row:{BP_A}:1")].completion_ms == 300
    assert _norm(raw).pending_orders == snap.pending_orders  # deterministic
    assert snap.pending_counts == {BP_A: 2, BP_B: 1}
    assert snap.pending == {BP_A: 300, BP_B: 200}


def test_pending_orders_duplicate_item_ids_never_collide():
    raw = {
        "PendingRecipes": [
            {"ItemType": BP_A, "ItemId": "same", "CompletionDate": 1},
            {"ItemType": BP_A, "ItemId": "same", "CompletionDate": 2},
            {"ItemType": BP_B, "ItemId": "same", "CompletionDate": 3},
        ]
    }
    snap = _norm(raw)
    assert len(snap.pending_orders) == 3
    assert len({order.job_id for order in snap.pending_orders}) == 3
    assert {order.job_id for order in snap.pending_orders} == {"same", "same#1", "same#2"}
    assert all(order.item_id == "same" and order.item_id_known is True for order in snap.pending_orders)
    assert snap.pending_counts == {BP_A: 2, BP_B: 1}
    assert _norm(raw).pending_orders == snap.pending_orders


def test_pending_orders_synthetic_id_does_not_collide_with_real_item_id():
    raw = {
        "PendingRecipes": [
            {"ItemType": BP_A, "ItemId": f"row:{BP_A}:0"},
            {"ItemType": BP_A},
        ]
    }
    snap = _norm(raw)
    by_id = {order.job_id: order for order in snap.pending_orders}
    assert set(by_id) == {f"row:{BP_A}:0", f"row:{BP_A}:0#1"}
    assert by_id[f"row:{BP_A}:0"].item_id_known is True
    assert by_id[f"row:{BP_A}:0"].item_id == f"row:{BP_A}:0"
    assert by_id[f"row:{BP_A}:0#1"].item_id_known is False
    assert by_id[f"row:{BP_A}:0#1"].item_id == ""


def test_pending_orders_invalid_completion_becomes_unknown_zero():
    raw = {
        "PendingRecipes": [
            {"ItemType": BP_A, "ItemId": "j1", "CompletionDate": -5},
            {"ItemType": BP_A, "ItemId": "j2", "CompletionDate": "not-a-date"},
            {"ItemType": BP_A, "ItemId": "j3", "CompletionDate": None},
            {"ItemType": BP_A, "ItemId": "j4", "CompletionDate": True},
        ]
    }
    snap = _norm(raw)
    assert [order.completion_ms for order in snap.pending_orders] == [0, 0, 0, 0]
    assert snap.pending_counts == {BP_A: 4}
    # detail rows never carry an invalid/negative completion
    assert all(0 <= order.completion_ms <= 2**63 - 1 for order in snap.pending_orders)


# --------------------------------------------------------------------------- equipment instances
def test_equipment_instances_all_sections_xp_and_aggregate_unchanged():
    raw = {
        "Suits": [
            {"ItemType": SUIT, "ItemId": {"$oid": "frame-a"}, "XP": 900},
            {"ItemType": SUIT, "ItemId": {"$oid": "frame-b"}, "XP": 0},
            {"ItemType": SUIT},  # missing ItemId -> "__row"
            {"ItemType": SUIT},  # missing duplicate -> "__row#1"
        ],
        "LongGuns": [
            {"ItemType": GUN, "ItemId": {"$oid": "gun-a"}, "XP": 450},
            {"ItemType": GUN, "ItemId": {"$oid": "gun-a"}, "XP": 550},
        ],
    }
    snap = _norm(raw)
    instances = snap.equipment_instances
    assert set(instances) == {
        EquipmentInstance(GUN, "gun-a", "LongGuns", 450),
        EquipmentInstance(GUN, "gun-a#1", "LongGuns", 550),
        EquipmentInstance(SUIT, "__row", "Suits", 0),
        EquipmentInstance(SUIT, "__row#1", "Suits", 0),
        EquipmentInstance(SUIT, "frame-a", "Suits", 900),
        EquipmentInstance(SUIT, "frame-b", "Suits", 0),
    }
    assert instances == tuple(sorted(instances, key=lambda item: (item.game_ref, item.instance_id)))
    assert tuple(iter_equipment_instances(raw)) == instances
    assert len({(item.game_ref, item.instance_id) for item in instances}) == len(instances)
    # aggregate contract unchanged: one count per built game ref
    assert snap.equipment == {SUIT: 4, GUN: 2}
    assert _norm(raw).equipment_instances == instances


def test_equipment_instances_negative_or_junk_xp_stays_a_counted_zero():
    raw = {
        "Suits": [
            {"ItemType": SUIT, "ItemId": "a", "XP": -7},
            {"ItemType": SUIT, "ItemId": "b", "XP": "junk"},
        ]
    }
    snap = _norm(raw)
    assert snap.equipment == {SUIT: 2}
    assert {item.instance_id for item in snap.equipment_instances} == {"a", "b"}
    assert all(item.xp == 0 for item in snap.equipment_instances)


def test_recipe_product_section_matches_the_snapshot_equipment_trees():
    # warframe / weapon / sentinel / pet / archwing => equip
    assert recipe_product_section("/Lotus/Powersuits/Volt/VoltPrime") == "equip"
    assert recipe_product_section("/Lotus/Powersuits/Archwing/StandardJetPack/StandardJetPack") == "equip"
    assert recipe_product_section("/Lotus/Powersuits/EntratiMech/NechroTech") == "equip"
    assert recipe_product_section("/Lotus/Weapons/Tenno/LongGuns/PrimeAcceltra/PrimeAcceltraWeapon") == "equip"
    assert recipe_product_section("/Lotus/Weapons/Grineer/Melee/GrnQueenSceptre/GrnQueenSceptreWeapon") == "equip"
    assert recipe_product_section("/Lotus/Types/Sentinels/SentinelPowersuits/PrimeHeliosPowerSuit") == "equip"
    assert recipe_product_section("/Lotus/Types/Friendly/Pets/ZanukaPets/ZanukaPetAPowerSuit") == "equip"
    assert recipe_product_section("/Lotus/Types/Items/Ships/BlueSkyShip") == "equip"
    assert recipe_product_section("/Lotus/Types/Vehicles/Motorcycle/MotorcyclePowerSuit") == "equip"
    # upgrades and stack products
    assert recipe_product_section("/Lotus/Upgrades/Mods/Test/CraftedMod") == "upgrade"
    # /Lotus/Upgrades/ is not one inventory section: Focus lenses are MiscItems
    # (stack), Skins are FlavourItems (stack), only mods/arcanes are upgrade.
    assert recipe_product_section("/Lotus/Upgrades/Focus/AttackLensGreater") == "stack"
    assert recipe_product_section(
        "/Lotus/Upgrades/Focus/AttackLensLua",
        {"category": "other", "tags": ["focus", "lens"]},
    ) == "stack"
    assert recipe_product_section(
        "/Lotus/Upgrades/Skins/AntiMatter/AntiAltHelmet",
        {"category": "other", "tags": ["arcane_helmet", "skin"]},
    ) == "stack"
    assert recipe_product_section(
        "/Lotus/Upgrades/Skins/Armor/SetThreeWinged/SetThreeChestArmor",
        {"category": "other", "tags": ["skin"]},
    ) == "stack"
    assert recipe_product_section(
        "/Lotus/Upgrades/CosmeticEnhancers/Offensive/EyeInTheSky",
        {"category": "other", "tags": ["arcane_enhancement", "rare"]},
    ) == "upgrade"
    assert recipe_product_section("/Lotus/Upgrades/CosmeticEnhancers/Utility/BulletToBattery") == "upgrade"
    assert recipe_product_section("/Lotus/Upgrades/Stickers/TestSticker") == "upgrade"
    assert recipe_product_section("/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeChassisComponent") == "stack"
    assert recipe_product_section("/Lotus/Types/Restoratives/Consumable/BronzeSpectre") == "stack"
    assert recipe_product_section("/Lotus/Types/Items/ShipDecos/Deimos/FishTrophyHybridRareA") == "stack"
    # modular weapon/amp parts are stack components, not built weapons
    assert recipe_product_section(
        "/Lotus/Weapons/Corpus/OperatorAmplifiers/Set1/Barrel/CorpAmpSet1BarrelPartA"
    ) == "stack"
    assert recipe_product_section(
        "/Lotus/Weapons/Ostron/Melee/ModularMelee01/Balance/BalanceDamageI"
    ) == "stack"
    assert recipe_product_section(
        "/Lotus/Weapons/SolarisUnited/Primary/SUModularPrimarySet1/Handles/SUModularPrimaryHandleAPart"
    ) == "stack"
    assert recipe_product_section("/Lotus/Weapons/CrewShip/Countermeasures/CountermeasureAmmo") == "stack"
    # powersuit abilities are not equipment either
    assert recipe_product_section(
        "/Lotus/Powersuits/Alchemist/Abilities/AlchemistVialAbility"
    ) == "stack"
    assert is_equipment_ref("/Lotus/Powersuits/Volt/VoltPrime") is True
    assert is_equipment_ref("/Lotus/Upgrades/Mods/Test/CraftedMod") is False
    assert is_equipment_ref("") is False and is_equipment_ref(None) is False


def test_real_snapshot_detail_rows_match_the_aggregates(real_snapshot):
    counts: dict[str, int] = {}
    for order in real_snapshot.pending_orders:
        counts[order.blueprint_ref] = counts.get(order.blueprint_ref, 0) + 1
    assert counts == real_snapshot.pending_counts
    assert len(real_snapshot.pending_orders) == sum(real_snapshot.pending_counts.values())

    equipment: dict[str, int] = {}
    for instance in real_snapshot.equipment_instances:
        equipment[instance.game_ref] = equipment.get(instance.game_ref, 0) + 1
    assert equipment == real_snapshot.equipment
    assert len(real_snapshot.equipment_instances) == sum(real_snapshot.equipment.values())
    assert len({(i.game_ref, i.instance_id) for i in real_snapshot.equipment_instances}) == len(
        real_snapshot.equipment_instances
    )
