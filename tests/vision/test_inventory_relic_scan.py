"""Offline tests for the relic-screen OCR scanner core (stage 20A).

No real Tesseract/Windows OCR, no screen capture and no DB: only synthetic
PIL images and fake OCR engines.
"""
from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from havvframe.vision.inventory_relic_scan import (
    MAX_RELIC_CANDIDATES,
    RELIC_SCAN_GRID_ENV,
    RelicCandidate,
    _interpret_relic_code_token,
    coerce_relic_candidates,
    default_relic_grid,
    extract_relic_count_region,
    match_relic_name,
    normalize_relic_ocr_text,
    parse_relic_grid_spec,
    parse_relic_quantity,
    relic_grid_from_env,
    relic_quantity_values,
    scan_inventory_relics,
)
from havvframe.vision.inventory_scan import InventoryGridGeometry
from havvframe.vision.ocr import OcrResult

_ERA_RU = {
    "Lith": "Лит", "Meso": "Мезо", "Neo": "Нео", "Axi": "Акси",
    "Requiem": "Реквием", "Vanguard": "Вангард",
}


def _cand(era: str, code: str) -> RelicCandidate:
    base = f"{era} {code}"
    return RelicCandidate(
        ref=base,
        name=f"Реликвия {_ERA_RU[era]} {code}",
        aliases=(f"{base} Relic", base),
    )


def _candidates() -> list[RelicCandidate]:
    codes = {
        "Meso": ["V10", "Y2", "P4", "N17", "V18", "K9", "K3"],
        "Lith": [
            "S14", "T9", "S12", "S18", "P6", "T8", "H3", "H9", "P2", "N16",
            "S20", "W4", "V4", "L4", "L8", "A6", "R6", "B6", "V6",
        ],
        "Axi": ["H8"],
        "Requiem": ["I", "II", "III", "IV"],
    }
    return [_cand(era, code) for era, values in codes.items() for code in values]


def _grid(columns: int = 1, rows: int = 1) -> InventoryGridGeometry:
    return InventoryGridGeometry(columns, rows, 0, 0, 240, 226, 48, 50)


# --------------------------------------------------------------------------- geometry
def test_default_relic_grid_is_calibrated_and_scales():
    assert default_relic_grid(2560, 1440) == InventoryGridGeometry(
        5, 4, 129, 266, 240, 226, 48, 50
    )
    small = default_relic_grid(1920, 1080)
    assert small == InventoryGridGeometry(5, 4, 97, 199, 180, 169, 36, 37)
    for grid, size in (
        (default_relic_grid(2560, 1440), (2560, 1440)),
        (small, (1920, 1080)),
    ):
        boxes = grid.cell_boxes(size)
        assert len(boxes) == 20
        for _index, (x1, y1, x2, y2) in boxes:
            assert 0 <= x1 < x2 <= size[0]
            assert 0 <= y1 < y2 <= size[1]
    for bad in ((0, 100), (100, 0), (-1, 10), (100, True)):
        with pytest.raises(ValueError):
            default_relic_grid(*bad)  # type: ignore[arg-type]


def test_relic_grid_spec_parser_and_env():
    assert parse_relic_grid_spec("5,4,129,266,240,226,48,50") == InventoryGridGeometry(
        5, 4, 129, 266, 240, 226, 48, 50
    )
    six = parse_relic_grid_spec("2;2;5;6;40;50")
    assert (six.gap_x, six.gap_y) == (0, 0)
    assert parse_relic_grid_spec("4 2 1 2 30 40 2").gap_x == 2
    for bad in ("", "1,2,3", "5,4,129,266,240,226,48,50,99", "5,4,129,266,x,226", "0,4,0,0,10,10"):
        with pytest.raises(ValueError) as excinfo:
            parse_relic_grid_spec(bad)
        assert RELIC_SCAN_GRID_ENV in str(excinfo.value)
    assert relic_grid_from_env({}) is None
    assert relic_grid_from_env({RELIC_SCAN_GRID_ENV: "  "}) is None
    assert relic_grid_from_env({RELIC_SCAN_GRID_ENV: "5,4,129,266,240,226"}) == (
        InventoryGridGeometry(5, 4, 129, 266, 240, 226, 0, 0)
    )
    with pytest.raises(ValueError):
        relic_grid_from_env({RELIC_SCAN_GRID_ENV: "bad"})


