"""Tests for havvframe.inventory.normalizer (real snapshot + synthetic edge cases)."""
from __future__ import annotations

import copy
import json
import logging
from datetime import datetime, timezone

import pytest

from havvframe.core.catalog import Catalog
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.normalizer import (
    EQUIPMENT_SECTIONS,
    PRIME_BUCKS_REF,
    STACK_SECTIONS,
    InventoryFormatError,
    aggregate_equipment,
    aggregate_stacks,
    aggregate_upgrades,
    aggregate_upgrade_levels,
    upgrade_level,
    count_unmapped,
    is_inventory_payload,
    is_relic_ref,
    iter_equipment_rows,
    iter_pending_rows,
    iter_stack_rows,
    normalize_payload,
    parse_completion_ms,
    stack_sections,
    unwrap_inventory,
)

from .conftest import FIXED_NOW, snapshot_fingerprint

MESO_Y2_BRONZE = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"
MESO_Y2_RADIANT = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBPlatinum"
KUVA_REF = "/Lotus/Types/Items/MiscItems/Kuva"
FORMA_BP_REF = "/Lotus/Types/Recipes/Components/FormaBlueprint"
GYRE_ROOT = "/Lotus/Powersuits/Gyre/GyrePrime"
IMMORTAL_ONE = "/Lotus/Upgrades/Mods/Immortal/ImmortalOneMod"


def make_payload() -> dict:
    return {
        "LastInventorySync": {"$oid": "sync-test"},
        "RegularCredits": 123456,
        "PremiumCredits": 40,
        "PremiumCreditsFree": 5,
        "Suits": [
            {"ItemType": GYRE_ROOT, "ItemId": {"$oid": "i1"}, "XP": 10},
            {"ItemType": GYRE_ROOT, "ItemId": {"$oid": "i2"}},
            "junk-row",
            None,
            {"ItemType": ""},
            {"NoType": 1},
        ],
        "LongGuns": [{"ItemType": "/Lotus/Weapons/TestGun", "ItemId": {"$oid": "g1"}, "XP": 7}],
        "MiscItems": [
            {"ItemType": KUVA_REF, "ItemCount": 7},
            {"ItemType": PRIME_BUCKS_REF, "ItemCount": 35},
            {"ItemType": MESO_Y2_BRONZE, "ItemCount": 2},
            {"ItemType": MESO_Y2_RADIANT, "ItemCount": 1},
            {"ItemType": "/Lotus/Types/Items/UnknownResource", "ItemCount": 99},
            {"ItemType": "/Lotus/Types/Items/MiscItems/ZeroItem", "ItemCount": "0"},
            {"ItemType": "/Lotus/Types/Items/MiscItems/StrCount", "ItemCount": "4"},
            {"ItemType": "/Lotus/Types/Items/NoCount"},
            {"ItemType": "/Lotus/Types/Items/BadCount", "ItemCount": "abc"},
            "not-a-row",
            {"ItemCount": 5},
            {"ItemType": "   ", "ItemCount": 3},
        ],
        "Recipes": [
            {"ItemType": FORMA_BP_REF, "ItemCount": 3},
            {"ItemType": FORMA_BP_REF, "ItemCount": 1},
        ],
        "Consumables": [{"ItemType": "/Lotus/Types/Items/Consumable", "ItemCount": 10}],
        "FlavourItems": [{"ItemType": "/Lotus/Types/Flavour/Foo", "ItemCount": 2}],
        "XPInfo": [
            {"ItemType": GYRE_ROOT, "XP": 900000},
            {"ItemType": "/Lotus/Weapons/TestGun", "XP": 450000},
            {"ItemType": GYRE_ROOT, "XP": 100},
            "junk",
        ],
        "PendingRecipes": [
            {"ItemType": FORMA_BP_REF, "CompletionDate": {"$date": {"$numberLong": "1700000000000"}}, "ItemId": {"$oid": "p1"}},
            {"ItemType": "/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeBlueprint", "CompletionDate": {"$date": 1700000123456}},
            {"ItemType": "/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeChassisBlueprint", "CompletionDate": "2026-12-20T03:15:39.000Z"},
            {"ItemType": "/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeNeuropticsBlueprint", "CompletionDate": {"$date": {"$numberLong": "not-a-number"}}},
            {"ItemType": ""},
            "junk",
        ],
        "Upgrades": [
            {"ItemType": IMMORTAL_ONE},
            {"ItemType": IMMORTAL_ONE},
            {"ItemType": "/Lotus/Upgrades/Mods/SomeOtherMod"},
        ],
        "RawUpgrades": [
            {"ItemType": IMMORTAL_ONE, "ItemCount": 2},
            {"ItemType": "/Lotus/Upgrades/Mods/Immortal/ImmortalTwoMod"},
            {"ItemType": "/Lotus/Upgrades/Mods/Immortal/ImmortalThreeMod", "ItemCount": 0},
        ],
        "UnknownSection": [{"ItemType": "x"}],
    }


