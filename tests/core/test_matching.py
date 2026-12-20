"""Tests for havvframe.core.matching.RewardMatcher.

The OCR strings and expected scores/statuses come from the real Windows OCR capture
of the live Meso Y2 reward/refinement screen (the non-PII cell texts live in
assets/fixtures/ocr_live_ref_cells.json): full 618-item scope gives 4 confident
matches + 2 ambiguous, while restricting to Meso Y2's 6 rewards gives 6/6 top-1.
"""
from __future__ import annotations

import json

import pytest

from havvframe.core.catalog import Catalog
from havvframe.core.matching import (
    ACCEPT_SCORE,
    AMBIGUITY_MARGIN,
    CARD_THRESHOLDS,
    DEFAULT_THRESHOLDS,
    MIN_SCORE,
    RewardMatcher,
    Thresholds,
    build_aliases,
    canonicalize,
    cosine,
    normalize,
    trigram_counts,
)

from .conftest import ASSETS

MESO_Y2_INTACT_UID = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"
MESO_Y2_SLUGS = (
    "yareli_prime_neuroptics_blueprint",
    "styanax_prime_chassis_blueprint",
    "daikyu_prime_upper_limb",
    "lex_prime_blueprint",
    "bronco_prime_receiver",
    "gyre_prime_systems_blueprint",
)

# (assembled real OCR text, expected slug, full-scope status, full-scope top score,
#  full-scope top slug, full-scope margin, restricted status, restricted score, restricted margin)
REAL_OCR_CELLS = (
    ("Чертё: Джайра Прайм: Система", "gyre_prime_systems_blueprint", "match", 95.48,
     "gyre_prime_systems_blueprint", 10.77, "match", 95.48, 24.92),
    ("Че тёж: Лекс Прайм", "lex_prime_blueprint", "match", 90.0,
     "lex_prime_blueprint", 8.85, "match", 90.0, 18.09),
    ("Бронко Прайм: Приёмник", "bronco_prime_receiver", "exact", 100.0,
     "bronco_prime_receiver", 100.0, "exact", 100.0, 100.0),
    ("айкю Прайм: Верхнее Плечо", "daikyu_prime_upper_limb", "match", 96.54,
     "daikyu_prime_upper_limb", 13.68, "match", 96.54, 29.67),
    ("ртё Стинбкслрайм: Каркас", "styanax_prime_chassis_blueprint", "ambiguous", 75.81,
     "styanax_prime_chassis_blueprint", 1.39, "ambiguous", 75.81, 29.5),
    ("теж: Прайм: Нейрооптика", "yareli_prime_neuroptics_blueprint", "ambiguous", 86.11,
     "ash_prime_neuroptics_blueprint", 0.41, "match", 83.21, 14.67),
)

# Clean card strings from the screenshot ground truth (in-game RU format).
CLEAN_CARDS = (
    ("Чертёж: Джайра Прайм: Система", "gyre_prime_systems_blueprint"),
    ("Чертёж: Лекс Прайм", "lex_prime_blueprint"),
    ("Бронко Прайм: Приёмник", "bronco_prime_receiver"),
    ("Дайкю Прайм: Верхнее Плечо", "daikyu_prime_upper_limb"),
    ("Чертёж: Стинакс Прайм: Каркас", "styanax_prime_chassis_blueprint"),
    ("Чертёж: Ярели Прайм: Нейрооптика", "yareli_prime_neuroptics_blueprint"),
)


@pytest.fixture(scope="module")
def matcher(catalog: Catalog) -> RewardMatcher:
    return RewardMatcher(catalog)


@pytest.fixture(scope="module")
def meso_pool(catalog: Catalog) -> list[dict]:
    return catalog.reward_pool([MESO_Y2_INTACT_UID])


