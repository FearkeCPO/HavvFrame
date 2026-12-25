"""Offline tests for the pure assisted OCR/icon stack inventory scanner.

No screen capture, no DB, no bundled game templates: synthetic PIL images and
fake OCR engines only.
"""
from __future__ import annotations

import dataclasses

import pytest
from PIL import Image, ImageDraw

from havvframe.vision.inventory_scan import (
    BADGE_MAX_QTY,
    BADGE_MIN_QTY,
    BADGE_X0_FRACTION,
    BADGE_X1_FRACTION,
    BADGE_Y0_FRACTION,
    BADGE_Y1_FRACTION,
    ICON_REGION_FRACTION,
    MAX_SCAN_CANDIDATES,
    MAX_SCAN_CELLS,
    SCAN_GRID_ENV,
    SUMMARY_KEYS,
    IconTemplateIndex,
    InventoryGridGeometry,
    InventoryScanError,
    InventoryScanResult,
    ScanSuggestion,
    ScanPresence,
    StackCandidate,
    coerce_scan_candidates,
    default_stack_grid,
    extract_badge_region,
    extract_icon_region,
    grid_from_env,
    match_stack_name,
    normalize_scan_text,
    parse_badge_quantity,
    parse_grid_spec,
    parse_stack_cell_text,
    scan_inventory_stacks,
)
from havvframe.vision.ocr import OcrResult, join_ocr_lines


# --------------------------------------------------------------------------- geometry
def test_cell_boxes_row_major_and_within_image():
    grid = InventoryGridGeometry(2, 2, 10, 20, 30, 40, 5, 6)
    assert grid.cell_count == 4
    assert grid.cell_boxes((100, 120)) == [
        (0, (10, 20, 40, 60)),
        (1, (45, 20, 75, 60)),
        (2, (10, 66, 40, 106)),
        (3, (45, 66, 75, 106)),
    ]


def test_cell_boxes_are_clamped_and_keep_stable_indices():
    grid = InventoryGridGeometry(2, 2, 10, 20, 30, 40, 5, 6)
    # row 1 starts at y=66 -> outside a 60 px high image; cell 1 is cut at x=60
    assert grid.cell_boxes((60, 60)) == [
        (0, (10, 20, 40, 60)),
        (1, (45, 20, 60, 60)),
    ]
    # partially visible bottom-right cell keeps its own index
    assert grid.cell_boxes((50, 70)) == [
        (0, (10, 20, 40, 60)),
        (1, (45, 20, 50, 60)),
        (2, (10, 66, 40, 70)),
        (3, (45, 66, 50, 70)),
    ]


def test_cell_boxes_outside_image_or_bad_size():
    outside = InventoryGridGeometry(2, 1, 500, 500, 20, 20)
    assert outside.cell_boxes((100, 100)) == []
    valid = InventoryGridGeometry(1, 1, 0, 0, 10, 10)
    for bad in [(0, 100), (100, -1), (100,), ("100", 10)]:
        with pytest.raises(ValueError):
            valid.cell_boxes(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "override",
    [
        {"columns": 0},
        {"rows": 0},
        {"cell_width": 0},
        {"cell_height": -1},
        {"left": -1},
        {"top": -1},
        {"gap_x": -1},
        {"gap_y": -1},
        {"columns": True},
        {"rows": 2.5},
        {"columns": 25, "rows": 21},  # 525 > MAX_SCAN_CELLS
    ],
)
def test_geometry_validation(override):
    params = {
        "columns": 2, "rows": 2, "left": 0, "top": 0,
        "cell_width": 10, "cell_height": 10, "gap_x": 0, "gap_y": 0,
    }
    params.update(override)
    with pytest.raises(ValueError):
        InventoryGridGeometry(**params)


def test_geometry_accepts_exactly_the_cell_cap():
    grid = InventoryGridGeometry(MAX_SCAN_CELLS, 1, 0, 0, 1, 1)
    assert grid.cell_count == MAX_SCAN_CELLS
    assert len(grid.cell_boxes((MAX_SCAN_CELLS, 1))) == MAX_SCAN_CELLS


def test_default_stack_grid_is_calibrated_and_scales_proportionally():
    reference = default_stack_grid(2560, 1440)
    assert reference == InventoryGridGeometry(6, 4, 128, 264, 240, 240, 35, 40)
    small = default_stack_grid(1920, 1080)
    large = default_stack_grid(2560, 1440)
    assert small.columns == large.columns == 6
    assert small.rows == large.rows == 4
    assert (
        small.left, small.top, small.cell_width, small.cell_height,
        small.gap_x, small.gap_y,
    ) == (96, 198, 180, 180, 26, 30)
    assert large.cell_width > small.cell_width
    assert large.left > small.left
    for grid, size in ((small, (1920, 1080)), (large, (2560, 1440))):
        boxes = grid.cell_boxes(size)
        assert len(boxes) == grid.columns * grid.rows
        for _index, (x1, y1, x2, y2) in boxes:
            assert 0 <= x1 < x2 <= size[0]
            assert 0 <= y1 < y2 <= size[1]
    for bad in [(0, 100), (100, 0), (-1, 10), (100, True)]:
        with pytest.raises(ValueError):
            default_stack_grid(*bad)  # type: ignore[arg-type]


def test_grid_spec_parser_and_optional_gaps():
    assert parse_grid_spec("6,3,10,20,64,48,4,6") == InventoryGridGeometry(
        6, 3, 10, 20, 64, 48, 4, 6
    )
    six = parse_grid_spec("2;2;5;6;40;50")
    assert (six.gap_x, six.gap_y) == (0, 0)
    seven = parse_grid_spec(" 4 2 1 2 30 40 2 ")
    assert (seven.gap_x, seven.gap_y) == (2, 0)
    assert parse_grid_spec("1,1,0,0,20,20") == InventoryGridGeometry(1, 1, 0, 0, 20, 20)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "1,2,3",
        "1,2,3,4,5,6,7,8,9",
        "2,2,0,0,abc,10",
        "0,2,0,0,10,10,0,0",
        "2,2,-1,0,10,10,0,0",
        "2,2,0,0,10,10,-1,0",
        "25,21,0,0,10,10,0,0",
    ],
)
def test_grid_spec_parser_rejects_invalid_specs_clearly(bad):
    with pytest.raises(ValueError) as excinfo:
        parse_grid_spec(bad)
    assert SCAN_GRID_ENV in str(excinfo.value)