# --------------------------------------------------------------------------- helpers
def test_parse_completion_ms_shapes():
    assert parse_completion_ms({"$date": {"$numberLong": "1700000000000"}}) == 1700000000000
    assert parse_completion_ms({"$date": {"$numberLong": 1700000000000}}) == 1700000000000
    assert parse_completion_ms({"$date": 1700000123456}) == 1700000123456
    assert parse_completion_ms(1700000123456) == 1700000123456
    assert parse_completion_ms("1700000123456") == 1700000123456
    assert parse_completion_ms("2026-12-20T03:15:39Z") == int(datetime(2026, 12, 20, 3, 15, 39, tzinfo=timezone.utc).timestamp() * 1000)
    assert parse_completion_ms("2026-12-20T03:15:39") == int(datetime(2026, 12, 20, 3, 15, 39, tzinfo=timezone.utc).timestamp() * 1000)
    for bad in (None, "", "garbage", {}, {"$date": {}}, {"$date": {"$numberLong": "abc"}}, [], True):
        assert parse_completion_ms(bad) is None


def test_is_relic_ref():
    assert is_relic_ref(MESO_Y2_BRONZE)
    assert is_relic_ref("/Lotus/Types/Game/Projections/Whatever")
    assert not is_relic_ref(KUVA_REF)
    assert not is_relic_ref("")
    assert not is_relic_ref(None)


def test_section_constants_match_research_audit():
    assert len(STACK_SECTIONS) == 7 and len(set(STACK_SECTIONS)) == 7
    assert len(EQUIPMENT_SECTIONS) == 25 and len(set(EQUIPMENT_SECTIONS)) == 25
    assert "MiscItems" in STACK_SECTIONS and "Recipes" in STACK_SECTIONS
    assert "Suits" in EQUIPMENT_SECTIONS and "LongGuns" in EQUIPMENT_SECTIONS