# --------------------------------------------------------------------------- normalisation
def test_normalize_and_canonicalize():
    assert normalize("Чертёж: Джайра Прайм: Система") == "чертеж джайра прайм система"
    assert normalize("Джайра Прайм: Система (Чертеж)") == "джайра прайм система чертеж"
    assert canonicalize("Чертёж: Джайра Прайм: Система") == "джайра прайм система"
    assert canonicalize("Джайра Прайм: Система (Чертеж)") == "джайра прайм система"
    assert canonicalize("чертеж джайра прайм система") == "джайра прайм система"
    assert canonicalize("Чертёж: Форма") == canonicalize("Форма (Чертеж)") == "форма"
    assert canonicalize("Чертеж Формы") == "формы"  # handled by the extra alias, not the core
    assert canonicalize("Чертёж: Адаптер Эксилус для оружия") == "адаптер эксилус для оружия"
    assert canonicalize("") == "" and canonicalize(None) == ""

    # Latin OCR look-alikes are folded to Cyrillic (only the mapped letters); punctuation/ё are normalised
    assert normalize("A B C E H K M O P T X Y") == "а в с е н к м о р т х у"
    assert normalize("a c e o p x y k m t h") == "а с е о р х у к м т н"
    assert normalize("ЁЖИК,  тест!") == "ежик тест"
    assert normalize(None) == "" and normalize(123) == "123"


def test_canonicalize_strips_quantity_prefix_on_special_rewards():
    # live 2026-12-20 14:48: the Kuva card reads "1 200 X Кува"; OCR gave "200 Х Кува"
    assert canonicalize("200 Х Кува") == "кува"
    assert canonicalize("1 200 Х Кува") == "кува"
    assert canonicalize("1 200 X Кува") == "кува"
    assert canonicalize("1200x Kuva") == "кuvа"  # latin letters folded to Cyrillic look-alikes
    # ordinary names and "1200 Кува" (no X) keep their text
    assert canonicalize("Кува") == "кува"
    assert canonicalize("1200 Кува") == "1200 кува"
    assert canonicalize("Чертёж: Бёрстон Прайм") == "берстон прайм"


@pytest.mark.parametrize("text", ["200 Х Кува", "1 200 Х Кува", "1200x Kuva"])
def test_kuva_quantity_card_matches_special_reward_in_requiem_pool(
    matcher: RewardMatcher, catalog: Catalog, text: str
):
    # The T5 "Immortal" (Requiem) relic pool contains the Kuva special reward.
    uid = "/Lotus/Types/Game/Projections/T5VoidProjectionImmortalDGold"
    pool = catalog.reward_pool([uid])
    res = matcher.match(text, pool=pool, accept=CARD_THRESHOLDS)
    assert res.status == "exact"
    assert res.score == 100.0
    assert res.item is not None and res.item["id"] == "__special_kuva"
    assert res.item["ru_name"] == "Кува"


def test_trigram_and_cosine_helpers():
    grams = trigram_counts("джайра")
    assert sum(grams.values()) == len(" джайра ") - 3 + 1
    assert cosine(grams, grams) == pytest.approx(1.0)
    assert cosine(grams, trigram_counts("")) == 0.0
    assert cosine(trigram_counts(""), trigram_counts("")) == 0.0


def test_build_aliases_for_blueprint_and_special_rewards(catalog: Catalog):
    gyre = catalog.get_item_by_slug("gyre_prime_systems_blueprint")
    aliases = build_aliases(gyre)
    assert "чертеж джайра прайм система" in aliases
    assert "джайра прайм система чертеж" in aliases
    assert aliases == sorted(aliases, key=len, reverse=True)
    assert len(aliases) == len(set(aliases))

    bronco = catalog.get_item_by_slug("bronco_prime_receiver")
    assert "бронко прайм приемник" in build_aliases(bronco)
    assert all("чертеж" not in alias for alias in build_aliases(bronco))

    forma = catalog.get_item("__special_forma_blueprint")
    forma_aliases = build_aliases(forma)
    assert {"форма", "чертеж форма", "форма чертеж", "чертеж формы", "формы"} <= set(forma_aliases)
    kuva = build_aliases(catalog.get_item("__special_kuva"))
    assert {"кува", "1200 кува", "кува 1200"} <= set(kuva)


# --------------------------------------------------------------------------- real OCR benchmark
@pytest.mark.parametrize("cell", REAL_OCR_CELLS, ids=[c[0] for c in REAL_OCR_CELLS])
def test_real_ocr_full_scope_reproduces_benchmark(matcher: RewardMatcher, cell):
    text, expected_slug, status, top_score, top_slug, top_margin = cell[:6]
    res = matcher.match(text)
    assert res.status == status
    assert res.item is not None
    assert res.item["slug"] == top_slug
    assert res.item_id == res.item["id"]
    assert res.score == pytest.approx(top_score, abs=0.01)
    assert res.margin == pytest.approx(top_margin, abs=0.01)
    assert res.candidates and res.candidates[0]["slug"] == top_slug
    assert res.candidates[0]["score"] == pytest.approx(res.score, abs=0.01)
    assert res.normalized == normalize(text)
    assert res.text == text
    assert res.ok == (status in ("exact", "match"))
    if status == "exact":
        assert res.score == 100.0 and res.margin == 100.0