def test_extract_relic_count_region_has_top_margin_and_is_clamped():
    image = Image.new("RGB", (512, 512), (0, 0, 0))
    # cell at the calibrated reference position: 101x55 crop, top 10px above y1
    region = extract_relic_count_region(image, (129, 266, 369, 492))
    assert region is not None and region.size == (101, 55)
    px = image.load()
    px[129, 256] = (255, 0, 0)  # first pixel of the crop (y1 - 10)
    px[229, 310] = (0, 255, 0)  # last pixel (x1+100, y1+44)
    px[129, 255] = (9, 9, 9)  # outside
    region = extract_relic_count_region(image, (129, 266, 369, 492))
    assert region is not None
    assert region.getpixel((0, 0)) == (255, 0, 0)
    assert region.getpixel((100, 54)) == (0, 255, 0)
    # a cell at the top edge clamps the margin instead of failing
    top_region = extract_relic_count_region(image, (0, 0, 240, 226))
    assert top_region is not None and top_region.size == (101, 45)
    assert extract_relic_count_region(image, (10, 10, 10, 20)) is None
    with pytest.raises(TypeError):
        extract_relic_count_region("nope", (0, 0, 1, 1))  # type: ignore[arg-type]


# --------------------------------------------------------------------------- candidates
def test_relic_candidate_and_coercion():
    cand = RelicCandidate(
        "  Meso V10  ", "  Реликвия Мезо V10  ", aliases="Meso V10 Relic", code="v10"
    )
    assert cand.ref == "Meso V10" and cand.name == "Реликвия Мезо V10"
    assert cand.aliases == ("Meso V10 Relic",) and cand.code == "v10"
    coerced = coerce_relic_candidates([
        {"ref": "Meso V10", "name": "Реликвия Мезо V10", "aliases": ["Meso V10 Relic"]},
        {"ref": "Axi H8", "name": "Реликвия Акси H8", "era": "Axi", "code": "H8"},
    ])
    assert [c.ref for c in coerced] == ["Meso V10", "Axi H8"]
    assert coerced[1].era == "Axi" and coerced[1].code == "H8"
    with pytest.raises(ValueError):
        RelicCandidate("", "Name")
    with pytest.raises(ValueError):
        RelicCandidate("Meso V10", "  ")
    with pytest.raises(ValueError):
        coerce_relic_candidates([{"ref": "Meso V10", "name": "A"}, {"ref": "Meso V10", "name": "B"}])
    with pytest.raises(ValueError):
        coerce_relic_candidates("not-a-list")
    with pytest.raises(ValueError):
        coerce_relic_candidates(None)
    many = [RelicCandidate(f"Meso X{i}", f"Реликвия Мезо X{i}") for i in range(MAX_RELIC_CANDIDATES + 1)]
    with pytest.raises(ValueError, match="too many candidates"):
        coerce_relic_candidates(many)


# --------------------------------------------------------------------------- quantity
@pytest.mark.parametrize(
    "text, expected",
    [
        ("x18", 18),
        ("х18 =", 18),
        ("× 14", 14),
        ("Х15", 15),
        ("х 14 и", 14),
        ("х13 |", 13),
        ("х13'", 13),
        ("Х17 0%", 17),
        ("х18\n", 18),
        ("х13 1 2?", 13),
    ],
)
def test_parse_relic_quantity_leads_and_ignores_trailing_junk(text, expected):
    assert parse_relic_quantity(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "", "   ", "Реликвия Мезо V10", "Meso V10", "V10", "18",
        "х0", "x0", "x10000", "x-3", "х1] |", "х1]", "abc x18",
    ],
)
def test_parse_relic_quantity_rejects_name_digits_zero_and_junk(text):
    assert parse_relic_quantity(text) is None


def test_quantity_consensus_and_ocr_result_input():
    assert relic_quantity_values("х18\nx17") == (17, 18)
    assert parse_relic_quantity("х18\nx17") is None  # conflicting values in one result
    assert parse_relic_quantity("х18\nx18") == 18
    assert parse_relic_quantity(OcrResult(text="х18", lines=["х18"])) == 18
    assert parse_relic_quantity(True) is None
    assert parse_relic_quantity(False) is None
    assert parse_relic_quantity(None) is None
    assert parse_relic_quantity("х1]") is None