# --------------------------------------------------------------------------- synthetic payload
def test_normalize_synthetic_payload():
    raw = make_payload()
    snapshot, returned_raw = normalize_payload(raw, "test", now=FIXED_NOW)
    assert isinstance(snapshot, InventorySnapshot)
    assert returned_raw is not raw  # shallow copy; input is not exposed for mutation
    assert snapshot.source == "test"
    assert snapshot.fetched_at == FIXED_NOW
    assert snapshot.last_sync == "sync-test"

    # stacks: summed across rows/sections, tolerant to odd counts
    stacks = snapshot.stacks
    assert len(stacks) == 12
    assert stacks[KUVA_REF] == 7
    assert stacks[PRIME_BUCKS_REF] == 35
    assert stacks[MESO_Y2_BRONZE] == 2 and stacks[MESO_Y2_RADIANT] == 1
    assert stacks[FORMA_BP_REF] == 4  # 3 + 1 across Recipes rows
    assert stacks["/Lotus/Types/Items/UnknownResource"] == 99
    assert stacks["/Lotus/Types/Items/MiscItems/ZeroItem"] == 0
    assert stacks["/Lotus/Types/Items/MiscItems/StrCount"] == 4
    assert stacks["/Lotus/Types/Items/NoCount"] == 1      # missing ItemCount -> 1
    assert stacks["/Lotus/Types/Items/BadCount"] == 1     # unparsable -> default 1
    assert stacks["/Lotus/Types/Items/Consumable"] == 10
    assert stacks["/Lotus/Types/Flavour/Foo"] == 2
    assert "junk-row" not in stacks and "" not in stacks

    # equipment: valid rows only, instances counted per ref
    assert snapshot.equipment == {GYRE_ROOT: 2, "/Lotus/Weapons/TestGun": 1}
    assert sum(snapshot.equipment.values()) == 3

    # mastery: duplicate XPInfo -> max xp
    assert snapshot.mastery == {GYRE_ROOT: 900000, "/Lotus/Weapons/TestGun": 450000}

    # pending: epoch ms parsed from numberLong / number / ISO; unparsable -> 0
    iso_ms = int(datetime(2026, 12, 20, 3, 15, 39, tzinfo=timezone.utc).timestamp() * 1000)
    assert snapshot.pending == {
        FORMA_BP_REF: 1700000000000,
        "/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeBlueprint": 1700000123456,
        "/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeChassisBlueprint": iso_ms,
        "/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeNeuropticsBlueprint": 0,
    }

    # upgrades: Upgrades instances (+1 each) + RawUpgrades stacks; zero stacks ignored
    assert snapshot.upgrades == {
        IMMORTAL_ONE: 4,  # 2 instances + 2 raw
        "/Lotus/Upgrades/Mods/SomeOtherMod": 1,
        "/Lotus/Upgrades/Mods/Immortal/ImmortalTwoMod": 1,
    }

    # relic_counts only for /Projections/ refs, counts from stacks across sections
    assert snapshot.relic_counts == {MESO_Y2_BRONZE: 2, MESO_Y2_RADIANT: 1}

    # currencies
    assert snapshot.credits == 123456
    assert snapshot.platinum == 45  # PremiumCredits 40 + PremiumCreditsFree 5
    assert snapshot.ducats == 35
    assert snapshot.unmapped == 0  # no catalog passed -> not computed
    assert snapshot.is_empty() is False


def test_normalize_does_not_mutate_input_payload():
    raw = make_payload()
    before = json.dumps(raw, sort_keys=True, ensure_ascii=False)
    normalize_payload(raw, "test", now=FIXED_NOW)
    assert json.dumps(raw, sort_keys=True, ensure_ascii=False) == before


def test_unmapped_counts_refs_unknown_to_catalog(catalog: Catalog):
    payload = {
        "MiscItems": [
            {"ItemType": KUVA_REF, "ItemCount": 1},
            {"ItemType": "/Lotus/Types/Nope/UnknownA", "ItemCount": 1},
        ],
        "Recipes": [
            {"ItemType": FORMA_BP_REF, "ItemCount": 1},
            {"ItemType": "/Lotus/Types/Nope/UnknownB", "ItemCount": 1},
        ],
        "Suits": [{"ItemType": GYRE_ROOT}],
        "XPInfo": [{"ItemType": GYRE_ROOT, "XP": 1}],
        "Upgrades": [{"ItemType": IMMORTAL_ONE}],
        "PendingRecipes": [{"ItemType": "/Lotus/Types/Nope/UnknownC"}],
    }
    snapshot, _ = normalize_payload(payload, "test", catalog=catalog, now=FIXED_NOW)
    # UnknownA, UnknownB, UnknownC; known: Kuva, FormaBlueprint, GyrePrime root, ImmortalOneMod
    assert snapshot.unmapped == 3
    assert count_unmapped(snapshot, catalog) == 3
    without_catalog, _ = normalize_payload(payload, "test", now=FIXED_NOW)
    assert without_catalog.unmapped == 0


def test_unmapped_with_real_snapshot_is_partial(catalog: Catalog, real_snapshot: InventorySnapshot):
    refs = set(real_snapshot.stacks) | set(real_snapshot.equipment) | set(real_snapshot.pending) | set(real_snapshot.upgrades)
    assert 0 < real_snapshot.unmapped < len(refs)
    assert real_snapshot.unmapped == count_unmapped(real_snapshot, catalog)