def test_grid_from_env(monkeypatch):
    assert grid_from_env({}) is None
    assert grid_from_env({SCAN_GRID_ENV: "   "}) is None
    assert grid_from_env({SCAN_GRID_ENV: "2,2,0,0,10,10"}) == InventoryGridGeometry(
        2, 2, 0, 0, 10, 10, 0, 0
    )
    with pytest.raises(ValueError):
        grid_from_env({SCAN_GRID_ENV: "nonsense"})
    monkeypatch.setenv(SCAN_GRID_ENV, "1,1,0,0,20,20")
    assert grid_from_env() == InventoryGridGeometry(1, 1, 0, 0, 20, 20)


# --------------------------------------------------------------------------- text parsing
@pytest.mark.parametrize(
    "text, expected",
    [
        ("Морфиды\n12", ("Морфиды", 12)),
        ("Морфиды\nx12", ("Морфиды", 12)),
        ("Морфиды\n× 12", ("Морфиды", 12)),
        ("Морфиды\nX12", ("Морфиды", 12)),
        ("Морфиды\nХ 7", ("Морфиды", 7)),  # Cyrillic Х as the multiplication sign
        ("Morphics\nx 12", ("Morphics", 12)),
        ("Morphics\n1 200", ("Morphics", 1200)),
        ("Morphics\n1,250", ("Morphics", 1250)),
        ("Морфиды 12\nx3", ("Морфиды 12", 3)),  # digits in the name are kept
        ("Форма 2 Прайм 99\n12", ("Форма 2 Прайм 99", 12)),
        ("12", ("", 12)),  # quantity-only OCR, name from an icon or unknown
        ("x3", ("", 3)),
        ("Морфиды\n\n12\n", ("Морфиды", 12)),
        ("  Морфиды  \n  x 12 ", ("Морфиды", 12)),
    ],
)
def test_parse_valid_quantities(text, expected):
    assert parse_stack_cell_text(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("", ("", None)),
        ("   \n\t ", ("", None)),
        ("Морфиды", ("Морфиды", None)),
        ("Морфиды\n0", ("Морфиды", None)),
        ("Морфиды\nx0", ("Морфиды", None)),
        ("Морфиды\n-3", ("Морфиды", None)),
        ("Морфиды\n12.5", ("Морфиды", None)),
        ("Морфиды\n12abc", ("Морфиды 12abc", None)),
    ],
)
def test_parse_missing_or_malformed_quantity(text, expected):
    assert parse_stack_cell_text(text) == expected


def test_parse_uses_ocr_lines_not_the_joined_text():
    # OcrResult.text joins lines with spaces; the line structure must be used.
    res = OcrResult(text="Морфиды 12", lines=["Морфиды", "12"])
    assert parse_stack_cell_text(res) == ("Морфиды", 12)
    empty = OcrResult(text="   ", lines=[])
    assert parse_stack_cell_text(empty) == ("", None)


def test_normalize_scan_text():
    assert normalize_scan_text("  Морфиды, (x2)!  ") == "морфиды х2"
    assert normalize_scan_text("Чертёж: Ёлка") == "чертеж елка"
    assert normalize_scan_text("  A__B  C- ") == "а в с"
    assert normalize_scan_text(None) == ""
    # Latin OCR look-alikes fold to Cyrillic so mixed-script OCR still matches.
    assert normalize_scan_text("Mорфиды") == "морфиды"  # Latin M + Cyrillic
    assert normalize_scan_text("MORPHICS") == normalize_scan_text("morphics")


# --------------------------------------------------------------------------- quantity badges
def test_badge_region_fractions_at_reference_scale_and_scaled_cells():
    assert (
        BADGE_X0_FRACTION, BADGE_X1_FRACTION, BADGE_Y0_FRACTION, BADGE_Y1_FRACTION
    ) == (0.200, 0.325, 0.033, 0.183)
    cell = Image.new("RGB", (240, 240), (0, 0, 0))
    px = cell.load()
    px[48, 8] = (255, 0, 0)  # calibrated box corners: x 48..78, y 8..44
    px[77, 8] = (0, 0, 255)
    px[48, 43] = (255, 255, 0)
    px[77, 43] = (0, 255, 0)
    for outside in ((47, 8), (78, 8), (48, 7), (48, 44), (0, 0), (239, 239)):
        px[outside] = (9, 9, 9)
    region = extract_badge_region(cell)
    assert region is not None
    assert region.size == (30, 36)
    assert [region.getpixel(p) for p in ((0, 0), (29, 0), (0, 35), (29, 35))] == [
        (255, 0, 0), (0, 0, 255), (255, 255, 0), (0, 255, 0),
    ]
    assert region.getpixel((15, 15)) == (0, 0, 0)  # no pixel from outside the box

    scaled = extract_badge_region(Image.new("RGB", (120, 120)))
    assert scaled is not None and scaled.size == (15, 18)  # x 24..39, y 4..22
    with pytest.raises(TypeError):
        extract_badge_region("not-an-image")  # type: ignore[arg-type]


def test_badge_region_is_safe_for_tiny_cells():
    for size in ((1, 1), (2, 2), (3, 3), (4, 4)):
        assert extract_badge_region(Image.new("RGB", size)) is None
    tiny = extract_badge_region(Image.new("RGB", (5, 5)))
    assert tiny is not None and tiny.size == (1, 1)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("3", 3),
        (" 2. ", 2),
        ("12", 12),
        ("9999", 9999),
        (":3,", 3),
        ("2\n", 2),
        ("  2  ", 2),
    ],
)
def test_parse_badge_quantity_accepts_a_single_integer_2_to_9999(text, expected):
    assert parse_badge_quantity(text) == expected


def test_parse_badge_quantity_accepts_ocr_result_and_mapping_text():
    assert parse_badge_quantity(OcrResult(text="2", lines=["2"])) == 2
    assert parse_badge_quantity({"text": "3"}) == 3
    assert parse_badge_quantity(OcrResult(text="  4  ", lines=[])) == 4


@pytest.mark.parametrize(
    "text",
    [
        "", "   ", "—", "-=", "=", "р", "3 4", "3\n4", "2\n2", "0", "1", "0001",
        "-3", "+3", "10000", "3.5", "2a", "x2", "--2", "2,000", "9 999",
    ],
)
def test_parse_badge_quantity_rejects_garbage_multi_number_and_bad_range(text):
    assert parse_badge_quantity(text) is None


def test_parse_badge_quantity_rejects_bool_and_none():
    assert parse_badge_quantity(True) is None
    assert parse_badge_quantity(False) is None
    assert parse_badge_quantity(None) is None
    assert (BADGE_MIN_QTY, BADGE_MAX_QTY) == (2, 9999)


# --------------------------------------------------------------------------- name matching
def _name_candidates():
    return [
        StackCandidate("morphics", "Морфиды", aliases=("Morphics",)),
        StackCandidate("neurodes", "Нейроды", aliases=("Neurodes",)),
        StackCandidate("catalyst", "Орокин Катализатор", aliases=("Orokin Catalyst",)),
        StackCandidate("reactor", "Орокин Реактор", aliases=("Orokin Reactor",)),
        StackCandidate("gallium", "Галлий", aliases=("Gallium",)),
    ]