# --------------------------------------------------------------------------- normalization / matching
def test_normalize_relic_ocr_text_folds_confusions_and_drops_counts():
    assert normalize_relic_ocr_text("Реликвия Мезо \\10\nх18") == "реликвия мезо v10"
    assert normalize_relic_ocr_text("Реликвия Лит $14") == "реликвия лит s14"
    assert normalize_relic_ocr_text("Реликвия Лит №16") == "реликвия лит n16"
    assert normalize_relic_ocr_text("Реликвия Лит \\/4") == "реликвия лит w4"
    assert normalize_relic_ocr_text("Реквием |||") == "реквием iii"
    assert normalize_relic_ocr_text("") == ""


@pytest.mark.parametrize(
    "text, ref",
    [
        ("Реликвия Мезо \\10", "Meso V10"),
        ("Реликвия Мезо \\l10", "Meso V10"),
        ("Реликвия Мезо у2", "Meso Y2"),
        ("Реликвия Лит $14", "Lith S14"),
        ("Реликвия Лит 514", "Lith S14"),
        ("Реликвия Лит №16", "Lith N16"),
        ("Реликвия Лит Т9", "Lith T9"),
        ("Реликвия Лит Рб", "Lith P6"),
        ("Реликвия Мезо Р4", "Meso P4"),
        ("Реликвия Мезо К9", "Meso K9"),
        ("Реликвия Лит W4", "Lith W4"),
        ("Реликвия Акси Н8", "Axi H8"),
        ("Реликвия Лит $20", "Lith S20"),
        ("Реквием |||", "Requiem III"),
        ("Реликвия Реквием III", "Requiem III"),
        ("Meso V10 Relic", "Meso V10"),
        ("Lith S14 Relic", "Lith S14"),
    ],
)
def test_match_relic_name_handles_ocr_confusions(text, ref):
    match = match_relic_name(text, _candidates())
    assert match.status == "matched"
    assert match.ref == ref


@pytest.mark.parametrize(
    "text, expected_codes",
    [
        ("Реликвия Мезо КЗ", {"Meso K3", "Meso K9"}),
        ("Реликвия Лит НЗ", {"Lith H3", "Lith H9"}),
        ("Реликвия Лит 18", {"Lith T8", "Lith L8"}),
        ("Реликвия Лит Аб", {"Lith A6", "Lith R6"}),
        ("Реликвия Лит \\/4", {"Lith V4", "Lith W4", "Lith L4"}),
        ("Реликвия Лит Вб", {"Lith B6", "Lith V6"}),
    ],
)
def test_match_relic_name_keeps_ambiguous_codes_ambiguous(text, expected_codes):
    match = match_relic_name(text, _candidates())
    assert match.status == "ambiguous" and match.ref is None
    got = {ref for ref, _score in match.alternatives}
    assert got == expected_codes


def test_ambiguous_code_resolves_only_when_candidate_set_has_one_possibility():
    all_cands = _candidates()
    assert match_relic_name("Реликвия Мезо КЗ", all_cands).status == "ambiguous"
    only_k9 = [c for c in all_cands if c.ref != "Meso K3"]
    m = match_relic_name("Реликвия Мезо КЗ", only_k9)
    assert m.status == "matched" and m.ref == "Meso K9"
    unknown = match_relic_name("Реликвия Лит QZ", all_cands)
    assert unknown.status == "unknown" and unknown.ref is None
    # a code that was readable but doesn't match any candidate is not fuzzy-guessed
    assert match_relic_name("Реликвия Лит S1", all_cands).status == "unknown"
    assert match_relic_name("Реликвия Нео V10", _candidates()).status == "unknown"


def test_fuzzy_name_fallback_is_high_confidence_and_unique():
    # Trailing "!" breaks code parsing; the normalized full name still matches.
    m = match_relic_name("Реликвия Мезо V10!", _candidates())
    assert m.status == "matched" and m.ref == "Meso V10"
    # two equally close candidates -> ambiguous, not a guess
    cands2 = [
        _cand("Meso", "V10"),
        RelicCandidate("Meso V10b", "Реликвия Мезо V10", aliases=("Meso V10b Relic",)),
    ]
    m2 = match_relic_name("Реликвия Мезо V10!", cands2)
    assert m2.status == "ambiguous" and m2.ref is None
    # an era-only OCR line is not a full name and must not match a sole candidate
    one = [_cand("Lith", "T9")]
    assert match_relic_name("Реликвия Лит", one).status != "matched"