# --------------------------------------------------------------------------- envelopes / json
def test_envelope_string_dict_and_json_text_are_equivalent():
    raw = make_payload()
    base, _ = normalize_payload(raw, "test", now=FIXED_NOW)
    fp = snapshot_fingerprint(base)

    envelope_str = {
        "InventoryJson": json.dumps(raw, ensure_ascii=False),
        "MissionRewards": [{"StoreItem": "/Lotus/StoreItems/Types/Recipes/Components/FormaBlueprint", "ItemCount": 1}],
        "InventoryChanges": {"Recipes": [{"ItemType": FORMA_BP_REF, "ItemCount": 1}]},
        "TotalCredits": [1, 2],
        "MissionCredits": [1, 1],
    }
    envelope_dict = {"InventoryJson": raw, "MissionRewards": []}

    for payload in (envelope_str, envelope_dict, json.dumps(raw), json.dumps(envelope_str).encode("utf-8")):
        snapshot, returned_raw = normalize_payload(payload, "test", now=FIXED_NOW)
        assert snapshot_fingerprint(snapshot) == fp
        assert returned_raw["LastInventorySync"] == {"$oid": "sync-test"}
        assert "InventoryJson" not in returned_raw


def test_real_snapshot_wrapped_in_envelope_matches_raw(real_payload, real_snapshot, catalog: Catalog):
    envelope = {"InventoryJson": json.dumps(real_payload, ensure_ascii=False), "MissionRewards": []}
    snapshot, _ = normalize_payload(envelope, "alecaframe", catalog=catalog, now=FIXED_NOW)
    assert snapshot_fingerprint(snapshot) == snapshot_fingerprint(real_snapshot)


def test_unwrap_inventory_and_is_inventory_payload():
    raw = make_payload()
    assert unwrap_inventory(raw) == raw
    assert unwrap_inventory({"InventoryJson": raw}) == raw
    assert unwrap_inventory(json.dumps(raw)) == raw
    assert is_inventory_payload(raw) is True
    assert is_inventory_payload({"InventoryJson": raw}) is True
    assert is_inventory_payload({"InventoryJson": json.dumps({"Suits": []})}) is True
    for bad in ({}, {"foo": 1}, [], "not json", 42, None, {"InventoryJson": "{"}):
        assert is_inventory_payload(bad) is False


@pytest.mark.parametrize(
    "bad",
    [
        None,
        42,
        [],
        "not json at all",
        b"\xff\xfe\x00",
        {"InventoryJson": "{not json"},
        {"InventoryJson": 5},
        {"InventoryJson": "[1, 2]"},
    ],
)
def test_invalid_payloads_raise_format_error_without_content(bad):
    with pytest.raises(InventoryFormatError):
        normalize_payload(bad, "test")
    # messages must not echo payload content
    try:
        normalize_payload(bad, "test")
    except InventoryFormatError as exc:
        assert "not json at all" not in str(exc)


def test_empty_dict_yields_empty_snapshot():
    snapshot, raw = normalize_payload({}, "test", now=FIXED_NOW)
    assert raw == {}
    assert snapshot.is_empty() is True
    assert snapshot.stacks == {} and snapshot.equipment == {} and snapshot.mastery == {}
    assert snapshot.pending == {} and snapshot.upgrades == {} and snapshot.relic_counts == {}
    assert snapshot.credits is None and snapshot.platinum is None and snapshot.ducats is None
    assert snapshot.last_sync is None
    assert snapshot.source == "test" and snapshot.fetched_at == FIXED_NOW


def test_currencies_when_fields_are_missing():
    snapshot, _ = normalize_payload({"Suits": []}, "test", now=FIXED_NOW)
    assert snapshot.credits is None
    assert snapshot.platinum is None
    assert snapshot.ducats is None  # no stack sections at all -> unknown
    snapshot2, _ = normalize_payload({"MiscItems": [], "PremiumCreditsFree": 10}, "test", now=FIXED_NOW)
    assert snapshot2.ducats == 0
    assert snapshot2.platinum == 10
    assert snapshot2.credits is None