@pytest.mark.parametrize("cell", REAL_OCR_CELLS, ids=[c[0] for c in REAL_OCR_CELLS])
def test_real_ocr_restricted_to_meso_y2_pool_gives_6_of_6_top1(
    matcher: RewardMatcher, meso_pool: list[dict], cell
):
    text, expected_slug = cell[0], cell[1]
    _full_status, _full_score, _full_slug, _full_margin, status, score, margin = cell[2:]
    res = matcher.match(text, pool=meso_pool)
    assert res.item is not None
    assert res.item["slug"] == expected_slug  # top-1 is correct for all six cells
    assert res.status == status
    assert res.score == pytest.approx(score, abs=0.01)
    assert res.margin == pytest.approx(margin, abs=0.01)
    assert {c["slug"] for c in res.candidates} <= set(MESO_Y2_SLUGS)
    assert len(res.candidates) <= 6
    assert res.candidates == sorted(res.candidates, key=lambda c: c["score"], reverse=True)


def test_real_ocr_cell5_becomes_match_with_slightly_lower_accept_threshold(
    matcher: RewardMatcher, meso_pool: list[dict]
):
    text = "ртё Стинбкслрайм: Каркас"
    assert matcher.match(text, pool=meso_pool).status == "ambiguous"  # 75.81 < 78.0
    for accept in (74.0, 74, (74.0, 4.0), Thresholds(accept=74.0), {"accept": 74.0}):
        res = matcher.match(text, pool=meso_pool, accept=accept)
        assert res.status == "match", accept
        assert res.item["slug"] == "styanax_prime_chassis_blueprint"
        assert res.score == pytest.approx(75.81, abs=0.01)


# --------------------------------------------------------------------------- clean cards
@pytest.mark.parametrize(("text", "slug"), CLEAN_CARDS)
def test_clean_card_lines_match_exactly(matcher: RewardMatcher, text: str, slug: str):
    res = matcher.match(text)
    assert res.status == "exact"
    assert res.item["slug"] == slug
    assert res.score == 100.0 and res.margin == 100.0
    assert [c["slug"] for c in res.candidates] == [slug]
    card = matcher.match_card(text)
    assert card.status == "exact" and card.item["slug"] == slug
    assert matcher.match(text, accept=(92.0, 5.0)).item["slug"] == slug


@pytest.mark.parametrize(
    ("text", "slug"),
    [
        ("Чертёж: Форма", "__special_forma_blueprint"),
        ("Форма", "__special_forma_blueprint"),
        ("Чертеж Формы", "__special_forma_blueprint"),
        ("Форма (Чертеж)", "__special_forma_blueprint"),
        ("Чертёж: Адаптер Эксилус для оружия", "__special_exilus_weapon_adapter_blueprint"),
        ("Адаптер Эксилус для оружия (Чертеж)", "__special_exilus_weapon_adapter_blueprint"),
        ("Кува", "__special_kuva"),
        ("1200X Kuva", "__special_kuva"),
        ("1200 Кува", "__special_kuva"),
        ("Осколок разлома", "__special_riven_sliver"),
        ("Riven Sliver", "__special_riven_sliver"),
    ],
)
def test_special_reward_aliases_and_market_format(matcher: RewardMatcher, text: str, slug: str):
    res = matcher.match(text)
    assert res.status == "exact"
    assert res.item_id == slug
    assert res.item["in_market"] is False


def test_market_format_with_blueprint_suffix_is_exact(matcher: RewardMatcher):
    for slug in ("gyre_prime_systems_blueprint", "lex_prime_blueprint", "chroma_prime_chassis_blueprint"):
        item = matcher.catalog.get_item_by_slug(slug)
        res = matcher.match(item["ru_name"])  # "... (Чертеж)"
        assert res.status == "exact" and res.item_id == item["id"]