_WYRM_REF = "/Lotus/Types/Recipes/SentinelRecipes/PrimeWyrmSentinelBlueprint"


def _wyrm_candidate():
    return StackCandidate(
        _WYRM_REF,
        "Вирм Прайм (Чертеж)",
        aliases=(
            "Wyrm Prime Blueprint",
            "чертеж вирм прайм",
            "вирм прайм чертеж",
            "вирм прайм",
        ),
        unseen=True,
    )


def test_match_exact_normalized_name_and_alias_wins():
    cands = _name_candidates()
    for query, ref in [
        ("  МОРФИДЫ!!! ", "morphics"),
        ("morphics", "morphics"),
        ("MORPHICS", "morphics"),
        ("Mорфиды", "morphics"),  # Latin M OCR look-alike + Cyrillic tail
        ("орокин катализатор", "catalyst"),
        ("Orokin Reactor", "reactor"),
    ]:
        result = match_stack_name(query, cands)
        assert result.status == "matched", query
        assert result.ref == ref
        assert result.score == 100.0


def test_match_fuzzy_typo_works_for_ru_and_en_alias():
    cands = _name_candidates()
    ru = match_stack_name("морфид", cands)
    assert ru.status == "matched" and ru.ref == "morphics"
    assert ru.score >= 88.0
    en = match_stack_name("Neurode", cands)
    assert en.status == "matched" and en.ref == "neurodes"


def test_match_close_scores_are_ambiguous_with_top_alternatives():
    cands = _name_candidates()
    result = match_stack_name("Орокин", cands)
    assert result.status == "ambiguous"
    assert result.ref is None
    assert result.score >= 88.0
    top = result.alternatives[:2]
    assert {ref for ref, _score in top} == {"catalyst", "reactor"}
    assert all(score >= 88.0 for _ref, score in top)


def test_match_exact_collision_is_ambiguous_not_an_arbitrary_pick():
    cands = [StackCandidate("a", "Морфиды"), StackCandidate("b", "Морфиды")]
    result = match_stack_name("морфиды", cands)
    assert result.status == "ambiguous" and result.ref is None
    assert result.alternatives == (("a", 100.0), ("b", 100.0))


def test_match_unknown_below_threshold_or_empty():
    cands = _name_candidates()
    low = match_stack_name("Абракадабра", cands)
    assert low.status == "unknown" and low.ref is None
    assert low.score < 88.0
    assert low.alternatives  # informative even when unknown
    assert match_stack_name("", cands).status == "unknown"
    assert match_stack_name("Кува", cands).status == "unknown"
    assert match_stack_name("Что-то", []).status == "unknown"
    # a single OCR-noise character never fuzzy-matches a long candidate name
    assert match_stack_name("м", cands).status == "unknown"


def test_candidate_validation_and_coercion():
    cand = StackCandidate("  ref  ", "  Name  ", aliases=" Alias ")
    assert cand.ref == "ref" and cand.name == "Name"
    assert cand.aliases == ("Alias",) and cand.section == "stack"
    with pytest.raises(ValueError):
        StackCandidate("", "Name")
    with pytest.raises(ValueError):
        StackCandidate("ref", "   ")
    with pytest.raises(ValueError):
        StackCandidate("ref", "Name", aliases=(1,))  # type: ignore[arg-type]

    coerced = coerce_scan_candidates(
        [{"ref": "r", "name": "Name", "aliases": ["Alias"]}]
    )
    assert coerced == (StackCandidate("r", "Name", aliases=("Alias",)),)
    with pytest.raises(ValueError):
        coerce_scan_candidates([StackCandidate("r", "Name", section="equip")])
    with pytest.raises(ValueError):
        coerce_scan_candidates([StackCandidate("r", "A"), StackCandidate("r", "B")])
    with pytest.raises(ValueError):
        coerce_scan_candidates("not-a-list")
    with pytest.raises(ValueError):
        coerce_scan_candidates(None)
    many = [StackCandidate(f"r{i}", f"n{i}") for i in range(MAX_SCAN_CANDIDATES + 1)]
    with pytest.raises(ValueError, match="too many candidates"):
        coerce_scan_candidates(many)
    with pytest.raises(ValueError):
        match_stack_name("x", [StackCandidate("r", "n", section="equip")])


def test_candidate_cap_fits_full_registry_pool_plus_owned_rows():
    from havvframe.core.game_items import get_game_items
    from havvframe.inventory.normalizer import is_registry_stack_item

    registry_refs = sorted({
        record.normalized_ref
        for record in get_game_items()
        if is_registry_stack_item(record)
    })
    assert len(registry_refs) == 3282
    # ~1000 owned stack rows plus the whole unseen registry pool is ~4.3k.
    assert MAX_SCAN_CANDIDATES >= len(registry_refs) + 1000
    owned = [
        StackCandidate(f"/Lotus/Types/Items/MiscItems/OwnedStack{i}", f"Owned stack {i}")
        for i in range(1000)
    ]
    unseen = [
        StackCandidate(ref, ref.rsplit("/", 1)[-1], unseen=True)
        for ref in registry_refs
    ]
    coerced = coerce_scan_candidates(owned + unseen)
    assert len(coerced) == 4282
    assert [cand.unseen for cand in coerced[:1000]] == [False] * 1000
    assert all(cand.unseen for cand in coerced[1000:])
    assert len({cand.ref for cand in coerced}) == len(coerced)
    with pytest.raises(ValueError, match="too many candidates"):
        coerce_scan_candidates(
            [StackCandidate(f"r{i}", f"n{i}") for i in range(MAX_SCAN_CANDIDATES + 1)]
        )


# --------------------------------------------------------------------------- scan with fake OCR
class _FakeOcr:
    """One canned result per cell: str, OcrResult, list of lines or an exception."""

    def __init__(self, results):
        self._results = list(results)
        self.calls: list[tuple[tuple[int, int], str]] = []

    def recognize(self, image, variant="mask"):
        self.calls.append((image.size, variant))
        item = self._results.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, OcrResult):
            return item
        if isinstance(item, str):
            return OcrResult(text=item, lines=item.splitlines(), variant=variant)
        lines = list(item)
        return OcrResult(
            text=join_ocr_lines(lines), lines=lines, elapsed_ms=1.0, variant=variant
        )


def _scan_candidates():
    return _name_candidates()