# --------------------------------------------------------------------------- iterators / aggregates
def test_section_iterators_and_aggregates_agree():
    raw = make_payload()
    stack_rows = list(iter_stack_rows(raw))
    assert aggregate_stacks(raw) == {ref: sum(r.count for r in stack_rows if r.game_ref == ref) for ref in {r.game_ref for r in stack_rows}}
    assert stack_sections(raw)[FORMA_BP_REF] == ["Recipes"]
    assert stack_sections(raw)[KUVA_REF] == ["MiscItems"]

    equip_rows = list(iter_equipment_rows(raw))
    assert len(equip_rows) == 3
    assert len({(r.game_ref, r.instance_id) for r in equip_rows}) == 3  # instance ids are unique
    assert aggregate_equipment(raw) == {GYRE_ROOT: 2, "/Lotus/Weapons/TestGun": 1}
    assert all(r.section in EQUIPMENT_SECTIONS for r in equip_rows)
    gyre_rows = [r for r in equip_rows if r.game_ref == GYRE_ROOT]
    assert {r.instance_id for r in gyre_rows} == {"i1", "i2"} and [r.xp for r in gyre_rows] == [10, 0]

    pending_rows = list(iter_pending_rows(raw))
    assert len(pending_rows) == 4
    assert pending_rows[0].recipe_game_ref == FORMA_BP_REF and pending_rows[0].instance_id == "p1"

    assert aggregate_upgrades(raw) == {
        (IMMORTAL_ONE, "Upgrades"): 2,
        ("/Lotus/Upgrades/Mods/SomeOtherMod", "Upgrades"): 1,
        (IMMORTAL_ONE, "RawUpgrades"): 2,
        ("/Lotus/Upgrades/Mods/Immortal/ImmortalTwoMod", "RawUpgrades"): 1,
    }


def test_equipment_rows_with_missing_or_duplicate_instance_ids_stay_unique():
    raw = {
        "Suits": [{"ItemType": GYRE_ROOT}, {"ItemType": GYRE_ROOT}],
        "LongGuns": [{"ItemType": GYRE_ROOT, "ItemId": {"$oid": "same"}}, {"ItemType": GYRE_ROOT, "ItemId": {"$oid": "same"}}],
    }
    rows = list(iter_equipment_rows(raw))
    assert len(rows) == 4
    assert len({(r.game_ref, r.instance_id) for r in rows}) == 4
    assert aggregate_equipment(raw) == {GYRE_ROOT: 4}


# --------------------------------------------------------------------------- real snapshot
def test_real_snapshot_counts_match_research_audit(real_snapshot: InventorySnapshot):
    snap = real_snapshot
    assert snap.source == "alecaframe" and snap.fetched_at == FIXED_NOW
    assert len(snap.stacks) == 1026
    assert sum(snap.equipment.values()) == 111
    assert len(snap.mastery) == 168
    assert len(snap.pending) == 15
    assert len(snap.upgrades) == 761 and sum(snap.upgrades.values()) == 2948
    assert len(snap.relic_counts) == 149 and sum(snap.relic_counts.values()) == 914
    assert 0 not in snap.stacks.values()
    assert all(isinstance(v, int) and v >= 0 for v in snap.stacks.values())
    assert all(isinstance(v, int) and v > 0 for v in snap.pending.values())
    assert snap.is_empty() is False


def test_real_snapshot_meso_y2_relic_counts(real_snapshot: InventorySnapshot):
    counts = real_snapshot.relic_counts
    assert counts.get(MESO_Y2_BRONZE) == 21          # Intact
    assert counts.get(MESO_Y2_RADIANT) == 1          # Radiant
    # 21 Intact + 1 Radiant = 22 copies, exactly the "x22" on the live screenshot.
    # Only owned tiers appear in relic_counts (the other two Y2 tiers are absent -> 0).
    y2 = [v for k, v in counts.items() if "T2VoidProjectionStyanaxPrimeB" in k]
    assert len(y2) == 2
    assert sum(y2) == 22
    assert real_snapshot.stacks[MESO_Y2_BRONZE] == 21  # relics stay in stacks too


def test_real_snapshot_currencies_and_metadata(real_payload, real_snapshot: InventorySnapshot):
    snap = real_snapshot
    raw = real_payload
    assert snap.last_sync == raw["LastInventorySync"]["$oid"]
    assert snap.credits == raw["RegularCredits"]
    assert snap.platinum == raw["PremiumCredits"] + raw["PremiumCreditsFree"]
    prime_bucks = 0
    for section in STACK_SECTIONS:
        for row in raw.get(section) or []:
            if isinstance(row, dict) and row.get("ItemType") == PRIME_BUCKS_REF:
                prime_bucks += int(row.get("ItemCount", 1) or 0)
    assert snap.ducats == prime_bucks
    assert snap.source == "alecaframe"