def test_spaced_leading_count_is_not_interpreted_as_a_relic_code():
    text = "х 19\nРеликвия Лит"
    # "19" after the count x must not become T9/L9/I9 (or a fuzzy-era match).
    blocked = match_relic_name(text, _candidates())
    assert blocked.status != "matched" and blocked.ref is None
    # even a minimal single-candidate catalog must not accept the era-only name
    sole = [_cand("Lith", "T9")]
    blocked_small = match_relic_name(text, sole)
    assert blocked_small.status != "matched" and blocked_small.ref is None
    # the spaced count itself is still parsed correctly as a quantity
    assert parse_relic_quantity(text) == 19


def test_code_interpreter_exposes_only_known_confusion_sets():
    assert _interpret_relic_code_token("\\10") == {"V10", "L10", "W10"}
    assert _interpret_relic_code_token("$14") == {"S14"}
    assert _interpret_relic_code_token("№16") == {"N16"}
    assert _interpret_relic_code_token("Рб") == {"P6"}
    assert _interpret_relic_code_token("КЗ") == {"K3", "K9"}
    assert _interpret_relic_code_token("|||") == {"III"}
    assert _interpret_relic_code_token("1!") == set()
    assert _interpret_relic_code_token("18") == {"T8", "L8", "I8"}


# --------------------------------------------------------------------------- fused scan
class _FakeEngine:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str, tuple[int, int]]] = []
        self.closed = False

    def recognize(self, image, variant="mask"):
        self.calls.append((variant, image.size))
        result = self.handler(variant, image)
        if isinstance(result, BaseException):
            raise result
        return result

    def close(self):
        self.closed = True


def _full_width(image: Image.Image) -> bool:
    return image.width >= 200


def _agreeing_engines():
    def text_handler(variant, crop):
        if _full_width(crop):
            if variant == "mask":
                return "х18\nРеликвия Мезо\n\\10"
            return ""
        return "х18 =" if variant == "mask" else ""

    def fast_handler(variant, crop):
        if _full_width(crop) and variant == "color":
            return "х18\nРеликвия Мезо V10"
        return ""

    return _FakeEngine(text_handler), _FakeEngine(fast_handler)


def test_scan_fuses_agreeing_sources_and_returns_a_suggestion():
    image = Image.new("RGB", (240, 226), (12, 34, 56))
    before = image.tobytes()
    text, fast = _agreeing_engines()
    result = scan_inventory_relics(
        image, text_ocr=text, fast_ocr=fast, candidates=_candidates(), grid=_grid()
    )
    assert image.tobytes() == before  # the screenshot is never mutated
    assert dict(result.summary)["matched"] == 1
    assert dict(result.summary)["ambiguous"] == 0
    assert result.cells[0].status == "matched"
    assert result.cells[0].ref == "Meso V10" and result.cells[0].qty == 18
    assert len(result.suggestions) == 1
    s = result.suggestions[0]
    assert (s.ref, s.qty, s.name) == ("Meso V10", 18, "Реликвия Мезо V10")
    assert s.cell_indices == (0,) and s.match_via == "fused"
    assert "Реликвия Мезо" in s.ocr_name and "\\10" in s.ocr_name
    assert any(v == "color" for v, _size in fast.calls)
    assert any(v == "mask" for v, _size in text.calls)
    assert text.closed is False and fast.closed is False  # caller-owned engines stay open


def test_scan_conflicting_ref_sources_yields_no_suggestion():
    image = Image.new("RGB", (240, 226))

    def text_handler(variant, crop):
        if _full_width(crop):
            return "х18\nРеликвия Мезо V10" if variant == "mask" else ""
        return "х18" if variant == "mask" else ""

    def fast_handler(variant, crop):
        if _full_width(crop) and variant == "color":
            return "х18\nРеликвия Мезо V18"
        return ""

    result = scan_inventory_relics(
        image, text_ocr=_FakeEngine(text_handler), fast_ocr=_FakeEngine(fast_handler),
        candidates=_candidates(), grid=_grid(),
    )
    assert result.suggestions == ()
    assert result.cells[0].status == "ambiguous"
    assert result.cells[0].ref is None and result.cells[0].qty is None
    assert dict(result.summary)["ambiguous"] == 1
    assert dict(result.summary)["matched"] == 0


