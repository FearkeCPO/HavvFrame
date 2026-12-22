"""OCR + fuzzy matching on the three reference screens (4/4 top-1) and resolver paths."""
from __future__ import annotations

import functools
import time

import numpy as np
import pytest
from PIL import Image

from havvframe.core.models import RewardCard
from havvframe.vision.items import normalize_game_ref
from havvframe.vision.ocr import OcrResult, TesseractOcr, WindowsOcr, join_ocr_lines, preprocess_card
from havvframe.vision.reward_parser import RewardRecognizer
from havvframe.vision.screen import ScreenLayout
from _vision_fixtures import (  # noqa: F401  (pytest fixtures + constants)
    FIXTURE_GT,
    FIXTURES_DIR,
    core_components,
    fallback_components,
    fallback_recognizer,
    live_screens,
)

U = "reward_user_0324.png"
R1 = "reward_live_R1.jpg"
R2 = "reward_live_R2.jpg"

GYRE_SYSTEMS_ID = "6939aa455d9ebda239125d29"
GYRE_SYSTEMS_REF = "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"
CORINTH_REF = "/Lotus/StoreItems/Types/Recipes/Weapons/WeaponParts/CorinthPrimeReceiver"


OCR_UNAVAILABLE_REASON = (
    "Russian OCR engine unavailable: neither Windows OCR (ru-RU) nor Tesseract (rus) is available"
)


def _has_russian_ocr() -> bool:
    """True when at least one real Russian OCR engine is usable on this machine.

    Hosted CI runners have no Windows ru-RU language pack and no gitignored
    ``assets/tesseract`` bundle, so the OCR-dependent tests are skipped there.
    """
    try:
        if WindowsOcr.is_available("ru-RU"):
            return True
    except Exception:  # noqa: BLE001 - a broken WinRT probe must not fail the run
        pass
    try:
        return bool(TesseractOcr.is_available())
    except Exception:  # noqa: BLE001
        return False


def _requires_russian_ocr(func):
    """Skip an OCR-dependent test when no Russian OCR engine is available.

    A runtime wrapper rather than ``pytest.mark.skipif``: skipif marks are
    evaluated in ``pytest_runtest_setup`` before fixtures are set up, so they
    cannot observe test-time monkeypatching of the OCR availability probes.
    This check runs inside the test call, after all fixtures (and after an
    autouse simulation fixture, if any) have been applied.
    """

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        if not _has_russian_ocr():
            pytest.skip(OCR_UNAVAILABLE_REASON)
        return func(*args, **kwargs)

    return wrapper


# --------------------------------------------------------------------------- fixtures 4/4
@pytest.mark.parametrize("fname", [U, R1, R2])
@_requires_russian_ocr
def test_fixture_recognized_4_of_4_top1(fallback_recognizer, fname):
    cards = fallback_recognizer.recognize(image=FIXTURES_DIR / fname)
    truth = FIXTURE_GT[fname]
    assert len(cards) == 4
    assert [c.index for c in cards] == [0, 1, 2, 3]
    for card, expected in zip(cards, truth):
        assert card.status == "ok", f"{fname} card {card.index}: {card.status} raw={card.raw_text!r}"
        assert card.ru_name == expected, f"{fname} card {card.index}: got {card.ru_name!r}"
        assert card.item_id, f"{fname} card {card.index}: item_id missing"
        assert card.score >= 92.0 and card.margin >= 5.0
        assert card.raw_text, "raw OCR text must be kept for diagnostics"
        assert card.quote is None and card.marks is None
        assert card.candidates and card.candidates[0]["item_id"] == card.item_id
    run = fallback_recognizer.last_run
    assert run["layout_supported"] is True
    assert run["layout_warning"] == ""
    assert len(run["cards"]) == 4
    assert all(c["chosen_variant"] == "mask" for c in run["cards"]), "clean frames use the fast path"
    assert run["ocr_ms"] > 0 and run["elapsed_ms"] > 0