def test_every_reward_self_matches_exactly_in_both_ru_formats(catalog: Catalog, matcher: RewardMatcher):
    """All 618 rewards: Market RU name and in-game "Чертёж: <core>" both resolve exactly."""
    failures: list[str] = []
    for item in catalog.all_rewards():
        ru = item["ru_name"]
        res = matcher.match(ru)
        if res.status != "exact" or res.item_id != item["id"]:
            failures.append(f"{item['slug']}: market name -> {res.status}")
        in_game = ru
        if item["is_blueprint"] and ru.endswith(" (Чертеж)"):
            in_game = "Чертёж: " + ru[: -len(" (Чертеж)")]
        res2 = matcher.match(in_game)
        if res2.status != "exact" or res2.item_id != item["id"]:
            failures.append(f"{item['slug']}: in-game name -> {res2.status}")
    assert failures == []


def test_canonicalize_is_idempotent_on_all_reward_names(catalog: Catalog):
    for item in catalog.all_rewards():
        ru = item["ru_name"]
        assert canonicalize(normalize(ru)) == canonicalize(ru), item["slug"]
        assert canonicalize(ru)  # never empty for a reward name


# --------------------------------------------------------------------------- negatives
@pytest.mark.parametrize(
    "text",
    [
        "Награды",
        "ПОИСК...",
        "Возможные награды",
        "МЕЗО ЭРА",
        "УЛУЧШИТЬ РЕЛИКВИЮ",
        "СОБРАНО 41/206 СИЯЮЩИХ 1/206",
        "Обычная",
        "Необычная",
        "Редкая",
        "Сияющая",
        "Бесподобная",
        "Получено",
        "Пропустить",
        "Выберите награду",
        "Реликвия Мезо Y2",
    ],
)
def test_ui_noise_is_rejected_as_none(matcher: RewardMatcher, text: str):
    res = matcher.match(text)
    assert res.status == "none"
    assert res.item is None
    assert res.score < MIN_SCORE
    assert not res.ok
    assert matcher.match_card(text).status == "none"


def test_weak_ui_negative_is_ambiguous_not_accepted(matcher: RewardMatcher):
    # "Нетронутая" (relic tier label) scores 66.85: above reject threshold, below accept.
    res = matcher.match("Нетронутая")
    assert res.status == "ambiguous"
    assert res.score == pytest.approx(66.85, abs=0.01)
    assert not res.ok
    assert res.item is not None and res.item["slug"] == "netra"
    assert matcher.match_card("Нетронутая").status == "ambiguous"
    assert matcher.match("Нетронутая", min_score=70.0).status == "none"
    assert matcher.match("Нетронутая", min_score=70.0).item is None


def test_empty_input_gives_none_without_candidates(matcher: RewardMatcher):
    for text in ("", "   ", None, "\t\n"):
        res = matcher.match(text)
        assert res.status == "none"
        assert res.item is None and res.candidates == []
        assert res.score == 0.0 and res.margin == 0.0
        assert res.item_id is None and res.best is None


# --------------------------------------------------------------------------- thresholds
def test_default_thresholds_and_thresholds_dataclass():
    assert ACCEPT_SCORE == 78.0 and MIN_SCORE == 60.0 and AMBIGUITY_MARGIN == 4.0
    assert DEFAULT_THRESHOLDS == Thresholds(accept=78.0, min_score=60.0, margin=4.0)
    assert CARD_THRESHOLDS == Thresholds(accept=92.0, min_score=60.0, margin=5.0)


def test_accept_overrides(catalog: Catalog, matcher: RewardMatcher):
    cell2 = "Че тёж: Лекс Прайм"  # full scope: match, 90.0
    assert matcher.match(cell2).status == "match"
    strict = matcher.match(cell2, accept=(92.0, 5.0))
    assert strict.status == "ambiguous" and strict.item["slug"] == "lex_prime_blueprint"
    assert matcher.match(cell2, accept=92.0).status == "ambiguous"
    assert matcher.match(cell2, accept=92.0, margin=5.0).status == "ambiguous"
    assert matcher.match_card(cell2).status == "ambiguous"

    cell1 = "Чертё: Джайра Прайм: Система"  # full scope: 95.48, margin 10.77
    assert matcher.match(cell1).status == "match"
    assert matcher.match(cell1, margin=20.0).status == "ambiguous"
    assert matcher.match(cell1, accept=96.0).status == "ambiguous"
    assert matcher.match(cell1, accept=95.0, margin=10.0).status == "match"

    # exact hits ignore thresholds (score 100)
    for accept in (99.0, (99.0, 10.0), CARD_THRESHOLDS):
        res = matcher.match("Бронко Прайм: Приёмник", accept=accept)
        assert res.status == "exact" and res.score == 100.0

    # a strict call must not leak into the next default call
    assert matcher.match(cell2).status == "match"