def test_scan_reads_count_color_fallback_when_the_count_is_still_missing():
    image = Image.new("RGB", (240, 226))

    def text_handler(variant, crop):
        if _full_width(crop):
            return "Реликвия Лит $14" if variant == "mask" else ""
        if variant == "mask":
            return "ХР"  # unreadable count
        return "х17" if variant == "color" else ""

    text = _FakeEngine(text_handler)
    result = scan_inventory_relics(
        image, text_ocr=text, candidates=_candidates(), grid=_grid()
    )
    assert [(s.ref, s.qty) for s in result.suggestions] == [("Lith S14", 17)]
    assert any(
        variant == "color" and size != (240, 226) for variant, size in text.calls
    )
    assert not any(variant == "gray" for variant, _size in text.calls)


def test_scan_gray_fallback_supplies_the_missing_quantity():
    image = Image.new("RGB", (240, 226))

    def text_handler(variant, crop):
        if _full_width(crop):
            if variant == "mask":
                return "Реликвия Лит Т9"
            if variant == "gray":
                return "х17\nРеликвия Лит Т9"
            return ""
        return "ХР" if variant == "mask" else "хаги"

    text = _FakeEngine(text_handler)
    result = scan_inventory_relics(
        image, text_ocr=text, candidates=_candidates(), grid=_grid()
    )
    assert [(s.ref, s.qty) for s in result.suggestions] == [("Lith T9", 17)]
    assert any(variant == "gray" for variant, _size in text.calls)


def test_scan_x2_fallback_supplies_missing_name_and_quantity():
    image = Image.new("RGB", (240, 226))

    def text_handler(variant, crop):
        if _full_width(crop):
            if variant == "x2":
                return "х12\nРеликвия Лит S20"
            return "—" if variant == "mask" else ""
        return "—"

    text = _FakeEngine(text_handler)
    result = scan_inventory_relics(
        image, text_ocr=text, candidates=_candidates(), grid=_grid()
    )
    assert [(s.ref, s.qty) for s in result.suggestions] == [("Lith S20", 12)]
    assert any(variant == "x2" for variant, _size in text.calls)


def test_scan_fast_count_mask3_fallback_supplies_the_quantity():
    image = Image.new("RGB", (240, 226))

    def text_handler(variant, crop):
        if _full_width(crop):
            return "Реликвия Лит S18" if variant in ("mask", "gray") else ""
        return "—" if variant in ("mask", "color") else ""

    def fast_handler(variant, crop):
        if _full_width(crop):
            return "Реликвия Лит S18" if variant == "color" else ""
        return "х15" if variant == "mask3" else ""

    text = _FakeEngine(text_handler)
    fast = _FakeEngine(fast_handler)
    result = scan_inventory_relics(
        image, text_ocr=text, fast_ocr=fast, candidates=_candidates(), grid=_grid()
    )
    assert [(s.ref, s.qty) for s in result.suggestions] == [("Lith S18", 15)]
    assert any(
        variant == "mask3" and size != (240, 226) for variant, size in fast.calls
    )


def test_scan_gray_fallback_conflict_makes_the_cell_ambiguous():
    image = Image.new("RGB", (240, 226))

    def text_handler(variant, crop):
        if _full_width(crop):
            if variant == "mask":
                return "Реликвия"
            if variant == "gray":
                return "х18\nРеликвия Лит T9"
            return ""
        return "х17" if variant == "color" else "—"

    text = _FakeEngine(text_handler)
    result = scan_inventory_relics(
        image, text_ocr=text, candidates=_candidates(), grid=_grid()
    )
    assert result.suggestions == ()
    assert result.cells[0].status == "ambiguous"
    assert result.cells[0].qty is None
    assert any(variant == "gray" for variant, _size in text.calls)


def test_scan_x2_fallback_conflict_makes_the_cell_ambiguous():
    image = Image.new("RGB", (240, 226))

    def text_handler(variant, crop):
        if _full_width(crop):
            if variant == "x2":
                return "х12\nх13\nРеликвия Лит S20"
            return "—" if variant == "mask" else ""
        return "—"

    text = _FakeEngine(text_handler)
    result = scan_inventory_relics(
        image, text_ocr=text, candidates=_candidates(), grid=_grid()
    )
    assert result.suggestions == ()
    assert result.cells[0].status == "ambiguous"
    assert result.cells[0].qty is None