@pytest.mark.parametrize("fname", [U, R1, R2])
@_requires_russian_ocr
def test_core_backend_matches_fallback(core_components, fallback_recognizer, fname):
    rec = RewardRecognizer(core_components.catalog, core_components.matcher)
    core_cards = rec.recognize(image=FIXTURES_DIR / fname)
    fb_cards = fallback_recognizer.recognize(image=FIXTURES_DIR / fname)
    assert [c.status for c in core_cards] == ["ok"] * 4
    assert [c.ru_name for c in core_cards] == [c.ru_name for c in fb_cards] == FIXTURE_GT[fname]
    assert [c.item_id for c in core_cards] == [c.item_id for c in fb_cards]
    # Core catalog enriches matched items with ducats (through candidates/catalog).
    assert core_components.catalog.get_item(core_cards[0].item_id)["ducats"] is not None


def test_core_backend_with_relic_pool(core_components, live_screens):
    """dev-core RewardMatcher.match(text, pool=...) accepts the catalog reward pool."""
    rec = RewardRecognizer(core_components.catalog, core_components.matcher)
    uids = live_screens["pools"][0]
    cards = rec.recognize(image=FIXTURES_DIR / R1, pool=uids)
    assert [c.status for c in cards] == ["ok"] * 4
    assert [c.ru_name for c in cards] == FIXTURE_GT[R1]
    assert rec.last_run["pool_size"] == 21
    # And the local reward override goes through the core Catalog.find_item_by_game_ref.
    cards2 = rec.recognize(image=FIXTURES_DIR / U, local_item=GYRE_SYSTEMS_REF)
    assert cards2[0].is_local_player and cards2[3].is_local_player
    assert rec.last_run.get("local_override") is None


@_requires_russian_ocr
def test_rare_forma_and_non_tradable_items_match(fallback_recognizer):
    cards = fallback_recognizer.recognize(image=FIXTURES_DIR / R2)
    forma = cards[2]
    assert forma.status == "ok"
    assert forma.ru_name == "Чертёж: Форма"
    assert forma.item_id == "__special_forma_blueprint"
    assert forma.slug is None


# --------------------------------------------------------------------------- pool
@pytest.mark.parametrize(("fname", "screen_idx"), [(R1, 0), (R2, 1), (U, 2)])
def test_relic_pool_from_live_log_screen(fallback_recognizer, fallback_components, live_screens, fname, screen_idx):
    """Relic uids collected by the state machine -> catalog.reward_pool -> recognizer(pool=...)."""
    uids = live_screens["pools"][screen_idx]
    cards = fallback_recognizer.recognize(image=FIXTURES_DIR / fname, pool=uids)
    assert [c.status for c in cards] == ["ok"] * 4
    assert [c.ru_name for c in cards] == FIXTURE_GT[fname]
    run = fallback_recognizer.last_run
    assert run["pool_size"] and 6 <= run["pool_size"] <= 24
    # Every reward on this screen is inside the drop table of the logged relics.
    pool_ids = {it["id"] for it in fallback_components.catalog.reward_pool(uids)}
    assert all(c.item_id in pool_ids for c in cards)


def test_pool_restricts_fallback_matcher(fallback_components):
    cat, matcher = fallback_components.catalog, fallback_components.matcher
    r2_uids = [
        "/Lotus/Types/Game/Projections/T2VoidProjectionOctaviaPrimeABronze",
        "/Lotus/Types/Game/Projections/T2VoidProjectionGyrePrimeABronze",
        "/Lotus/Types/Game/Projections/T2VoidProjectionGyrePrimeEBronze",
    ]
    r2_pool = cat.reward_pool(r2_uids)
    hit = matcher.match("Коринф Прайм: Приёмник", pool=r2_pool)
    assert hit.status in ("exact", "match") and hit.item["ru_name"] == "Коринф Прайм: Приёмник"
    assert hit.score >= 92 and hit.margin >= 5
    # The Gyre-systems reward is not in the R2 drop table -> the pool must exclude it.
    miss = matcher.match("Чертёж: Джайра Прайм: Система", pool=r2_pool)
    assert miss.item is None or miss.item["id"] != GYRE_SYSTEMS_ID