def test_scan_reports_all_cell_statuses_and_never_mutates_the_image():
    image = Image.new("RGB", (60, 50), (1, 2, 3))
    before = image.tobytes()
    grid = InventoryGridGeometry(2, 3, 0, 0, 20, 10)
    fake = _FakeOcr(
        [
            ["Морфиды", "12"],
            ["Нейроды"],
            "",
            ["Орокин", "12"],
            ["Абракадабра"],
            RuntimeError("boom"),
        ]
    )
    result = scan_inventory_stacks(image, ocr=fake, candidates=_scan_candidates(), grid=grid)

    assert isinstance(result, InventoryScanResult)
    assert list(result.summary) == list(SUMMARY_KEYS)
    assert dict(result.summary) == {
        "scanned": 6, "empty": 1, "matched": 1, "ambiguous": 1,
        "unknown": 1, "no_qty": 1, "error": 1,
    }
    assert [cell.status for cell in result.cells] == [
        "matched", "no_qty", "empty", "ambiguous", "unknown", "error",
    ]
    matched = result.cells[0]
    assert (matched.ref, matched.qty, matched.name, matched.score) == (
        "morphics", 12, "Морфиды", 100.0,
    )
    assert matched.match_via == "ocr"
    assert "Морфиды" in matched.text and "12" in matched.text
    assert matched.box == (0, 0, 20, 10)

    no_qty = result.cells[1]
    assert no_qty.ref == "neurodes" and no_qty.qty is None
    assert no_qty.status == "no_qty"

    assert result.cells[2].text == ""
    ambiguous = result.cells[3]
    assert ambiguous.ref is None and ambiguous.qty == 12
    assert {ref for ref, _score in ambiguous.alternatives[:2]} == {"catalyst", "reactor"}
    assert result.cells[4].ref is None and result.cells[4].status == "unknown"
    assert "RuntimeError: boom" in result.cells[5].error

    assert len(result.suggestions) == 1
    suggestion = result.suggestions[0]
    assert isinstance(suggestion, ScanSuggestion)
    assert (suggestion.ref, suggestion.name, suggestion.qty) == ("morphics", "Морфиды", 12)
    assert suggestion.cell_indices == (0,)
    assert suggestion.ocr_name == "Морфиды" and suggestion.match_via == "ocr"
    assert result.suggestion_for("morphics") is suggestion
    assert result.suggestion_for("unknown") is None
    assert result.conflicts == ()

    assert len(fake.calls) == 6
    assert all(variant == "mask" for _size, variant in fake.calls)
    assert all(size == (20, 10) for size, _variant in fake.calls)
    assert image.tobytes() == before  # the screenshot is never modified

    # frozen dataclasses
    with pytest.raises(dataclasses.FrozenInstanceError):
        matched.qty = 99  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.suggestions = ()  # type: ignore[misc]


def test_scan_accepts_a_plain_callable_and_uses_ocr_lines():
    image = Image.new("RGB", (20, 20))
    grid = InventoryGridGeometry(1, 1, 0, 0, 20, 20)
    seen: list[tuple[int, int]] = []

    def callable_ocr(crop):
        seen.append(crop.size)
        return OcrResult(text="Morphics x4", lines=["Morphics", "x4"])

    result = scan_inventory_stacks(
        image, ocr=callable_ocr, candidates=_scan_candidates(), grid=grid
    )
    assert seen == [(20, 20)]
    assert [(s.ref, s.qty) for s in result.suggestions] == [("morphics", 4)]
    assert result.summary["matched"] == 1

    # callable returning a plain multi-line string is accepted too
    string_callable = lambda _crop: "Neurodes\nx3"  # noqa: E731
    result = scan_inventory_stacks(
        image, ocr=string_callable, candidates=_scan_candidates(), grid=grid
    )
    assert [(s.ref, s.qty) for s in result.suggestions] == [("neurodes", 3)]


def test_scan_duplicate_ref_same_qty_collapses_into_one_suggestion():
    image = Image.new("RGB", (40, 20))
    grid = InventoryGridGeometry(2, 1, 0, 0, 20, 20)
    fake = _FakeOcr([["Морфиды", "3"], ["Morphics", "x3"]])
    result = scan_inventory_stacks(image, ocr=fake, candidates=_scan_candidates(), grid=grid)
    assert len(result.suggestions) == 1
    suggestion = result.suggestions[0]
    assert (suggestion.ref, suggestion.qty) == ("morphics", 3)
    assert suggestion.cell_indices == (0, 1)
    assert result.summary["matched"] == 2
    assert result.conflicts == ()


def test_scan_duplicate_ref_conflicting_qty_is_excluded_and_flagged():
    image = Image.new("RGB", (60, 20))
    grid = InventoryGridGeometry(3, 1, 0, 0, 20, 20)
    fake = _FakeOcr([["Морфиды", "3"], ["Morphics", "4"], ["Морфиды", "3"]])
    result = scan_inventory_stacks(image, ocr=fake, candidates=_scan_candidates(), grid=grid)
    assert result.suggestions == ()
    assert result.conflicts == ("morphics",)
    assert result.summary["matched"] == 3  # cells stay matched for transparency
    assert [cell.qty for cell in result.cells] == [3, 4, 3]
    assert all(cell.ref == "morphics" for cell in result.cells)


def test_scan_ocr_none_lazily_creates_engine_with_clear_error(monkeypatch):
    import havvframe.vision.ocr as ocr_module

    image = Image.new("RGB", (20, 20))
    grid = InventoryGridGeometry(1, 1, 0, 0, 20, 20)
    fake = _FakeOcr([["Морфиды", "2"]])
    calls: list[bool] = []

    def make_fake():
        calls.append(True)
        return fake

    monkeypatch.setattr(ocr_module, "create_ocr", make_fake)
    result = scan_inventory_stacks(
        image, candidates=_scan_candidates(), grid=grid, ocr=None
    )
    assert calls == [True]
    assert [(s.ref, s.qty) for s in result.suggestions] == [("morphics", 2)]

    def broken():
        raise RuntimeError("no OCR runtime")

    monkeypatch.setattr(ocr_module, "create_ocr", broken)
    with pytest.raises(InventoryScanError, match="OCR engine is unavailable"):
        scan_inventory_stacks(image, candidates=_scan_candidates(), grid=grid)