def test_scan_conflicting_quantity_sources_yields_no_suggestion():
    image = Image.new("RGB", (240, 226))

    def text_handler(variant, crop):
        if _full_width(crop):
            return "х18\nРеликвия Мезо V10" if variant == "mask" else ""
        return "х18" if variant == "mask" else ""

    def fast_handler(variant, crop):
        if _full_width(crop) and variant == "color":
            return "х17\nРеликвия Мезо V10"
        return ""

    result = scan_inventory_relics(
        image, text_ocr=_FakeEngine(text_handler), fast_ocr=_FakeEngine(fast_handler),
        candidates=_candidates(), grid=_grid(),
    )
    assert result.suggestions == ()
    assert result.cells[0].status == "ambiguous"
    assert result.cells[0].qty is None


def test_scan_tolerates_fast_ocr_failure_and_still_uses_high_confidence_text():
    image = Image.new("RGB", (240, 226))

    def text_handler(variant, crop):
        if _full_width(crop):
            return "х18\nРеликвия Мезо V10" if variant == "mask" else ""
        return "х18" if variant == "mask" else ""

    def fast_boom(variant, crop):
        raise RuntimeError("windows ocr boom")

    fast = _FakeEngine(fast_boom)
    result = scan_inventory_relics(
        image, text_ocr=_FakeEngine(text_handler), fast_ocr=fast,
        candidates=_candidates(), grid=_grid(),
    )
    assert len(result.suggestions) == 1
    assert (result.suggestions[0].ref, result.suggestions[0].qty) == ("Meso V10", 18)
    assert dict(result.summary)["error"] == 0
    assert len(fast.calls) == 1


def test_scan_per_cell_primary_ocr_exception_is_isolated():
    image = Image.new("RGB", (528, 226), (0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 240, 226), fill=(255, 0, 0))
    draw.rectangle((288, 0, 528, 226), fill=(0, 0, 255))
    grid = InventoryGridGeometry(2, 1, 0, 0, 240, 226, 48, 0)

    def text_handler(variant, crop):
        if crop.getpixel((0, 0))[0] > 200:
            raise RuntimeError("cell0 OCR boom")
        if _full_width(crop):
            return "х18\nРеликвия Мезо V10" if variant == "mask" else ""
        return "х18" if variant == "mask" else ""

    text = _FakeEngine(text_handler)
    result = scan_inventory_relics(
        image, text_ocr=text, candidates=_candidates(), grid=grid
    )
    assert [cell.status for cell in result.cells] == ["error", "matched"]
    assert "RuntimeError: cell0 OCR boom" in result.cells[0].error
    assert result.cells[1].ref == "Meso V10" and result.cells[1].qty == 18
    assert [s.cell_indices for s in result.suggestions] == [(1,)]
    assert dict(result.summary)["scanned"] == 2
    assert dict(result.summary)["error"] == 1
    assert dict(result.summary)["matched"] == 1


def test_scan_creates_and_closes_owned_text_engine_lazily(monkeypatch):
    import havvframe.vision.ocr as ocr_module

    created: list[object] = []

    class _OwnedEngine:
        def __init__(self, *, psm="6"):
            self.psm = psm
            self.closed = False
            self.calls: list[str] = []
            created.append(self)

        def recognize(self, image, variant="mask"):
            self.calls.append(variant)
            if _full_width(image):
                return "х18\nРеликвия Мезо V10" if variant == "mask" else ""
            return "х18" if variant == "mask" else ""

        def close(self):
            self.closed = True

    monkeypatch.setattr(ocr_module, "TesseractOcr", _OwnedEngine)
    image = Image.new("RGB", (240, 226))
    result = scan_inventory_relics(
        image, candidates=_candidates(), grid=_grid()  # text_ocr/fast_ocr omitted
    )
    assert created and isinstance(created[0], _OwnedEngine)
    engine = created[0]
    assert engine.psm == "6"  # type: ignore[attr-defined]
    assert engine.closed is True  # type: ignore[attr-defined]
    assert [(s.ref, s.qty) for s in result.suggestions] == [("Meso V10", 18)]


def test_scan_validates_inputs_and_accepts_mapping_candidates():
    image = Image.new("RGB", (240, 226))
    with pytest.raises(TypeError):
        scan_inventory_relics("not-an-image", text_ocr=_FakeEngine(lambda *_: ""), candidates=[])
    with pytest.raises(TypeError):
        scan_inventory_relics(
            image, text_ocr=_FakeEngine(lambda *_: ""), candidates=[],
            grid={"columns": 1},  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError):
        scan_inventory_relics(
            image, text_ocr=_FakeEngine(lambda *_: ""), candidates=[{"ref": "Meso V10", "name": ""}]
        )