def test_constructor_thresholds_and_other_accept_shapes(catalog: Catalog):
    strict = RewardMatcher(catalog, thresholds=CARD_THRESHOLDS)
    assert strict.match("Че тёж: Лекс Прайм").status == "ambiguous"
    assert strict.match("Бронко Прайм: Приёмник").status == "exact"

    lenient = RewardMatcher(catalog, accept_score=74.0)
    pool = catalog.reward_pool([MESO_Y2_INTACT_UID])
    res = lenient.match("ртё Стинбкслрайм: Каркас", pool=pool)
    assert res.status == "match" and res.item["slug"] == "styanax_prime_chassis_blueprint"
    assert res.candidates[0]["score"] == pytest.approx(75.81, abs=0.01)

    no_min = RewardMatcher(catalog, min_score=10.0)
    assert no_min.match("Награды").status in ("ambiguous", "match")

    assert strict.accept_score == 92.0 and strict.min_score == 60.0 and strict.ambiguity_margin == 5.0
    assert lenient.accept_score == 74.0 and lenient.min_score == 60.0 and lenient.ambiguity_margin == 4.0


# --------------------------------------------------------------------------- pool handling
def test_pool_accepts_dicts_ids_slugs_refs_and_generators(catalog: Catalog, matcher: RewardMatcher, meso_pool):
    text = "теж: Прайм: Нейрооптика"  # full scope top1 is wrong (ash...); restricted -> yareli
    assert matcher.match(text).item["slug"] == "ash_prime_neuroptics_blueprint"

    forms = [
        meso_pool,
        [item["id"] for item in meso_pool],
        [item["slug"] for item in meso_pool],
        [item["game_ref"] for item in meso_pool],
        [MESO_Y2_INTACT_UID],
        MESO_Y2_INTACT_UID,
        (item for item in meso_pool),
    ]
    for pool in forms:
        res = matcher.match(text, pool=pool)
        assert res.item["slug"] == "yareli_prime_neuroptics_blueprint", type(pool)
        assert res.status == "match"
        assert {c["slug"] for c in res.candidates} <= set(MESO_Y2_SLUGS)

    single = matcher.match(text, pool=meso_pool[0])
    assert {c["slug"] for c in single.candidates} <= set(MESO_Y2_SLUGS)


def test_empty_or_unknown_pool_falls_back_to_full_reward_scope(catalog: Catalog, matcher: RewardMatcher):
    text = "теж: Прайм: Нейрооптика"
    for pool in ([], (), ["totally-unknown"], "totally-unknown", [{"id": "unknown"}]):
        res = matcher.match(text, pool=pool)
        assert res.item["slug"] == "ash_prime_neuroptics_blueprint", pool
        assert res.status == "ambiguous"


def test_pool_restricts_candidates_and_respects_limit(catalog: Catalog, matcher: RewardMatcher, meso_pool):
    res = matcher.match("ртё Стинбкслрайм: Каркас", pool=meso_pool)
    assert [c["slug"] for c in res.candidates][0] == "styanax_prime_chassis_blueprint"
    assert len(res.candidates) == 5  # default candidate limit
    all_six = matcher.match("ртё Стинбкслрайм: Каркас", pool=meso_pool, limit=10)
    assert len(all_six.candidates) == 6
    assert {c["slug"] for c in all_six.candidates} == set(MESO_Y2_SLUGS)

    limited = matcher.match("ртё Стинбкслрайм: Каркас", pool=meso_pool, limit=2)
    assert len(limited.candidates) == 2
    assert limited.candidates[0]["slug"] == "styanax_prime_chassis_blueprint"
    assert limited.score == pytest.approx(75.81, abs=0.01)
    assert limited.margin == pytest.approx(29.5, abs=0.01)  # margin is top1-top2, not affected by limit

    # margin is confidence (top1 - top2 of the searched scope), independent of the candidate limit
    one = matcher.match("Чертё: Джайра Прайм: Система", limit=1)
    assert len(one.candidates) == 1
    assert one.margin == pytest.approx(10.77, abs=0.01)
    assert one.status == "match"