def test_fallback_matcher_exact_and_negative(fallback_components):
    matcher = fallback_components.matcher
    hit = matcher.match("Чертёж: Джайра Прайм: Система")
    assert hit.status == "exact" and hit.item["id"] == GYRE_SYSTEMS_ID
    assert hit.score == 100.0 and hit.margin == 100.0
    assert matcher.match("Чертёж: Джайра Прайм: Система (Чертеж)").item["id"] == GYRE_SYSTEMS_ID
    assert matcher.match("Чертёж: Форма").item["id"] == "__special_forma_blueprint"
    assert matcher.match("").status == "none"
    garbage = matcher.match("абракадабра щщщ")
    assert garbage.status == "none" and garbage.item is None


# --------------------------------------------------------------------------- local reward
@_requires_russian_ocr
def test_local_reward_marks_local_cards_without_override(fallback_recognizer):
    cards = fallback_recognizer.recognize(image=FIXTURES_DIR / U, local_item=GYRE_SYSTEMS_REF)
    assert [c.status for c in cards] == ["ok"] * 4
    # Local player is card 0; the duplicate Gyre Systems on card 3 is also marked.
    assert [c.is_local_player for c in cards] == [True, False, False, True]
    assert fallback_recognizer.last_run.get("local_override") is None
    assert fallback_recognizer.last_run.get("local_matched_first") is True
    assert cards[0].ru_name == "Джайра Прайм: Система (Чертеж)"


@_requires_russian_ocr
def test_local_reward_log_wins_over_disagreeing_ocr(fallback_recognizer):
    # The OCR of card 0 reads Gyre Prime Systems, but EE.log says Corinth Prime Receiver.
    cards = fallback_recognizer.recognize(image=FIXTURES_DIR / U, local_item=CORINTH_REF)
    first = cards[0]
    assert first.status == "ok"
    assert first.ru_name == "Коринф Прайм: Приёмник"
    assert first.is_local_player is True
    assert first.score == 100.0 and first.margin == 100.0
    assert first.candidates[0]["warning"] == "ocr_mismatch"
    assert first.candidates[0]["ocr_item_id"] == GYRE_SYSTEMS_ID
    diag = fallback_recognizer.last_run
    assert diag["local_override"]["item_id"] == GYRE_SYSTEMS_ID
    assert diag["local_override"]["local_item_id"] != GYRE_SYSTEMS_ID
    assert diag["local_matched_first"] is False
    # Other cards are untouched (card 1/2 keep their OCR matches).
    assert cards[1].ru_name == "Бёрстон Прайм (Чертеж)"
    assert cards[2].ru_name == "Акбронко Прайм (Чертеж)"
    assert not any(c.is_local_player for c in cards[1:])


@_requires_russian_ocr
def test_unknown_local_reward_path_never_overrides_ocr(fallback_recognizer):
    cards = fallback_recognizer.recognize(
        image=FIXTURES_DIR / U,
        local_item="/Lotus/StoreItems/Types/Recipes/WarframeRecipes/SomeFutureBlueprintXYZ",
    )
    assert cards[0].ru_name == "Джайра Прайм: Система (Чертеж)"
    assert cards[0].is_local_player is True
    assert fallback_recognizer.last_run.get("local_override") is None
    assert fallback_recognizer.last_run.get("local_matched_first") is False


def test_normalize_game_ref():
    assert normalize_game_ref(GYRE_SYSTEMS_REF) == "/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"
    assert normalize_game_ref("/Lotus/Types/Recipes/Weapons/WeaponParts/CorinthPrimeReceiver?x=1") == (
        "/Lotus/Types/Recipes/Weapons/WeaponParts/CorinthPrimeReceiver"
    )
    assert normalize_game_ref("") == ""


