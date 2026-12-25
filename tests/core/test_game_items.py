"""Tests for the offline full-game item registry (WFCD warframe-items projection)."""
from __future__ import annotations

import gzip
import importlib.util
import json
import socket
import urllib.request
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

from havvframe.core.catalog import normalize_game_ref
from havvframe.core.game_items import (
    GameItem,
    GameItemRegistry,
    GameItemsError,
    get_game_items,
    normalize_en,
)
from havvframe.core.paths import game_items_asset_path

ROOT = Path(__file__).resolve().parents[2]
ASSET_PATH = game_items_asset_path()

WFCD_COMMIT = "a4ee6215fd471469ecf33df14d62a720bea37d61"
EXPECTED_COUNT = 10567
EXPECTED_RU_NAMES = 9114

ASH = "/Lotus/Powersuits/Ninja/Ninja"
ASH_BLUEPRINT = "/Lotus/Types/Recipes/WarframeRecipes/AshBlueprint"
ASH_CHASSIS = "/Lotus/Types/Recipes/WarframeRecipes/AshChassisComponent"
ASH_SYSTEMS = "/Lotus/Types/Recipes/WarframeRecipes/AshSystemsComponent"
WYRM_PRIME = "/Lotus/Types/Sentinels/SentinelPowersuits/PrimeWyrmPowerSuit"
WYRM_PRIME_BLUEPRINT = "/Lotus/Types/Recipes/SentinelRecipes/PrimeWyrmSentinelBlueprint"
ORAXIA = "/Lotus/Powersuits/Oraxia/Oraxia"
URIEL = "/Lotus/Powersuits/DemonFrame/DemonFrame"
TEMPLE = "/Lotus/Powersuits/Temple/Temple"
OROKIN_CELL = "/Lotus/Types/Items/MiscItems/OrokinCell"
KUVA = "/Lotus/Types/Items/MiscItems/Kuva"
STORE_KUVA = "/Lotus/StoreItems/Types/Items/MiscItems/Kuva"
FORMA = "/Lotus/Types/Items/MiscItems/Forma"
STORE_FORMA = "/Lotus/StoreItems/Types/Items/MiscItems/Forma"
ALLIANCE_SET_MOD = "/Lotus/Upgrades/Mods/Sets/Alliance/AllianceSetMod"
STORE_CIPHER_BLUEPRINT = "/Lotus/Types/StoreItems/Consumables/CipherBlueprint"
SHEEV_HEATSINK = "/Lotus/Types/Recipes/Weapons/WeaponParts/GrineerCombatKnifeHeatsink"
RUVOX_GLOVE = "/Lotus/Types/Recipes/Weapons/WeaponParts/EntFistIncarnonGlove"
UNIQUE_COMPONENTS = (
    (SHEEV_HEATSINK, "Heatsink", "Радиатор", "sheev heatsink", "шиив радиатор"),
    (RUVOX_GLOVE, "Glove", "Перчатка", "ruvox glove", "рувокс перчатка"),
    (
        "/Lotus/Types/Recipes/Weapons/WeaponParts/PrimeHikouStars",
        "Stars",
        "Сюрикены",
        "hikou prime stars",
        "хико прайм сюрикены",
    ),
    (
        "/Lotus/Types/Recipes/Weapons/WeaponParts/NinkondiPrimeChain",
        "Chain",
        "Цепь",
        "ninkondi prime chain",
        "нинконди прайм цепь",
    ),
    (
        "/Lotus/Types/Recipes/Weapons/WeaponParts/KogakePrimeBoot",
        "Boot",
        "Ступня",
        "kogake prime boot",
        "когаке прайм ступня",
    ),
    (
        "/Lotus/Types/Recipes/Weapons/WeaponParts/ArchRocketCrossbowStock",
        "Limbs",
        "Плечи",
        "fluctus limbs",
        "флактус плечи",
    ),
    (
        "/Lotus/Types/Recipes/Weapons/WeaponParts/PrimeVenkaClawsBlade",
        "Blades",
        "Лезвия",
        "venka prime blades",
        "венка прайм лезвия",
    ),
)