def test_scan_closes_the_engine_it_created_but_not_a_caller_owned_one(monkeypatch):
    import havvframe.vision.inventory_scan as scan_module
    import havvframe.vision.ocr as ocr_module

    image = Image.new("RGB", (20, 20))
    grid = InventoryGridGeometry(1, 1, 0, 0, 20, 20)
    created = _FakeOcr([["Морфиды", "2"]])
    created_closed: list[str] = []
    created.close = lambda: created_closed.append("owned")  # type: ignore[attr-defined]
    monkeypatch.setattr(ocr_module, "create_ocr", lambda: created)
    result = scan_inventory_stacks(image, candidates=_scan_candidates(), grid=grid)
    assert result.suggestions[0].qty == 2
    assert created_closed == ["owned"]

    # A caller-supplied engine belongs to the caller: never closed here.
    caller = _FakeOcr([["Морфиды", "2"]])
    caller_closed: list[str] = []
    caller.close = lambda: caller_closed.append("caller")  # type: ignore[attr-defined]
    scan_inventory_stacks(
        image, ocr=caller, candidates=_scan_candidates(), grid=grid
    )
    assert caller_closed == []

    # The privately created engine is also closed when the scan body raises.
    created2 = _FakeOcr([])
    created2_closed: list[str] = []
    created2.close = lambda: created2_closed.append("owned2")  # type: ignore[attr-defined]
    monkeypatch.setattr(ocr_module, "create_ocr", lambda: created2)

    def boom(*_args, **_kwargs):
        raise RuntimeError("scan body failed")

    monkeypatch.setattr(scan_module, "_scan_with_ocr", boom)
    with pytest.raises(RuntimeError, match="scan body failed"):
        scan_inventory_stacks(image, candidates=_scan_candidates(), grid=grid)
    assert created2_closed == ["owned2"]


def test_scan_validates_inputs_and_default_grid_crops_only_grid_cells():
    image = Image.new("RGB", (20, 20))
    with pytest.raises(TypeError):
        scan_inventory_stacks("not-an-image", ocr=_FakeOcr([]), candidates=[])
    with pytest.raises(TypeError):
        scan_inventory_stacks(
            image, ocr=_FakeOcr([]), candidates=[], grid={"columns": 1}  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError):
        scan_inventory_stacks(
            image,
            ocr=_FakeOcr([]),
            candidates=[StackCandidate("r", "n", section="equip")],
        )

    # grid=None uses the preliminary default geometry, one OCR call per cell
    class _CountOcr:
        def __init__(self):
            self.calls = 0

        def recognize(self, _image, variant="mask"):
            self.calls += 1
            return ""

    expected_cells = len(default_stack_grid(20, 20).cell_boxes((20, 20)))
    counting = _CountOcr()
    result = scan_inventory_stacks(image, ocr=counting, candidates=_scan_candidates())
    assert counting.calls == expected_cells
    assert result.summary["scanned"] == expected_cells
    assert result.summary["empty"] == expected_cells
    assert result.suggestions == ()


# --------------------------------------------------------------------------- optional quantity badges
class _FakeBadgeOcr:
    """Fake top-left badge OCR: one canned result per cell (str/OcrResult/exception)."""

    def __init__(self, results):
        self._results = list(results)
        self.calls: list[tuple[tuple[int, int], str]] = []
        self.closed = False

    def recognize(self, image, variant="mask"):
        self.calls.append((image.size, variant))
        item = self._results.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, OcrResult):
            return item
        text = str(item)
        return OcrResult(text=text, lines=text.splitlines(), variant=variant)

    def close(self):
        self.closed = True


def _badge_grid(columns: int = 2):
    return InventoryGridGeometry(columns, 1, 0, 0, 20, 20)


def test_badge_ocr_overrides_name_ocr_qty_and_skips_cells_without_a_badge():
    image = Image.new("RGB", (40, 20))
    names = _FakeOcr([["Морфиды", "7"], ["Нейроды"]])
    badge = _FakeBadgeOcr(["3", "—"])
    result = scan_inventory_stacks(
        image, ocr=names, candidates=_scan_candidates(), grid=_badge_grid(),
        badge_ocr=badge,
    )
    assert [(s.ref, s.qty) for s in result.suggestions] == [("morphics", 3)]
    assert [cell.status for cell in result.cells] == ["matched", "no_qty"]
    assert result.cells[0].qty == 3  # the valid badge overrides the last-line "7"
    assert result.cells[1].ref == "neurodes" and result.cells[1].qty is None
    # no badge is NOT read as quantity 1: quantity 1 is never inferred
    assert result.summary["matched"] == 1 and result.summary["no_qty"] == 1
    assert result.summary["error"] == 0
    assert len(names.calls) == 2 and all(v == "mask" for _s, v in names.calls)
    assert len(badge.calls) == 2
    assert all(variant == "mask3" for _size, variant in badge.calls)
    assert all(size == (2, 3) for size, _variant in badge.calls)
    assert badge.closed is False  # the caller owns and closes the badge engine


def test_badge_ocr_garbage_one_or_error_keeps_no_qty_without_failing_the_cell():
    image = Image.new("RGB", (60, 20))
    names = _FakeOcr([["Морфиды"], ["Нейроды"], ["Галлий"]])
    badge = _FakeBadgeOcr(["1", "—", RuntimeError("badge boom")])
    result = scan_inventory_stacks(
        image, ocr=names, candidates=_scan_candidates(), grid=_badge_grid(3),
        badge_ocr=badge,
    )
    assert [cell.status for cell in result.cells] == ["no_qty", "no_qty", "no_qty"]
    assert [cell.ref for cell in result.cells] == ["morphics", "neurodes", "gallium"]
    assert all(cell.qty is None for cell in result.cells)
    assert result.suggestions == ()
    assert result.summary["no_qty"] == 3 and result.summary["error"] == 0
    assert len(badge.calls) == 3
    assert len(names.calls) == 3


def test_badge_ocr_plain_callable_is_supported():
    image = Image.new("RGB", (20, 20))
    names = _FakeOcr([["Морфиды"]])
    seen: list[tuple[int, int]] = []

    def badge_engine(crop):
        seen.append(crop.size)
        return "2"

    result = scan_inventory_stacks(
        image, ocr=names, candidates=_scan_candidates(),
        grid=InventoryGridGeometry(1, 1, 0, 0, 20, 20), badge_ocr=badge_engine,
    )
    assert [(s.ref, s.qty) for s in result.suggestions] == [("morphics", 2)]
    assert seen == [(2, 3)]


def test_badge_ocr_none_adds_no_extra_calls_and_keeps_existing_behavior():
    image = Image.new("RGB", (40, 20))
    names = _FakeOcr([["Морфиды", "5"], ["Нейроды"]])
    result = scan_inventory_stacks(
        image, ocr=names, candidates=_scan_candidates(), grid=_badge_grid(),
    )
    assert len(names.calls) == 2  # name OCR only: no badge calls were made
    assert [(s.ref, s.qty) for s in result.suggestions] == [("morphics", 5)]
    assert result.cells[1].status == "no_qty"
    names2 = _FakeOcr([["Морфиды", "5"], ["Нейроды"]])
    result2 = scan_inventory_stacks(
        image, ocr=names2, candidates=_scan_candidates(), grid=_badge_grid(),
        badge_ocr=None,
    )
    assert len(names2.calls) == 2
    assert result2.summary == result.summary
    assert result2.suggestions == result.suggestions