# --------------------------------------------------------------------------- retry / low confidence
class _FakeOcr:
    """Feeds canned OCR results to the recognizer in call order."""

    def __init__(self, results):
        self._results = list(results)
        self.calls = []

    def recognize(self, image, variant="mask"):
        self.calls.append(variant)
        lines = self._results.pop(0)
        return OcrResult(text=join_ocr_lines(lines), lines=list(lines), elapsed_ms=1.0, variant=variant)


def test_low_confidence_card_is_retried_with_next_variant(fallback_components):
    rec = RewardRecognizer(fallback_components.catalog, fallback_components.matcher)
    fake = _FakeOcr([
        ["Абракадабра"],                  # card 0, mask   -> no match at all
        ["Чертёж: Джайра Прайм", "Система"],  # card 0, mask3 -> ok
        ["Чертёж: Бёрстон Прайм"],        # card 1, mask
        ["Чертёж: Акбронко", "Прайм"],    # card 2, mask
        ["Чертёж: Джайра Прайм", "Система"],  # card 3, mask
    ])
    rec.ocr = fake
    cards = rec.recognize(image=FIXTURES_DIR / U)
    assert [c.status for c in cards] == ["ok"] * 4
    assert [c.ru_name for c in cards] == FIXTURE_GT[U]
    assert fake.calls == ["mask", "mask3", "mask", "mask", "mask"]
    d0 = rec.last_run["cards"][0]
    assert len(d0["attempts"]) == 2
    assert d0["attempts"][0]["variant"] == "mask" and d0["attempts"][0]["status"] == "unknown"
    assert d0["attempts"][1]["variant"] == "mask3" and d0["attempts"][1]["status"] == "ok"
    assert d0["chosen_variant"] == "mask3"
    assert all(len(rec.last_run["cards"][i]["attempts"]) == 1 for i in (1, 2, 3))


def test_all_variants_bad_yields_unknown(fallback_components):
    rec = RewardRecognizer(fallback_components.catalog, fallback_components.matcher)
    fake = _FakeOcr(
        [["Абракадабра"]] * 3 + [[""]] * 3 + [["Абракадабра"]] * 3 + [[""]] * 3
    )
    rec.ocr = fake
    cards = rec.recognize(image=FIXTURES_DIR / U)
    assert [c.status for c in cards] == ["unknown"] * 4
    assert all(c.item_id is None and c.ru_name == "" for c in cards)
    assert all(len(rec.last_run["cards"][i]["attempts"]) == 3 for i in range(4))
    assert cards[0].raw_text == "Абракадабра"
    # Unknown cards keep the raw text and only sub-threshold candidates; HUD shows "?".
    assert all(float(c.get("score", 0.0)) < 60.0 for c in cards[0].candidates)
    assert all(c.get("item_id") != cards[0].item_id for c in cards[0].candidates)


def test_low_confidence_match_is_ambiguous_not_ok(fallback_components):
    """A weak fuzzy hit (score < 92) is retried on all variants, then shown as '?'."""
    rec = RewardRecognizer(fallback_components.catalog, fallback_components.matcher)
    fake = _FakeOcr(
        [["Чертёж: Абракадабра"]] * 3 + [[""]] * 3 + [[""]] * 3 + [[""]] * 3
    )
    rec.ocr = fake
    cards = rec.recognize(image=FIXTURES_DIR / U)
    assert cards[0].status == "ambiguous"
    assert cards[0].ru_name  # best candidate kept for the "?" plate
    assert cards[0].score < 92.0
    assert cards[0].item_id is not None
    assert len(rec.last_run["cards"][0]["attempts"]) == 3
    assert [c.status for c in cards[1:]] == ["unknown"] * 3