@pytest.fixture(scope="module")
def payload() -> dict[str, Any]:
    with gzip.open(ASSET_PATH, "rt", encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture(scope="module")
def registry() -> GameItemRegistry:
    return GameItemRegistry(ASSET_PATH)


@pytest.fixture(scope="module")
def builder():
    path = ROOT / "scripts" / "build_game_items_registry.py"
    spec = importlib.util.spec_from_file_location("_build_game_items_registry", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- asset metadata
def test_asset_metadata_count_and_attribution(registry, payload):
    assert payload["schema_version"] == 1
    assert payload["source"] == "WFCD/warframe-items"
    assert payload["source_url"] == "https://github.com/WFCD/warframe-items"
    assert payload["commit"] == WFCD_COMMIT
    assert payload["generated_at"].endswith("Z")
    assert payload["license"] == "MIT"
    assert "2017 Kaptard" in payload["copyright"]
    assert "Digital Extremes" in payload["attribution"]
    assert "MIT" in payload["attribution"]
    assert payload["license_url"].endswith("/LICENSE")
    assert payload["count"] == len(payload["items"]) == EXPECTED_COUNT
    assert payload["ru_name_count"] == EXPECTED_RU_NAMES
    assert payload["ru_name_count"] == sum(1 for item in payload["items"] if item["ru_name"])
    assert len(payload["source_sha256"]) == 20  # 19 item collections + i18n/ru.json
    assert all(len(digest) == 64 for digest in payload["source_sha256"].values())

    assert registry.commit == payload["commit"]
    assert registry.source == payload["source"]
    assert registry.generated_at == payload["generated_at"]
    assert len(registry) == registry.count == EXPECTED_COUNT == len(registry.records)
    assert registry.ru_name_count == payload["ru_name_count"]
    assert registry.license == "MIT"
    assert dict(registry.source_sha256) == payload["source_sha256"]


def test_generator_pin_matches_asset_and_has_all_19_collections(builder, payload):
    assert builder.WFCD_COMMIT == payload["commit"] == WFCD_COMMIT
    assert len(builder.ITEM_FILES) == len(set(builder.ITEM_FILES)) == 19
    assert builder.RU_I18N_FILE == "i18n/ru.json"
    assert builder.ASSET_PATH == ASSET_PATH
    assert builder.build_payload.__name__ == "build_payload"


# --------------------------------------------------------------------------- record invariants
def test_all_records_are_immutable_and_refs_are_unique(registry):
    refs = [record.game_ref for record in registry]
    assert len(refs) == len(set(refs)) == EXPECTED_COUNT
    assert refs == sorted(refs)
    assert all(isinstance(record, GameItem) for record in registry)
    assert isinstance(registry.records, tuple)
    for record in registry:
        assert record.game_ref.startswith("/")
        assert record.en_name.strip()
        assert isinstance(record.parent_refs, tuple)
        assert isinstance(record.aliases, tuple)
        assert record.aliases
        assert all(
            alias and alias == alias.lower() and alias == " ".join(alias.split())
            for alias in record.aliases
        )
        assert record.display_name == (record.ru_name or record.en_name)
        assert record.normalized_ref == normalize_game_ref(record.game_ref)

    record = registry.get(ASH)
    assert record is not None
    with pytest.raises(FrozenInstanceError):
        record.en_name = "Changed"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        record.aliases.append("changed")  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        registry.records.append(record)  # type: ignore[attr-defined]


def test_known_base_warframes_and_recent_frames(registry):
    ash = registry.get(ASH)
    assert ash is not None
    assert (ash.en_name, ash.ru_name, ash.kind, ash.type, ash.category) == (
        "Ash",
        "Эш",
        "Warframes",
        "Warframe",
        "Warframes",
    )
    assert ash.tradable is False
    assert ash.is_blueprint is False
    assert ash.parent_refs == ()
    assert ash.aliases == ("ash", "эш")
    assert registry.lookup_by_alias("Эш") == ash

    oraxia = registry.get(ORAXIA)
    assert oraxia is not None and (oraxia.en_name, oraxia.ru_name) == ("Oraxia", "Ораксия")
    assert registry.lookup_by_alias("Ораксия") == oraxia
    uriel = registry.get(URIEL)
    assert uriel is not None and (uriel.en_name, uriel.ru_name) == ("Uriel", "Уриэль")
    assert registry.lookup_by_alias("Uriel") == uriel
    temple = registry.get(TEMPLE)
    assert temple is not None and (temple.en_name, temple.ru_name) == ("Temple", "Темпл")


def test_wyrm_prime_blueprint_parent_and_blueprint_aliases(registry):
    wyrm = registry.get(WYRM_PRIME)
    blueprint = registry.get(WYRM_PRIME_BLUEPRINT)
    assert wyrm is not None and (wyrm.en_name, wyrm.ru_name) == ("Wyrm Prime", "Вирм Прайм")
    assert blueprint is not None
    assert blueprint.en_name == "Blueprint"
    assert blueprint.ru_name == ""  # WFCD has no RU name for the generic blueprint component
    assert blueprint.display_name == "Blueprint"
    assert blueprint.kind == "Components"
    assert blueprint.category == "Components"
    assert blueprint.type == ""
    assert blueprint.tradable is True
    assert blueprint.is_blueprint is True
    assert blueprint.parent_refs == (WYRM_PRIME,)
    assert registry.parents(blueprint) == (wyrm,)
    for alias in (
        "wyrm prime blueprint",
        "blueprint wyrm prime",
        "чертеж вирм прайм",
        "вирм прайм чертеж",
    ):
        assert alias in blueprint.aliases
    for query in (
        "Чертёж: Вирм Прайм",
        "Вирм Прайм (Чертеж)",
        "Wyrm Prime Blueprint",
        "Blueprint: Wyrm Prime",
    ):
        assert registry.lookup_by_alias(query) == blueprint
    assert registry.lookup_by_alias("Чертёж: Вирм Прайм") is not wyrm


def test_components_combine_generic_names_with_resolved_parents(registry):
    ash = registry.get(ASH)
    chassis = registry.get(ASH_CHASSIS)
    systems = registry.get(ASH_SYSTEMS)
    assert chassis is not None and systems is not None
    assert chassis.en_name == "Chassis" and chassis.ru_name == "Каркас"
    assert chassis.parent_refs == (ASH,)
    assert registry.parents(chassis) == (ash,)
    for alias in (
        "ash chassis",
        "ash chassis blueprint",
        "blueprint ash chassis",
        "эш каркас",
        "чертеж эш каркас",
        "эш каркас чертеж",
    ):
        assert alias in chassis.aliases
    assert registry.lookup_by_alias("Чертёж: Эш: Каркас") == chassis
    assert registry.lookup_by_alias("Эш: Каркас (Чертеж)") == chassis
    assert registry.lookup_by_alias("Ash Chassis Blueprint") == chassis

    # Ash Systems has a second (unresolved in the dataset) ref; only Ash resolves.
    assert ASH in systems.parent_refs and len(systems.parent_refs) == 2
    assert registry.parents(systems) == (ash,)
    for alias in (
        "ash systems",
        "ash systems blueprint",
        "эш система",
        "чертеж эш система",
        "эш система чертеж",
    ):
        assert alias in systems.aliases
    assert registry.lookup_by_alias("Эш: Система (Чертеж)") == systems
    assert registry.lookup_by_alias("система") is None
    assert len(registry.find_by_alias("система")) > 1

    blueprint = registry.get(ASH_BLUEPRINT)
    assert blueprint is not None
    assert blueprint.ru_name == "" and blueprint.parent_refs == (ASH,)
    assert {"чертеж эш", "эш чертеж", "ash blueprint", "blueprint ash"} <= set(blueprint.aliases)
    assert registry.lookup_by_alias("Чертёж: Эш") == blueprint


def test_unique_component_names_also_get_parent_qualified_aliases(registry):
    """Not only repeated bare part names: real unique names like Sheev Heatsink/Ruvox Glove."""
    for ref, en_name, ru_name, en_alias, ru_alias in UNIQUE_COMPONENTS:
        item = registry.get(ref)
        assert item is not None
        assert (item.en_name, item.ru_name) == (en_name, ru_name)
        for alias in (en_alias, ru_alias):
            assert alias in item.aliases
            assert registry.lookup_by_alias(alias) == item
        for alias in (
            en_alias + " blueprint",
            "blueprint " + en_alias,
            ru_alias + " чертеж",
            "чертеж " + ru_alias,
        ):
            assert alias in item.aliases
            assert registry.lookup_by_alias(alias) == item

    heatsink = registry.get(SHEEV_HEATSINK)
    for query in (
        "Sheev Heatsink Blueprint",
        "Blueprint: Sheev Heatsink",
        "Чертёж: Шиив: Радиатор",
        "Шиив: Радиатор (Чертеж)",
        "Шиив: Радиатор",
    ):
        assert registry.lookup_by_alias(query) == heatsink


def test_unique_component_aliases_match_existing_catalog_names(catalog, registry):
    old = catalog.find_item_by_game_ref(SHEEV_HEATSINK)
    assert old is not None
    assert (old["en_name"], old["ru_name"]) == ("Sheev Heatsink", "Шиив: Радиатор")
    item = registry.get(SHEEV_HEATSINK)
    assert item is not None
    assert old["en_name"].lower() in item.aliases
    assert normalize_en(old["en_name"]) in item.aliases
    assert "шиив радиатор" in item.aliases
    assert registry.lookup_by_alias(old["ru_name"]) == item


def test_resources_and_storeitems_duplicates(registry):
    cell = registry.get(OROKIN_CELL)
    assert cell is not None
    assert (cell.en_name, cell.ru_name) == ("Orokin Cell", "Элемент питания Орокин")
    assert (cell.kind, cell.category, cell.type, cell.tradable) == ("Misc", "Misc", "Resource", False)
    assert registry.lookup_by_alias("Orokin Cell") == cell
    assert registry.lookup_by_alias("Элемент питания Орокин") == cell
    assert len(cell.parent_refs) > 100  # raw parent (usage) refs are preserved in full

    kuva = registry.get(KUVA)
    store_kuva = registry.get(STORE_KUVA)
    assert kuva is not None and store_kuva is not None
    assert kuva.ru_name == "Кува" == store_kuva.ru_name
    assert kuva.game_ref != store_kuva.game_ref
    assert kuva.normalized_ref == store_kuva.normalized_ref == KUVA
    assert registry.lookup_by_alias("Кува") == kuva  # duplicates collapse to the canonical item
    assert set(record.game_ref for record in registry.find_by_alias("Кува")) == {KUVA, STORE_KUVA}
    assert STORE_KUVA not in [record.game_ref for record in registry.search("Кува", limit=100)]


def test_missing_russian_name_falls_back_to_english(registry):
    item = registry.get(ALLIANCE_SET_MOD)
    assert item is not None
    assert item.en_name == "Alliancesetmod"
    assert item.ru_name == ""
    assert item.display_name == "Alliancesetmod"
    assert item.aliases == ("alliancesetmod",)
    assert registry.lookup_by_alias("Alliancesetmod") == item
    assert registry.lookup_by_alias(item.display_name) == item
    assert registry.search("Alliancesetmod", limit=1)[0] == item
    assert any(not record.ru_name for record in registry)


# --------------------------------------------------------------------------- lookups / search
def test_game_ref_lookup_normalizes_and_honours_raw_storeitems(registry):
    ash = registry.get(ASH)
    for raw in (
        r"\Lotus\Powersuits\Ninja\Ninja",
        "  /Lotus//Powersuits/Ninja/Ninja/  ",
        "/Lotus/Powersuits/Ninja/Ninja?x=1#frag",
        '"/Lotus/Powersuits/Ninja/Ninja"',
    ):
        assert registry.get(raw) == ash
    assert registry.get("PrimeWyrmSentinelBlueprint") == registry.get(WYRM_PRIME_BLUEPRINT)
    assert registry.get("WeaponClipMaxMod") is None  # an ambiguous basename
    assert registry.get("") is None and registry.get("   ") is None
    assert registry.get(None) is None and registry.get(123) is None
    assert registry.get("/Lotus/Does/Not/Exist") is None
    assert ASH in registry and "unknown" not in registry

    store = registry.get(STORE_CIPHER_BLUEPRINT)
    assert store is not None and store.game_ref == STORE_CIPHER_BLUEPRINT
    assert store.normalized_ref == "/Lotus/Types/Consumables/CipherBlueprint"
    assert registry.get(normalize_game_ref(STORE_CIPHER_BLUEPRINT)) == store
    assert registry.get(r"\Lotus\Types\StoreItems\Consumables\CipherBlueprint") == store

    # StoreItems/canonical duplicates both remain addressable; normalized lookups prefer canonical.
    forma = registry.get(FORMA)
    store_forma = registry.get(STORE_FORMA)
    assert forma is not None and store_forma is not None
    assert forma.game_ref != store_forma.game_ref
    assert forma.normalized_ref == store_forma.normalized_ref == FORMA
    assert registry.get(normalize_game_ref(STORE_FORMA)) == forma
    assert registry.get("Forma") == forma
    assert registry.lookup_by_alias("Forma") == forma


def test_alias_lookup_reports_ambiguity_and_search_ranks(registry):
    assert registry.lookup_by_alias("blueprint") is None
    assert len(registry.find_by_alias("blueprint")) > 100
    assert registry.lookup_by_alias("") is None
    assert registry.lookup_by_alias(None) is None
    assert registry.lookup_by_alias(123) is None
    assert registry.find_by_alias("") == []

    results = registry.search("Вирм Прайм", limit=10)
    assert results[0] == registry.get(WYRM_PRIME)  # exact alias first
    assert WYRM_PRIME_BLUEPRINT in {record.game_ref for record in results}
    assert registry.search("Эш", limit=100)[0] == registry.get(ASH)
    assert ORAXIA in {record.game_ref for record in registry.search("Oraxia")}
    assert WYRM_PRIME_BLUEPRINT in {
        record.game_ref for record in registry.search("чертеж вирм прайм")
    }
    assert len(registry.search("blueprint", limit=3)) == 3
    assert registry.search("blueprint", limit=0) == []
    assert registry.search("", limit=10) == []
    assert registry.search("   ", limit=10) == []
    assert registry.search("no-such-item-xyz", limit=10) == []


# --------------------------------------------------------------------------- loading / IO
def test_lazy_default_accessor_is_cached_and_offline():
    get_game_items.cache_clear()
    first = get_game_items()
    assert get_game_items() is first
    assert first.path == ASSET_PATH
    assert len(first) == EXPECTED_COUNT
    assert first.lookup_by_alias("Вирм Прайм (Чертеж)") == first.get(WYRM_PRIME_BLUEPRINT)
    get_game_items.cache_clear()


def test_load_and_lookups_do_not_write_or_touch_network(monkeypatch):
    before = ASSET_PATH.read_bytes()
    before_mtime = ASSET_PATH.stat().st_mtime_ns

    def forbid(*_args, **_kwargs):
        raise AssertionError("network access is forbidden for the offline registry")

    monkeypatch.setattr(socket, "create_connection", forbid)
    monkeypatch.setattr(urllib.request, "urlopen", forbid)

    registry = GameItemRegistry(ASSET_PATH)
    assert registry.lookup_by_alias("Чертёж: Вирм Прайм") == registry.get(WYRM_PRIME_BLUEPRINT)
    assert registry.search("Ораксия")
    assert registry.get(ASH) is not None

    assert ASSET_PATH.read_bytes() == before
    assert ASSET_PATH.stat().st_mtime_ns == before_mtime


def _minimal_item(ref: str) -> dict[str, Any]:
    return {
        "game_ref": ref,
        "en_name": "Test",
        "ru_name": "",
        "kind": "Misc",
        "type": "",
        "category": "Misc",
        "tradable": False,
        "is_blueprint": False,
        "parent_refs": [],
        "aliases": ["test"],
    }


def _write_gzip(path: Path, payload: Any) -> None:
    path.write_bytes(gzip.compress(json.dumps(payload).encode("utf-8")))


def test_missing_and_corrupt_asset_raise_clear_error(tmp_path):
    missing = tmp_path / "missing.json.gz"
    with pytest.raises(GameItemsError, match="cannot read"):
        GameItemRegistry(missing)

    corrupt = tmp_path / "corrupt.json.gz"
    corrupt.write_bytes(b"not a gzip stream")
    with pytest.raises(GameItemsError, match="corrupt"):
        GameItemRegistry(corrupt)

    no_items = tmp_path / "no_items.json.gz"
    _write_gzip(no_items, {"count": 0})
    with pytest.raises(GameItemsError, match="items"):
        GameItemRegistry(no_items)

    mismatch = tmp_path / "mismatch.json.gz"
    _write_gzip(mismatch, {"count": 2, "items": []})
    with pytest.raises(GameItemsError, match="inconsistent"):
        GameItemRegistry(mismatch)

    duplicate = tmp_path / "duplicate.json.gz"
    _write_gzip(duplicate, {"count": 2, "items": [_minimal_item("/T/A"), _minimal_item("/T/A")]})
    with pytest.raises(GameItemsError, match="duplicate"):
        GameItemRegistry(duplicate)

    invalid = tmp_path / "invalid.json.gz"
    bad_item = _minimal_item("/T/B")
    bad_item["tradable"] = "yes"
    _write_gzip(invalid, {"count": 1, "items": [bad_item]})
    with pytest.raises(GameItemsError, match="invalid"):
        GameItemRegistry(invalid)

    valid = tmp_path / "valid.json.gz"
    _write_gzip(valid, {"count": 1, "items": [_minimal_item("/T/Valid")]})
    small = GameItemRegistry(valid)
    assert len(small) == 1 and small.lookup_by_alias("test") is small.get("/T/Valid")


# --------------------------------------------------------------------------- generator
def _synthetic_sources() -> tuple[list[tuple[str, dict[str, Any]]], dict[str, Any]]:
    def frame(ref: str, name: str) -> tuple[str, dict[str, Any]]:
        return (
            "Warframes",
            {
                "uniqueName": ref,
                "name": name,
                "category": "Warframes",
                "type": "Warframe",
                "tradable": False,
            },
        )

    def component(
        ref: str, name: str, parent: str, *, tradable: bool
    ) -> tuple[str, dict[str, Any]]:
        return (
            "Components",
            {
                "uniqueName": ref,
                "name": name,
                "category": "Components",
                "tradable": tradable,
                "parentUniqueNames": [parent],
            },
        )

    sources = [
        frame("/Test/A", "Alpha Frame"),
        frame("/Test/B", "Beta Frame"),
        component("/Test/AlphaBlueprint", "Blueprint", "/Test/A", tradable=True),
        component("/Test/BetaBlueprint", "Blueprint", "/Test/B", tradable=True),
        component("/Test/AlphaChassis", "Chassis", "/Test/A", tradable=False),
        component("/Test/BetaChassis", "Chassis", "/Test/B", tradable=False),
        component("/Test/AlphaGlove", "Glove", "/Test/A", tradable=False),
        (
            "Misc",
            {
                "uniqueName": "/Test/Resource",
                "name": "Test Resource",
                "category": "Misc",
                "type": "Resource",
                "tradable": False,
            },
        ),
        (
            "Mods",
            {
                "uniqueName": "/Test/Fallbackmod",
                "name": "Fallbackmod",
                "category": "Mods",
                "type": "Mod",
                "tradable": True,
            },
        ),
    ]
    ru_i18n = {
        "/Test/A": {"name": "Альфа Фрейм"},
        "/Test/B": {"name": "Бета Фрейм"},
        "/Test/AlphaBlueprint": {"description": "no localized name"},
        "/Test/BetaBlueprint": {"name": "   "},
        "/Test/AlphaChassis": {"name": "Каркас"},
        "/Test/BetaChassis": {"name": "Каркас"},
        "/Test/AlphaGlove": {"name": "Перчатка"},
        "/Test/Resource": {"name": "Тест Ресурс"},
    }
    return sources, ru_i18n


def test_generator_builds_aliases_deterministically_without_network(builder, tmp_path):
    sources, ru_i18n = _synthetic_sources()
    stamp = "2026-01-01T00:00:00Z"
    payload = builder.build_payload(
        sources, ru_i18n, generated_at=stamp, source_sha256={"unit": "test"}
    )
    assert payload["count"] == 9
    assert payload["ru_name_count"] == 6
    assert payload["generated_at"] == stamp
    assert [item["game_ref"] for item in payload["items"]] == sorted(
        item["game_ref"] for item in payload["items"]
    )
    items = {item["game_ref"]: item for item in payload["items"]}

    blueprint = items["/Test/AlphaBlueprint"]
    assert blueprint["ru_name"] == ""
    assert {"чертеж альфа фрейм", "альфа фрейм чертеж"} <= set(blueprint["aliases"])
    assert {"alpha frame blueprint", "blueprint alpha frame"} <= set(blueprint["aliases"])

    chassis = items["/Test/AlphaChassis"]
    assert chassis["parent_refs"] == ["/Test/A"]
    for alias in (
        "альфа фрейм каркас",
        "чертеж альфа фрейм каркас",
        "альфа фрейм каркас чертеж",
        "alpha frame chassis",
        "alpha frame chassis blueprint",
        "blueprint alpha frame chassis",
    ):
        assert alias in chassis["aliases"]
    # The bare generic names remain ambiguous base aliases and are not invented as combos.
    assert "каркас" in chassis["aliases"] and "chassis" in chassis["aliases"]

    # "Glove" is a unique bare name, but parent-qualified aliases must still be generated.
    glove = items["/Test/AlphaGlove"]
    for alias in (
        "alpha frame glove",
        "alpha frame glove blueprint",
        "blueprint alpha frame glove",
        "альфа фрейм перчатка",
        "чертеж альфа фрейм перчатка",
        "альфа фрейм перчатка чертеж",
    ):
        assert alias in glove["aliases"]

    fallback = items["/Test/Fallbackmod"]
    assert fallback["ru_name"] == ""
    assert fallback["aliases"] == ["fallbackmod"]
    assert items["/Test/Resource"]["aliases"] == ["test resource", "тест ресурс"]

    # Same inputs/timestamp -> byte-identical gzip; source order must not matter.
    again = builder.build_payload(
        list(reversed(sources)), ru_i18n, generated_at=stamp, source_sha256={"unit": "test"}
    )
    assert builder.serialize_asset(payload) == builder.serialize_asset(again)

    # The synthetic asset loads through the runtime and resolves parent-qualified OCR forms.
    path = tmp_path / "synthetic.json.gz"
    path.write_bytes(builder.serialize_asset(payload))
    small = GameItemRegistry(path)
    assert small.lookup_by_alias("Чертёж: Альфа Фрейм").game_ref == "/Test/AlphaBlueprint"
    assert small.lookup_by_alias("Альфа Фрейм (Чертеж)").game_ref == "/Test/AlphaBlueprint"
    assert small.lookup_by_alias("Чертёж: Альфа Фрейм: Каркас").game_ref == "/Test/AlphaChassis"
    assert small.lookup_by_alias("Альфа Фрейм: Перчатка (Чертеж)").game_ref == "/Test/AlphaGlove"
    assert small.lookup_by_alias("каркас") is None


def test_generator_timestamp_normalization(builder):
    assert builder.normalize_generated_at("2026-01-01T03:00:00+03:00") == "2026-01-01T00:00:00Z"
    assert builder.normalize_generated_at("2026-01-01T00:00:00Z") == "2026-01-01T00:00:00Z"
    assert builder.normalize_generated_at("2026-01-01T00:00:00") == "2026-01-01T00:00:00Z"
    assert builder.normalize_generated_at(None).endswith("Z")
    with pytest.raises(ValueError):
        builder.normalize_generated_at("yesterday")


def test_normalize_en_is_separate_from_russian_homoglyph_folding():
    assert normalize_en("  Wyrm-Prime & 'Blueprint'  ") == "wyrm prime blueprint"
    assert normalize_en(None) == ""
    assert normalize_en("Ёлка") == "елка"


# --------------------------------------------------------------------------- conservative stack selector
def test_registry_stack_selector_counts_and_storeitems_duplicate_groups(registry):
    from havvframe.inventory.normalizer import is_registry_stack_item

    selected = [record for record in registry if is_registry_stack_item(record)]
    assert len(selected) == 3286
    groups: dict[str, list[GameItem]] = {}
    for record in selected:
        groups.setdefault(record.normalized_ref, []).append(record)
    assert len(groups) == 3282
    duplicate_refs = {ref for ref, group in groups.items() if len(group) > 1}
    assert duplicate_refs == {
        FORMA,
        KUVA,
        "/Lotus/Types/Items/FusionTreasures/OroFusexF",
        "/Lotus/Types/Items/MiscItems/UtilityUnlocker",
    }
    for ref in duplicate_refs:
        spellings = {record.game_ref for record in groups[ref]}
        assert ref in spellings
        assert any(
            record.game_ref != ref and "/StoreItems/" in record.game_ref
            for record in groups[ref]
        )
    # The canonical non-StoreItems record carries the human name; the duplicate
    # contributes its aliases (e.g. "orofusexf") to the same normalized ref.
    orofusex = groups["/Lotus/Types/Items/FusionTreasures/OroFusexF"]
    canonical = next(
        record for record in orofusex
        if record.game_ref == "/Lotus/Types/Items/FusionTreasures/OroFusexF"
    )
    store = next(record for record in orofusex if record is not canonical)
    assert canonical.en_name == "Ayatan Anasa Sculpture"
    assert store.en_name == "Orofusexf"
    assert "orofusexf" in store.aliases
    assert "ayatan anasa sculpture" in canonical.aliases
    # The trade-catalog / equipment / mod / arcane / relic universe is excluded.
    excluded_refs = {
        ASH,
        ALLIANCE_SET_MOD,
        "/Lotus/Upgrades/CosmeticEnhancers/Defensive/ArmourOnDamage",
        "/Lotus/Types/Game/Projections/T0VoidProjection",
        "/Lotus/Weapons/Cephalon/Primary/CephPrimary/CephPrimary",
        "/Lotus/Types/Items/MiscItems/PhotoboothTile",
        "/Lotus/Types/Challenges/Seasons/Daily/SeasonDailyCompleteMissionPrimary",
        "/Lotus/Upgrades/Mods/FusionBundles/AlertFusionBundleLarge",
        "/Lotus/Weapons/Sentients/OperatorAmplifiers/SentTrainingAmplifier/"
        "SentAmpTrainingBarrel",
    }
    selected_refs = {record.game_ref for record in selected}
    normalized_selected = {record.normalized_ref for record in selected}
    for ref in excluded_refs:
        assert ref not in selected_refs
        assert normalize_game_ref(ref) not in normalized_selected
    # Every duplicate group's canonical non-StoreItems record wins the names.
    assert {
        ref: next(r for r in groups[ref] if r.game_ref == ref).en_name
        for ref in duplicate_refs
    } == {
        FORMA: "Forma",
        KUVA: "Kuva",
        "/Lotus/Types/Items/FusionTreasures/OroFusexF": "Ayatan Anasa Sculpture",
        "/Lotus/Types/Items/MiscItems/UtilityUnlocker": "Exilus Warframe Adapter",
    }