def test_candidate_shape_and_result_helpers(catalog: Catalog, matcher: RewardMatcher):
    res = matcher.match("Чертё: Джайра Прайм: Система")
    assert res.ok and res.best is res.item
    top = res.candidates[0]
    for key in ("id", "item_id", "slug", "ru_name", "score", "wratio", "trigram", "tags", "game_ref"):
        assert key in top, key
    assert top["item_id"] == top["id"] == res.item["id"]
    assert top["slug"] == "gyre_prime_systems_blueprint"
    assert top["score"] == pytest.approx(95.48, abs=0.01)
    assert top["wratio"] == pytest.approx(98.11, abs=0.01)
    assert top["trigram"] == pytest.approx(90.58, abs=0.01)
    assert isinstance(top["tags"], list)
    # score = 0.65 * WRatio + 0.35 * trigram
    assert top["score"] == pytest.approx(0.65 * top["wratio"] + 0.35 * top["trigram"], abs=0.02)

    exact = matcher.match("Бронко Прайм: Приёмник")
    assert len(exact.candidates) == 1
    assert exact.candidates[0]["slug"] == "bronco_prime_receiver"
    assert exact.candidates[0]["score"] == 100.0

    none = matcher.match("Награды")
    assert none.status == "none" and none.item is None and none.best is None
    assert none.item_id is None
    assert none.candidates  # top candidates are still reported for diagnostics
    assert none.score == pytest.approx(49.38, abs=0.01)


def test_matcher_indexes_exactly_the_618_reward_items(catalog: Catalog, matcher: RewardMatcher):
    rewards = catalog.all_rewards()
    assert len(rewards) == 618
    assert len(matcher.indexed_reward_ids) == 618
    assert set(matcher.indexed_reward_ids) == {item["id"] for item in rewards}
    # Non-reward set names are not aliases (research §5.4 notes they may still fuzzy-match
    # a blueprint - the HUD only ever matches reward cards, so this is accepted).
    non_reward = catalog.get_item_by_slug("chroma_prime_set")
    assert non_reward is not None and non_reward["is_reward"] == 0
    assert matcher.match(non_reward["ru_name"]).status != "exact"


def test_match_does_not_mutate_matcher_state(catalog: Catalog, matcher: RewardMatcher, meso_pool):
    before_pool_slugs = {c["slug"] for c in matcher.match("ртё Стинбкслрайм: Каркас", pool=meso_pool).candidates}
    first = matcher.match("Чертё: Джайра Прайм: Система")
    first.item["ru_name"] = "mutated"
    first.candidates[0]["ru_name"] = "mutated"
    after = matcher.match("Чертё: Джайра Прайм: Система")
    assert after.item["ru_name"] == "Джайра Прайм: Система (Чертеж)"
    assert after.candidates[0]["ru_name"] == "Джайра Прайм: Система (Чертеж)"
    later_pool_slugs = {c["slug"] for c in matcher.match("ртё Стинбкслрайм: Каркас", pool=meso_pool).candidates}
    assert later_pool_slugs == before_pool_slugs


def test_ocr_cells_json_matches_expectations():
    """Sanity: the hard-coded cells above are the research fixture cells (up to spacing)."""
    data = json.loads((ASSETS / "fixtures" / "ocr_live_ref_cells.json").read_text(encoding="utf-8"))
    by_cell = {cell["cell"]: cell for cell in data["assembled_cells"]}
    assert len(by_cell) == 6
    assert {cell["expected_slug"] for cell in by_cell.values()} == set(MESO_Y2_SLUGS)
    assert {normalize(cell["ocr_text"]) for cell in by_cell.values()} == {
        normalize(cell[0]) for cell in REAL_OCR_CELLS
    }

# --------------------------------------------------------------------------- 0.2.4: live Tesseract read
def test_tesseract_yo_fold_orthos_prime_handle(matcher: RewardMatcher):
    """Live friend log 17:58: Tesseract read «Ортос Праим: Рукоять» (й→и) -> 91.05 ambiguous.

    Folded exact-alias keys turn it into an exact match (100) without touching the
    fuzzy path (the research benchmark numbers stay the same).
    """
    res = matcher.match("Ортос Праим: Рукоять")
    assert res.status == "exact" and res.score == 100.0 and res.margin == 100.0
    assert res.item["slug"] == "orthos_prime_handle"
    assert matcher.match("{ Ортос Праим: Рукоять").item["slug"] == "orthos_prime_handle"
    assert matcher.match("Ортос Прайм: Рукоять").status == "exact"
    assert matcher.match("абракадабра щщщ").status == "none"