# --------------------------------------------------------------------------- edge cases
@_requires_russian_ocr
def test_blank_image_yields_unknown_cards(fallback_recognizer):
    blank = Image.new("RGB", (2560, 1440), (0, 0, 0))
    t0 = time.perf_counter()
    cards = fallback_recognizer.recognize(image=blank)
    assert time.perf_counter() - t0 < 10.0
    assert len(cards) == 4
    assert all(c.status == "unknown" for c in cards)
    assert all(c.item_id is None and c.raw_text == "" for c in cards)


def test_non_16_9_layout_is_rejected_with_unknown_cards(fallback_recognizer):
    img = Image.new("RGB", (1280, 1024), (0, 0, 0))
    cards = fallback_recognizer.recognize(image=img)
    assert all(c.status == "unknown" for c in cards)
    assert fallback_recognizer.last_run["layout_supported"] is False
    assert "aspect" in fallback_recognizer.last_run["layout_warning"]


def test_layout_scaling_and_support():
    """v0.1.1: 16:9 1080p/4K, 16:10, 21:9 and UI 125% are supported (centre-anchored,
    min-axis scaling); unknown aspects / UI scales stay unsupported."""
    ref = ScreenLayout.for_size(2560, 1440)
    assert ref.supported and ref.is_reference and ref.aspect == "16:9" and ref.ui_scale == 1.0
    assert ref.columns == ((637, 540, 949, 622), (958, 540, 1270, 622), (1281, 540, 1592, 622), (1601, 540, 1914, 622))
    assert ref.plate_rect(0) == (642, 730, 302, 132)
    assert ref.plate_rect(3) == (1606, 730, 303, 132)
    assert ref.plate_top == 730

    hd = ScreenLayout.for_size(1920, 1080)
    assert hd.supported and not hd.is_reference
    # round(x * 0.75) / round(y * 0.75) — Python's banker's rounding on .5 values.
    assert hd.columns == ((478, 405, 712, 466), (718, 405, 952, 466), (961, 405, 1194, 466), (1201, 405, 1436, 466))
    assert hd.plate_top == 548 and hd.plate_rect(0) == (482, 548, 226, 99)

    uhd = ScreenLayout.for_size(3840, 2160)
    assert uhd.supported and uhd.aspect == "16:9"
    assert uhd.columns == ((956, 810, 1424, 933), (1437, 810, 1905, 933), (1922, 810, 2388, 933), (2402, 810, 2871, 933))
    assert uhd.plate_top == 1095 and uhd.plate_height == 198

    # 21:9 (3440x1440): height constrains the scale; the strip stays centred (shifted +440 px).
    uw = ScreenLayout.for_size(3440, 1440)
    assert uw.supported and uw.aspect == "21:9" and uw.warning == ""
    assert uw.columns == ((1077, 540, 1389, 622), (1398, 540, 1710, 622), (1721, 540, 2032, 622), (2041, 540, 2354, 622))
    assert uw.plate_top == 730

    # 16:10 (1920x1200): width constrains the scale; the strip is centred vertically (+60 px).
    ten = ScreenLayout.for_size(1920, 1200)
    assert ten.supported and ten.aspect == "16:10" and ten.warning == ""
    assert ten.columns == ((478, 465, 712, 526), (718, 465, 952, 526), (961, 465, 1194, 526), (1201, 465, 1436, 526))
    assert ten.plate_top == 608

    # UI 125% at 1440p: scales by 1.25 around the screen centre.
    scaled_ui = ScreenLayout.for_size(2560, 1440, ui_scale=1.25)
    assert scaled_ui.supported and scaled_ui.ui_scale == 1.25 and scaled_ui.warning == ""
    assert scaled_ui.columns == ((476, 495, 866, 598), (878, 495, 1268, 598), (1281, 495, 1670, 598), (1681, 495, 2072, 598))
    assert scaled_ui.plate_top == 732 and scaled_ui.plate_height == 165
    assert scaled_ui.plate_rect(0) == (482, 732, 378, 165)

    # Unsupported: 5:4 and an out-of-range UI scale -> "?" (supported=False + reason).
    unsupported = ScreenLayout.for_size(1280, 1024)
    assert not unsupported.supported and "aspect" in unsupported.warning
    assert not ScreenLayout.for_size(2560, 1440, ui_scale=1.5).supported
    assert "UI scale" in ScreenLayout.for_size(2560, 1440, ui_scale=1.5).warning
    assert "UI scale" in ScreenLayout.for_size(2560, 1440, ui_scale=0.4).warning