def test_badge_ocr_runs_only_for_cells_resolved_to_a_candidate():
    image = Image.new("RGB", (60, 20))
    names = _FakeOcr([["Морфиды", "7"], ["Орокин"], ["Абракадабра"]])
    badge = _FakeBadgeOcr(["3"])  # only one badge call is expected
    result = scan_inventory_stacks(
        image, ocr=names, candidates=_scan_candidates(), grid=_badge_grid(3),
        badge_ocr=badge,
    )
    assert len(badge.calls) == 1
    assert result.cells[0].status == "matched" and result.cells[0].qty == 3
    assert result.cells[1].status == "ambiguous" and result.cells[1].qty is None
    assert result.cells[2].status == "unknown" and result.cells[2].qty is None
    assert [(s.ref, s.qty) for s in result.suggestions] == [("morphics", 3)]
    assert result.summary["matched"] == 1 and result.summary["no_qty"] == 0


def test_badge_ocr_still_runs_for_a_cell_resolved_by_icon():
    index = IconTemplateIndex({"catalyst": _ICONS["red"], "reactor": _ICONS["green"]})
    image, grid = _icon_image([_ICONS["red"]])
    names = _FakeOcr([["Орокин", "2"]])  # ambiguous OCR name; icon picks catalyst
    badge = _FakeBadgeOcr(["4"])
    result = scan_inventory_stacks(
        image, ocr=names, candidates=_icon_candidates(), grid=grid,
        icon_index=index, badge_ocr=badge,
    )
    cell = result.cells[0]
    assert len(badge.calls) == 1
    assert cell.status == "matched" and cell.ref == "catalyst"
    assert cell.qty == 4 and cell.match_via == "icon"
    assert [(s.ref, s.qty) for s in result.suggestions] == [("catalyst", 4)]


# --------------------------------------------------------------------------- optional icon matching
def _icon(kind: str) -> Image.Image:
    image = Image.new("RGB", (48, 34), (18, 22, 30))
    draw = ImageDraw.Draw(image)
    if kind == "red":
        draw.rectangle((4, 6, 44, 26), fill=(235, 60, 50))
    elif kind == "green":
        draw.ellipse((8, 3, 40, 29), fill=(60, 220, 90))
        draw.rectangle((20, 10, 28, 31), fill=(250, 250, 250))
    elif kind == "blue":
        for x in range(6, 44, 8):
            draw.rectangle((x, 4, x + 4, 29), fill=(60, 100, 240))
    elif kind == "yellow":
        draw.polygon([(24, 2), (46, 30), (2, 30)], fill=(245, 220, 50))
    else:  # "purple": unrelated cross
        draw.line((4, 4, 44, 29), fill=(200, 80, 220), width=5)
        draw.line((44, 4, 4, 29), fill=(200, 80, 220), width=5)
    return image


_ICONS = {name: _icon(name) for name in ("red", "green", "blue", "yellow", "purple")}


def _icon_image(icons, *, cell=48, pad=5, gap=10):
    width = pad + len(icons) * cell + (len(icons) - 1) * gap + pad
    height = pad + cell + pad
    image = Image.new("RGB", (width, height), (0, 0, 0))
    for i, icon in enumerate(icons):
        if icon is not None:
            image.paste(icon, (pad + i * (cell + gap), pad))
    grid = InventoryGridGeometry(len(icons), 1, pad, pad, cell, cell, gap, 0)
    return image, grid


def test_icon_index_exact_noisy_no_match_and_ambiguity():
    index = IconTemplateIndex(
        {"red": _ICONS["red"], "green": _ICONS["green"], "blue": _ICONS["blue"]}
    )
    match = index.match(_ICONS["red"])
    assert match.key == "red" and match.distance == 0.0
    assert match.alternatives[0] == ("red", 0.0)
    assert tuple(match)[0] == "red"  # NamedTuple: (key, distance, alternatives)

    noisy = _ICONS["red"].copy()
    noisy.putpixel((10, 10), (230, 60, 50))
    assert index.match(noisy).key == "red"

    unrelated = index.match(_ICONS["yellow"])
    assert unrelated.key is None
    assert unrelated.distance > index.max_distance
    assert {key for key, _distance in unrelated.alternatives} <= {"red", "green", "blue"}

    duplicate = IconTemplateIndex({"a": _ICONS["red"], "b": _ICONS["red"].copy()})
    tied = duplicate.match(_ICONS["red"])
    assert tied.key is None and tied.distance == 0.0
    assert [key for key, _distance in tied.alternatives[:2]] == ["a", "b"]

    empty = IconTemplateIndex({})
    assert tuple(empty.match(_ICONS["red"])) == (None, 1.0, ())

    with pytest.raises(TypeError):
        IconTemplateIndex({"bad": "not-an-image"})  # type: ignore[dict-item]
    with pytest.raises(ValueError):
        IconTemplateIndex({" ": _ICONS["red"]})
    with pytest.raises(TypeError):
        index.match("not-an-image")  # type: ignore[arg-type]


def test_extract_icon_region_uses_the_top_fraction():
    cell = Image.new("RGB", (48, 48), (1, 2, 3))
    region = extract_icon_region(cell)
    assert region.size == (48, int(round(48 * ICON_REGION_FRACTION)))
    assert extract_icon_region(cell, 1.0).size == (48, 48)
    for bad in (0, -0.1, 1.5, True):
        with pytest.raises(ValueError):
            extract_icon_region(cell, bad)  # type: ignore[arg-type]


def _icon_candidates():
    return [
        StackCandidate("catalyst", "Орокин Катализатор", aliases=("Orokin Catalyst",)),
        StackCandidate("reactor", "Орокин Реактор", aliases=("Orokin Reactor",)),
        StackCandidate("morphics", "Морфиды", aliases=("Morphics",)),
    ]


def test_icon_disambiguates_ambiguous_ocr_and_reads_icon_only_quantities():
    index = IconTemplateIndex(
        {"catalyst": _ICONS["red"], "reactor": _ICONS["green"]}
    )
    image, grid = _icon_image([_ICONS["red"], _ICONS["green"]])
    fake = _FakeOcr([["Орокин", "x2"], "12"])
    result = scan_inventory_stacks(
        image, ocr=fake, candidates=_icon_candidates(), grid=grid, icon_index=index
    )
    assert [cell.status for cell in result.cells] == ["matched", "matched"]
    disambiguated = result.cells[0]
    assert (disambiguated.ref, disambiguated.qty, disambiguated.match_via) == (
        "catalyst", 2, "icon",
    )
    assert {ref for ref, _score in disambiguated.alternatives[:2]} == {
        "catalyst", "reactor",
    }
    icon_only = result.cells[1]
    assert (icon_only.ref, icon_only.qty, icon_only.match_via) == (
        "reactor", 12, "icon",
    )
    assert icon_only.name == ""  # OCR read only the quantity line
    assert {(s.ref, s.qty) for s in result.suggestions} == {("catalyst", 2), ("reactor", 12)}