def test_real_snapshot_pending_and_upgrades_specifics(real_snapshot: InventorySnapshot):
    snap = real_snapshot
    # Requiem mod "Лок": 1 upgraded instance + 2 raw stacks = 3
    assert snap.upgrades[IMMORTAL_ONE] == 3
    assert snap.upgrades["/Lotus/Upgrades/Mods/Immortal/ImmortalTwoMod"] == 3
    assert snap.upgrades["/Lotus/Upgrades/Mods/Immortal/ImmortalThreeMod"] == 2
    assert snap.upgrades["/Lotus/Upgrades/Mods/Immortal/ImmortalFourMod"] == 2
    # Forma blueprint is both in Recipes (stacks) and in the foundry queue (pending)
    assert snap.stacks[FORMA_BP_REF] == 9
    assert FORMA_BP_REF in snap.pending
    # pending completion timestamps are plausible epoch ms
    assert all(1_500_000_000_000 < ms < 2_500_000_000_000 for ms in snap.pending.values())


def test_real_snapshot_is_deterministic(real_payload, catalog: Catalog, real_snapshot: InventorySnapshot):
    snapshot2, raw = normalize_payload(copy.deepcopy(real_payload), "alecaframe", catalog=catalog, now=FIXED_NOW)
    assert snapshot_fingerprint(snapshot2) == snapshot_fingerprint(real_snapshot)
    assert raw["LastInventorySync"] == real_payload["LastInventorySync"]


def test_normalizer_does_not_log_payload_data(caplog: pytest.LogCaptureFixture):
    payload = make_payload()
    payload["EmailItems"] = [{"Email": "PII_MARKER_EMAIL@example.invalid"}]
    payload["LoadoutPresets"] = [{"Name": "PII_MARKER_LOADOUT"}]
    with caplog.at_level(logging.DEBUG, logger="havvframe"):
        normalize_payload(payload, "test", now=FIXED_NOW)
    assert "PII_MARKER_EMAIL" not in caplog.text
    assert "PII_MARKER_LOADOUT" not in caplog.text
    assert caplog.records == []


def test_aggregate_upgrade_levels_reads_fingerprint():
    """0.3.14: UpgradeFingerprint {"lvl": N} -> per-level counts (arcane rank)."""
    arc = "/Lotus/Upgrades/CosmeticEnhancers/Offensive/MeleeDamageOnCrit"
    other = "/Lotus/Upgrades/Mods/Immortal/ImmortalOneMod"
    raw = {
        "Upgrades": [
            {"ItemType": arc, "UpgradeFingerprint": '{"lvl":5}'},
            {"ItemType": arc, "UpgradeFingerprint": '{"lvl":3}'},
            {"ItemType": arc, "UpgradeFingerprint": {"lvl": 2}},
            {"ItemType": arc},  # no fingerprint -> unranked (0)
            {"ItemType": arc, "UpgradeFingerprint": "not json"},  # broken -> 0
            {"ItemType": other, "UpgradeFingerprint": '{"lvl":10}'},
            {"ItemType": "  "},
            "junk",
        ],
        "RawUpgrades": [
            {"ItemType": arc, "ItemCount": 4},
            {"ItemType": other, "ItemCount": 2},
            {"ItemType": arc, "ItemCount": 0},  # zero stacks ignored
            {"ItemType": arc},
        ],
    }
    assert upgrade_level({"UpgradeFingerprint": '{"lvl":5}'}) == 5
    assert upgrade_level({"UpgradeFingerprint": {"lvl": 2}}) == 2
    assert upgrade_level({}) == 0
    assert upgrade_level({"UpgradeFingerprint": "oops"}) == 0
    assert aggregate_upgrade_levels(raw) == {
        (arc, "Upgrades", 5): 1,
        (arc, "Upgrades", 3): 1,
        (arc, "Upgrades", 2): 1,
        (arc, "Upgrades", 0): 2,
        (other, "Upgrades", 10): 1,
        (arc, "RawUpgrades", 0): 5,  # 4 + default 1
        (other, "RawUpgrades", 0): 2,
    }
    # per-source totals agree with aggregate_upgrades
    summed: dict[tuple[str, str], int] = {}
    for (ref, src, _lvl), n in aggregate_upgrade_levels(raw).items():
        summed[(ref, src)] = summed.get((ref, src), 0) + n
    assert summed == aggregate_upgrades(raw)