def test_preprocess_mask_makes_bright_text_black_on_white():
    img = Image.open(FIXTURES_DIR / U).convert("RGB")
    layout = ScreenLayout.for_size(*img.size)
    crop = img.crop(layout.crop_box(0))
    masked = preprocess_card(crop, "mask")
    assert masked.mode == "L"
    assert masked.size == (crop.width * 2, crop.height * 2)
    arr = np.asarray(masked)
    assert arr.max() == 255
    assert int((arr > 200).sum()) > 500, "bright card text must survive the mask"
    assert int((arr < 20).sum()) > arr.size // 2, "dark card background must be dropped"
    assert preprocess_card(crop, "mask3").size == (crop.width * 3, crop.height * 3)
    assert preprocess_card(crop, "x2").mode == "RGB"
    assert preprocess_card(crop, "x2").size == (crop.width * 2, crop.height * 2)
    with pytest.raises(ValueError):
        preprocess_card(crop, "nope")


def test_windows_ocr_direct_on_card_crop():
    if not WindowsOcr.is_available("ru-RU"):
        pytest.skip("Windows OCR ru-RU is not installed on this machine")
    assert any(t.lower().startswith("ru") for t in WindowsOcr.available_languages())
    img = Image.open(FIXTURES_DIR / U).convert("RGB")
    crop = img.crop(ScreenLayout.for_size(*img.size).crop_box(0))
    with WindowsOcr() as ocr:
        res = ocr.recognize(crop, "mask")
        assert res.lines[:2] == ["Чертёж: Джайра Прайм", "Система"] or res.text.replace("\n", " ") == (
            "Чертёж: Джайра Прайм Система"
        )
        assert res.elapsed_ms > 0
        assert "Джайра" in res.text
        assert join_ocr_lines(["a  b", "", " c "]) == "a b c"


@_requires_russian_ocr
def test_recognize_texts_helper(fallback_recognizer):
    texts = fallback_recognizer.recognize_texts(FIXTURES_DIR / R2)
    assert len(texts) == 4
    joined = [t.lower() for t in texts]
    assert "коринф" in joined[0] and "лезвие" in joined[1] and "форма" in joined[2] and "брэйтон" in joined[3]


def test_reward_card_contract_fields_are_models():
    card = RewardCard(index=0)
    assert card.status == "pending" and card.quote is None and card.marks is None

# --------------------------------------------------------------------------- 0.2.4: friend's «?» (live 17:58)
ORTHOS_ID = "54a73e65e779893a797fff52"
ORTHOS_REF = "/Lotus/StoreItems/Types/Recipes/Weapons/WeaponParts/PrimePolearmHand"
GAUSS_ID = "65a7fc5aed5b0d2e3eb462b5"


def test_fallback_matcher_ocr_yo_fold(fallback_components):
    hit = fallback_components.matcher.match("Ортос Праим: Рукоять")
    assert hit.status == "exact" and hit.score == 100.0
    assert hit.item["slug"] == "orthos_prime_handle"