def test_icon_only_cell_without_quantity_is_no_qty_not_a_suggestion():
    index = IconTemplateIndex({"catalyst": _ICONS["red"], "reactor": _ICONS["green"]})
    image, grid = _icon_image([_ICONS["red"]])
    fake = _FakeOcr([""])
    result = scan_inventory_stacks(
        image, ocr=fake, candidates=_icon_candidates(), grid=grid, icon_index=index
    )
    assert result.suggestions == ()
    cell = result.cells[0]
    assert cell.status == "no_qty"
    assert cell.ref == "catalyst" and cell.qty is None and cell.match_via == "icon"
    assert result.summary["no_qty"] == 1 and result.summary["matched"] == 0


def test_ocr_match_wins_over_a_different_confident_icon():
    index = IconTemplateIndex({"catalyst": _ICONS["red"], "reactor": _ICONS["green"]})
    image, grid = _icon_image([_ICONS["red"]])
    fake = _FakeOcr([["Морфиды", "7"]])
    result = scan_inventory_stacks(
        image, ocr=fake, candidates=_icon_candidates(), grid=grid, icon_index=index
    )
    cell = result.cells[0]
    assert cell.status == "matched" and cell.ref == "morphics" and cell.qty == 7
    assert cell.match_via == "ocr"
    assert cell.icon_key is None  # OCR was primary: the icon was never consulted
    assert [(s.ref, s.qty) for s in result.suggestions] == [("morphics", 7)]


def test_unmatched_icon_or_icon_key_outside_candidates_never_invents_a_ref():
    index = IconTemplateIndex({"catalyst": _ICONS["red"], "reactor": _ICONS["green"]})
    # yellow/purple icons have no template: icon-only OCR stays empty...
    image, grid = _icon_image([_ICONS["yellow"]])
    fake = _FakeOcr([""])
    result = scan_inventory_stacks(
        image, ocr=fake, candidates=_icon_candidates(), grid=grid, icon_index=index
    )
    assert result.cells[0].status == "empty"
    assert result.cells[0].icon_key is None
    assert result.suggestions == ()
    # ...and a quantity-only cell with an unknown icon stays unknown (no ref).
    fake = _FakeOcr(["12"])
    result = scan_inventory_stacks(
        image, ocr=fake, candidates=_icon_candidates(), grid=grid, icon_index=index
    )
    assert result.cells[0].status == "unknown"
    assert result.cells[0].ref is None and result.cells[0].qty == 12
    assert result.suggestions == ()

    # a confident icon whose key is not a candidate ref is never proposed
    foreign = IconTemplateIndex({"not_a_candidate": _ICONS["blue"]})
    image, grid = _icon_image([_ICONS["blue"]])
    fake = _FakeOcr(["12"])
    result = scan_inventory_stacks(
        image, ocr=fake, candidates=_icon_candidates(), grid=grid, icon_index=foreign
    )
    cell = result.cells[0]
    assert cell.status == "unknown" and cell.ref is None
    assert cell.icon_key == "not_a_candidate"
    assert result.suggestions == ()


def test_icon_ambiguous_different_from_ocr_alternatives_does_not_decide():
    index = IconTemplateIndex(
        {"catalyst": _ICONS["red"], "reactor": _ICONS["green"], "morphics": _ICONS["blue"]}
    )
    image, grid = _icon_image([_ICONS["blue"]])  # icon says morphics
    fake = _FakeOcr([["Орокин", "x2"]])  # OCR is ambiguous between catalyst/reactor
    result = scan_inventory_stacks(
        image, ocr=fake, candidates=_icon_candidates(), grid=grid, icon_index=index
    )
    cell = result.cells[0]
    assert cell.status == "ambiguous" and cell.ref is None
    assert cell.icon_key == "morphics"
    assert cell.qty == 2
    assert result.suggestions == ()


# --------------------------------------------------------------------------- presence-only discovery
def test_scan_unseen_candidate_without_qty_emits_presence_not_a_suggestion():
    image = Image.new("RGB", (40, 20))
    grid = InventoryGridGeometry(2, 1, 0, 0, 20, 20)
    fake = _FakeOcr([["Чертёж: Вирм Прайм"], ["Морфиды"]])
    result = scan_inventory_stacks(
        image,
        ocr=fake,
        candidates=_name_candidates() + [_wyrm_candidate()],
        grid=grid,
    )
    assert result.suggestions == () and result.conflicts == ()
    assert len(result.presence) == 1
    presence = result.presence[0]
    assert isinstance(presence, ScanPresence)
    assert presence.ref == _WYRM_REF and presence.cell_indices == (0,)
    assert presence.ocr_name == "Чертёж: Вирм Прайм"
    assert presence.match_via == "ocr"
    assert result.presence_for(_WYRM_REF) is presence
    assert result.presence_for("morphics") is None
    assert [cell.status for cell in result.cells] == ["no_qty", "no_qty"]
    assert result.cells[0].ref == _WYRM_REF and result.cells[0].qty is None
    # An owned candidate with no readable qty still only produces no_qty.
    assert result.cells[1].ref == "morphics" and result.cells[1].qty is None
    assert result.presence_for("morphics") is None
    assert dict(result.summary) == {
        "scanned": 2, "empty": 0, "matched": 0, "ambiguous": 0,
        "unknown": 0, "no_qty": 2, "error": 0,
    }


def test_scan_unseen_candidate_with_readable_qty_stays_a_provisional_suggestion():
    image = Image.new("RGB", (20, 20))
    grid = InventoryGridGeometry(1, 1, 0, 0, 20, 20)
    candidates = _name_candidates() + [_wyrm_candidate()]
    result = scan_inventory_stacks(
        image, ocr=_FakeOcr([["Чертёж: Вирм Прайм", "2"]]), candidates=candidates, grid=grid
    )
    assert result.presence == ()
    assert len(result.suggestions) == 1
    suggestion = result.suggestions[0]
    assert (suggestion.ref, suggestion.qty) == (_WYRM_REF, 2)
    assert suggestion.provisional is True

    # Normal qty2 suggestions for owned rows are byte-for-byte unchanged.
    owned = scan_inventory_stacks(
        image,
        ocr=_FakeOcr([["Морфиды", "2"]]),
        candidates=candidates,
        grid=grid,
    )
    assert owned.presence == ()
    assert [(s.ref, s.qty, s.provisional) for s in owned.suggestions] == [
        ("morphics", 2, False)
    ]