def test_local_reward_log_confirms_ambiguous_ocr_card(fallback_recognizer):
    """The log's ground truth agrees with the OCR candidate -> trust the log.

    Live 17:58 (friend, Tesseract): card 0 «Ортос Праим: Рукоять» was ambiguous
    (91.05) while EE.log said the local player got PrimePolearmHandle — the same
    item.  It must become ``ok`` (not stay "?") and keep the OCR text/candidates.
    """
    cards = [
        RewardCard(index=0, status="ambiguous", ru_name="Ортос Прайм: Рукоять",
                   item_id=ORTHOS_ID, slug="orthos_prime_handle",
                   raw_text="{ Ортос Праим: Рукоять", score=91.05, margin=16.11),
        RewardCard(index=1, status="ok", ru_name="Гаусс Прайм: Каркас (Чертеж)",
                   item_id=GAUSS_ID, slug="gauss_prime_chassis_blueprint",
                   raw_text="Чертёж: Гаусс Прайм: Каркас", score=100.0, margin=100.0),
    ]
    local = {"id": ORTHOS_ID, "slug": "orthos_prime_handle",
             "ru_name": "Ортос Прайм: Рукоять", "game_ref": ORTHOS_REF}
    diag = {}
    fallback_recognizer._apply_local(cards, local, diag)
    first = cards[0]
    assert first.status == "ok" and first.score == 100.0 and first.margin == 100.0
    assert first.ru_name == "Ортос Прайм: Рукоять" and first.item_id == ORTHOS_ID
    assert first.raw_text == "{ Ортос Праим: Рукоять"  # OCR text kept for diagnostics
    assert first.is_local_player is True
    assert diag.get("local_override") is None
    assert diag["local_matched_first"] is True
    assert diag["local_confirmed"]["status"] == "ambiguous"
    assert diag["local_confirmed"]["score"] == 91.05
    assert cards[1].status == "ok" and not cards[1].is_local_player


# --------------------------------------------------------------------------- 0.3.9: incomplete pool
def test_incomplete_relic_pool_falls_back_to_full_catalog(core_components):
    """Live 2026-12-20 22:10: the EE.log pool had 2 of 4 relics -> in-pool lookalikes.

    «Чертёж: Бронко Прайм» became «Парис Прайм (Чертеж)» (ambiguous 76.39) and
    «Акариус Прайм: Ствол» -> «Лекс Прайм: Ствол» (ambiguous 76.09): both wrong
    names are in the *other* player's relic (Axi K14) that happened to be in the
    pool.  When the pool match is not confident the recognizer must retry against
    the full reward catalog and accept the confident result.
    """
    cat = core_components.catalog
    pool = cat.reward_pool(["Axi K14"])
    assert pool and "Парис Прайм (Чертеж)" in {it["ru_name"] for it in pool}

    rec = RewardRecognizer(cat, core_components.matcher)
    pool_res, scope = rec._match_best("Чертёж• Бронко Прайм", pool)
    assert scope == "pool+full"
    assert pool_res.item["ru_name"] == "Бронко Прайм (Чертеж)"
    assert pool_res.score >= 92.0 and pool_res.margin >= 5.0

    pool_res2, scope2 = rec._match_best("Акариус Прайме Ствол", pool)
    assert scope2 == "pool+full"
    assert pool_res2.item["ru_name"] == "Акариус Прайм: Ствол"

    # A confident in-pool match stays in the pool scope (no needless full lookup).
    pool_res3, scope3 = rec._match_best("Афентис Прайм Рукоять", pool)
    assert scope3 == "pool" and pool_res3.item["ru_name"] == "Афентис Прайм: Рукоять"


@_requires_russian_ocr
def test_wrong_relic_pool_still_recognizes_real_rewards(core_components):
    """End-to-end: OCR on a real 4-card screen with a wrong (incomplete) pool."""
    cat = core_components.catalog
    rec = RewardRecognizer(cat, core_components.matcher)
    pool = cat.reward_pool(["Axi K14"])  # none of R1's rewards are in this relic
    cards = rec.recognize(image=FIXTURES_DIR / R1, pool=pool)
    assert [c.status for c in cards] == ["ok"] * 4
    assert [c.ru_name for c in cards] == FIXTURE_GT[R1]
    scopes = [a.get("match_scope") for a in rec.last_run["cards"][0]["attempts"]]
    assert scopes and scopes[0] in ("pool+full", "full")