def test_scan_presence_dedupes_tiles_and_never_overrides_qty_or_conflict():
    candidates = _name_candidates() + [_wyrm_candidate()]
    image = Image.new("RGB", (60, 20))
    grid = InventoryGridGeometry(3, 1, 0, 0, 20, 20)
    duplicate = scan_inventory_stacks(
        image,
        ocr=_FakeOcr(
            [
                ["Чертёж: Вирм Прайм"],
                ["Вирм Прайм (Чертеж)"],
                ["Wyrm Prime Blueprint"],
            ]
        ),
        candidates=candidates,
        grid=grid,
    )
    assert duplicate.suggestions == ()
    assert len(duplicate.presence) == 1
    # Duplicate tiles are listed, never summed or turned into a quantity.
    assert duplicate.presence[0].cell_indices == (0, 1, 2)
    assert duplicate.summary["matched"] == 0 and duplicate.summary["no_qty"] == 3

    two = Image.new("RGB", (40, 20))
    two_grid = InventoryGridGeometry(2, 1, 0, 0, 20, 20)
    mixed = scan_inventory_stacks(
        two,
        ocr=_FakeOcr(
            [["Чертёж: Вирм Прайм", "2"], ["Вирм Прайм (Чертеж)"]]
        ),
        candidates=candidates,
        grid=two_grid,
    )
    assert [(s.ref, s.qty, s.provisional) for s in mixed.suggestions] == [
        (_WYRM_REF, 2, True)
    ]
    assert mixed.presence == ()

    conflict = scan_inventory_stacks(
        two,
        ocr=_FakeOcr(
            [["Чертёж: Вирм Прайм", "2"], ["Вирм Прайм (Чертеж)", "3"]]
        ),
        candidates=candidates,
        grid=two_grid,
    )
    assert conflict.suggestions == ()
    assert conflict.conflicts == (_WYRM_REF,)
    assert conflict.presence == ()


def test_unseen_flag_is_coerced_and_validated():
    default = StackCandidate("r", "Name")
    assert default.unseen is False
    coerced = coerce_scan_candidates(
        [{"ref": "r", "name": "Name", "unseen": True}]
    )
    assert coerced[0].unseen is True
    with pytest.raises(ValueError):
        coerce_scan_candidates([{"ref": "r", "name": "Name", "unseen": 1}])
    with pytest.raises(ValueError):
        StackCandidate("r", "Name", unseen="yes")  # type: ignore[arg-type]


# --------------------------------------------------------------------------- owned-first matching
_LOKI_SYSTEMS = "/Lotus/Types/Recipes/WarframeRecipes/LokiPrimeSystemsBlueprint"
_LOKI_BLUEPRINT = "/Lotus/Types/Recipes/WarframeRecipes/LokiPrimeBlueprint"


def _loki_owned_and_unseen():
    """Real Loki names: owned component has no build_aliases (app shape)."""
    owned = StackCandidate(
        _LOKI_SYSTEMS,
        "Локи Прайм: Система (Чертеж)",
        aliases=("Loki Prime Systems Blueprint",),
    )
    unseen = StackCandidate(
        _LOKI_BLUEPRINT,
        "Локи Прайм (Чертеж)",
        aliases=(
            "Loki Prime Blueprint",
            "чертеж локи прайм",
            "локи прайм чертеж",
            "локи прайм",
        ),
        unseen=True,
    )
    return owned, unseen


def test_owned_match_is_never_altered_by_unseen_blueprint_alias_collision():
    owned, unseen = _loki_owned_and_unseen()
    queries = [
        "Чертёж: Локи Прайм: Система",       # 95.0 for the owned component before
        "Чертёж: Локи Праим: Система",        # OCR й -> и typo (91.2)
        "Чертёж Локи Прайм Система",          # no separators
        "Чертёж: Локи Прайм: Систем",          # truncated tail (93.06)
    ]
    for query in queries:
        baseline = match_stack_name(query, [owned])
        mixed = match_stack_name(query, [owned, unseen])
        assert baseline.status == "matched" and baseline.ref == _LOKI_SYSTEMS, query
        assert mixed == baseline, query
    # In the old shared index the unseen blueprint alias tied at 95.0 and made
    # these queries ambiguous.  The scan must still suggest the owned component.
    image = Image.new("RGB", (20, 20))
    grid = InventoryGridGeometry(1, 1, 0, 0, 20, 20)
    for query in queries:
        result = scan_inventory_stacks(
            image,
            ocr=_FakeOcr([[query, "2"]]),
            candidates=[owned, unseen],
            grid=grid,
        )
        assert [(s.ref, s.qty, s.provisional) for s in result.suggestions] == [
            (_LOKI_SYSTEMS, 2, False)
        ], query
        assert result.presence == () and result.conflicts == (), query


def test_owned_ambiguity_is_not_resolved_or_rewritten_by_unseen_candidates():
    owned = _name_candidates()
    unseen = StackCandidate(
        "orokin_unseen",
        "Орокин (Чертеж)",
        aliases=("чертеж орокин", "орокин чертеж", "орокин"),
        unseen=True,
    )
    baseline = match_stack_name("Орокин", owned)
    mixed = match_stack_name("Орокин", owned + [unseen])
    assert baseline.status == "ambiguous" and mixed == baseline
    assert {ref for ref, _score in mixed.alternatives[:2]} == {"catalyst", "reactor"}
    image = Image.new("RGB", (20, 20))
    grid = InventoryGridGeometry(1, 1, 0, 0, 20, 20)
    result = scan_inventory_stacks(
        image,
        ocr=_FakeOcr([["Орокин"]]),
        candidates=owned + [unseen],
        grid=grid,
    )
    cell = result.cells[0]
    assert cell.status == "ambiguous" and cell.ref is None
    assert {ref for ref, _score in cell.alternatives[:2]} == {"catalyst", "reactor"}
    assert result.suggestions == () and result.presence == ()


def test_unseen_candidate_is_still_discovered_when_owned_pool_does_not_match():
    owned, _unseen_loki = _loki_owned_and_unseen()
    candidates = [owned, _wyrm_candidate()]  # Wyrm blueprint is zero-owned
    image = Image.new("RGB", (20, 20))
    grid = InventoryGridGeometry(1, 1, 0, 0, 20, 20)
    result = scan_inventory_stacks(
        image,
        ocr=_FakeOcr([["Чертёж: Вирм Прайм"]]),
        candidates=candidates,
        grid=grid,
    )
    assert result.suggestions == ()
    assert [(presence.ref, presence.cell_indices) for presence in result.presence] == [
        (_WYRM_REF, (0,))
    ]
    match = match_stack_name("Чертёж: Вирм Прайм", candidates)
    assert match.status == "matched" and match.ref == _WYRM_REF
