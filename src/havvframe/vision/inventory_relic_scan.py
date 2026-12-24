"""Pure OCR scanner core for the LedgerX relic screen (stage 20A).

This module is deliberately standalone: no Qt, no database, no UI and no
application/log wiring.  It recognises the *visible* relic cards of the
``ThemedProjectionManager`` inventory screen and returns ordinary
:class:`~havvframe.vision.inventory_scan.InventoryScanResult` suggestions whose
``ref`` is the base_name (e.g. ``"Meso V10"``), never a tiered projection uid.

Geometry
--------
The calibrated 2560x1440 RU layout is 5 columns x 4 rows,
``InventoryGridGeometry(5, 4, 129, 266, 240, 226, 48, 50)``.
:func:`default_relic_grid` scales those fractions proportionally;
``HAVVFRAME_RELIC_SCAN_GRID`` (same 6..8 integer grammar as the stack scanner)
overrides it.

Recognition / conservative fusion
----------------------------------
A cell is read from several independent sources:

* ``text_ocr`` full cell, variant ``mask`` (Tesseract ``psm="6"``-like);
* optional ``fast_ocr`` full cell, variant ``color`` (Windows-like);
* a tight top-left count crop (with a small margin above the cell, where the
  count glyphs of lower rows actually start) read by ``text_ocr`` variant
  ``mask`` first, variant ``color`` when the count is still missing, and by
  ``fast_ocr`` variant ``mask3`` only if it is still needed.

The count is accepted only when all sources that read a quantity agree; a
missing count is never invented, and a disagreement makes the cell ambiguous.
Names/codes are matched conservatively: the era is detected from the Russian
or English name tokens, and a code token is expanded through explicit OCR
confusion sets (``\\10`` -> V10, ``$14`` -> S14, ``№16`` -> N16, ``Р4`` -> P4,
``|||`` -> III, ...).  A code is accepted only when *exactly one* candidate of
that era is possible.  Ambiguous readings such as ``КЗ`` (Meso K3 *or* K9) or
``18`` (Lith T8 *or* L8) are skipped unless another independent source
resolves them to the same candidate.  A high-confidence rapidfuzz fallback over
the candidate RU/EN names is used only when no code token matched any
candidate; it is never allowed to override an ambiguous code, so near-code
false positives are avoided.

The scan is stateless and never writes LedgerX / observations.  ``text_ocr``
is injectable for tests; when it is ``None`` a private ``TesseractOcr(psm="6")``
is lazily created and closed in ``finally``.  ``fast_ocr`` is optional and is
never created implicitly (pass a WindowsOcr instance explicitly).  No
screenshots are retained.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Optional

from PIL import Image
from rapidfuzz import fuzz

from ..core.matching import fold_homoglyphs
from .inventory_scan import (
    InventoryGridGeometry,
    InventoryScanError,
    InventoryScanResult,
    SUMMARY_KEYS,
    ScanSuggestion,
    ScannedCell,
    StackNameMatch,
    _call_ocr,
    _normalized_lines,
    grid_from_env,
    parse_grid_spec,
)

__all__ = [
    "RELIC_SCAN_GRID_ENV",
    "RELIC_COLUMNS",
    "RELIC_ROWS",
    "RELIC_MIN_QTY",
    "RELIC_MAX_QTY",
    "MAX_RELIC_CANDIDATES",
    "RELIC_ACCEPT_SCORE",
    "RELIC_AMBIGUITY_MARGIN",
    "RELIC_COUNT_WIDTH_FRACTION",
    "RELIC_COUNT_HEIGHT_FRACTION",
    "RELIC_COUNT_TOP_MARGIN_FRACTION",
    "RelicCandidate",
    "coerce_relic_candidates",
    "default_relic_grid",
    "parse_relic_grid_spec",
    "relic_grid_from_env",
    "normalize_relic_ocr_text",
    "relic_quantity_values",
    "parse_relic_quantity",
    "match_relic_name",
    "extract_relic_count_region",
    "scan_inventory_relics",
]

RELIC_SCAN_GRID_ENV = "HAVVFRAME_RELIC_SCAN_GRID"
RELIC_COLUMNS = 5
RELIC_ROWS = 4
#: Relic card counts are positive integers (0/bool are never accepted).
RELIC_MIN_QTY = 1
RELIC_MAX_QTY = 9999
MAX_RELIC_CANDIDATES = 2000
#: Fuzzy fallback over full RU/EN names: only high-confidence unique matches.
RELIC_ACCEPT_SCORE = 95.0
RELIC_AMBIGUITY_MARGIN = 5.0
#: Top-left count crop, relative to the actual cell (calibrated at 240x226).
RELIC_COUNT_WIDTH_FRACTION = 0.42
RELIC_COUNT_HEIGHT_FRACTION = 0.20
#: Count glyphs of lower rows start a few pixels ABOVE the tile top.
RELIC_COUNT_TOP_MARGIN_FRACTION = 0.045

_ERA_ALIASES: dict[str, tuple[str, ...]] = {
    "lith": ("lith", "лит", "пит"),
    "meso": ("meso", "мезо"),
    "neo": ("neo", "нео"),
    "axi": ("axi", "акси"),
    "requiem": ("requiem", "реквием"),
    "vanguard": ("vanguard", "вангард", "авангард"),
}
_ERA_BY_ALIAS: dict[str, str] = {
    alias: era for era, aliases in _ERA_ALIASES.items() for alias in aliases
}

_EDGE_PUNCT = " \t\r\n\u00a0.,;:?\"'«»()[]{}"
_TOKEN_SPLIT_RE = re.compile(r"[^\w$№\\/|!]+", re.UNICODE)
_ROMAN_RE = re.compile(r"^(?:I{1,3}|IV)$")
_QTY_TOKEN_RE = re.compile(r"^[xхХ×]\s*\d", re.UNICODE)
_QTY_LINE_RE = re.compile(
    r"^\s*[xхХ×]\s*([0-9]+)(?=\s|$|[=.,;:'\"|^%*+!?~–—-])"
)


def _plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# --------------------------------------------------------------------------- candidates
@dataclass(frozen=True)
class RelicCandidate:
    """One visible-relic candidate (``ref`` = base_name, e.g. ``Meso V10``)."""

    ref: str
    name: str
    aliases: tuple[str, ...] = ()
    era: str = ""
    code: str = ""

    def __post_init__(self) -> None:
        ref = self.ref.strip() if isinstance(self.ref, str) else ""
        name = self.name.strip() if isinstance(self.name, str) else ""
        if not ref:
            raise ValueError("RelicCandidate.ref must be a non-empty string")
        if not name:
            raise ValueError("RelicCandidate.name must be a non-empty string")
        aliases = self.aliases
        if aliases is None:
            aliases = ()
        elif isinstance(aliases, str):
            aliases = (aliases,)
        try:
            alias_items = tuple(aliases)
        except TypeError:
            raise ValueError("RelicCandidate.aliases must be an iterable of strings") from None
        clean: list[str] = []
        for alias in alias_items:
            if not isinstance(alias, str):
                raise ValueError("RelicCandidate.aliases must contain only strings")
            stripped = alias.strip()
            if stripped:
                clean.append(stripped)
        era = self.era.strip() if isinstance(self.era, str) else ""
        code = self.code.strip() if isinstance(self.code, str) else ""
        object.__setattr__(self, "ref", ref)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "aliases", tuple(clean))
        object.__setattr__(self, "era", era)
        object.__setattr__(self, "code", code)


def coerce_relic_candidates(
    candidates: Any, *, limit: int = MAX_RELIC_CANDIDATES
) -> tuple[RelicCandidate, ...]:
    """Validate candidates (unique refs, bounded); mappings are accepted."""
    if isinstance(candidates, (str, bytes, Mapping)):
        raise ValueError("candidates must be an iterable of RelicCandidate/mapping")
    try:
        items = list(candidates)
    except TypeError:
        raise ValueError("candidates must be an iterable of RelicCandidate/mapping") from None
    if limit is not None and len(items) > int(limit):
        raise ValueError(f"too many candidates: {len(items)} > {int(limit)}")
    out: list[RelicCandidate] = []
    seen: set[str] = set()
    for i, item in enumerate(items):
        if isinstance(item, RelicCandidate):
            cand = item
        elif isinstance(item, Mapping):
            try:
                cand = RelicCandidate(
                    ref=item.get("ref"),  # type: ignore[arg-type]
                    name=item.get("name"),  # type: ignore[arg-type]
                    aliases=item.get("aliases") or (),
                    era=item.get("era") or "",
                    code=item.get("code") or "",
                )
            except (TypeError, ValueError) as exc:
                raise ValueError(f"candidates[{i}]: {exc}") from None
        else:
            raise ValueError(f"candidates[{i}]: expected RelicCandidate or mapping")
        if cand.ref in seen:
            raise ValueError(f"candidates[{i}]: duplicate ref {cand.ref!r}")
        seen.add(cand.ref)
        out.append(cand)
    return tuple(out)


def _derive_era_code(candidate: RelicCandidate) -> tuple[str, str]:
    """Return ``(era, code)``, deriving both from a ``Era Code`` ref if needed."""
    era = candidate.era.strip()
    code = candidate.code.strip()
    if not era or not code:
        parts = candidate.ref.strip().split()
        if len(parts) >= 2:
            if not era:
                era = parts[0]
            if not code:
                code = " ".join(parts[1:])
        elif not era:
            era = candidate.ref.strip()
        elif not code:
            code = candidate.ref.strip()
    return era.capitalize(), code.upper()


# --------------------------------------------------------------------------- geometry
def default_relic_grid(width: int, height: int) -> InventoryGridGeometry:
    """Calibrated proportional 5x4 relic grid (reference 2560x1440 RU UI 100%)."""
    if not _plain_int(width) or not _plain_int(height) or width <= 0 or height <= 0:
        raise ValueError(f"screen size must be positive integers, got {width!r}x{height!r}")
    left = int(round(width * 0.05039))
    top = int(round(height * 0.18472))
    cell_width = max(1, int(round(width * 0.09375)))
    cell_height = max(1, int(round(height * 0.15694)))
    gap_x = max(0, int(round(width * 0.01875)))
    gap_y = max(0, int(round(height * 0.03472)))
    return InventoryGridGeometry(
        RELIC_COLUMNS, RELIC_ROWS, left, top, cell_width, cell_height, gap_x, gap_y
    )


def parse_relic_grid_spec(spec: str) -> InventoryGridGeometry:
    """Parse the relic grid spec with the shared geometry grammar."""
    return parse_grid_spec(spec, env_name=RELIC_SCAN_GRID_ENV)


def relic_grid_from_env(environ: Optional[Mapping[str, str]] = None) -> Optional[InventoryGridGeometry]:
    """Read ``HAVVFRAME_RELIC_SCAN_GRID``; ``None`` when unset/blank."""
    return grid_from_env(environ, env_name=RELIC_SCAN_GRID_ENV)


def extract_relic_count_region(
    image: Image.Image, box: tuple[int, int, int, int]
) -> Optional[Image.Image]:
    """Top-left count crop of a relic cell, including a small margin above it.

At the calibrated 240x226 cell this is 101x55 px: x 0..0.42w and
    y -0.045h..0.20h.  Lower-row count glyphs begin a few pixels above the
    tile top, so cropping only from ``y1`` would clip them.  Returns ``None``
    for degenerate/tiny boxes.
    """
    if not isinstance(image, Image.Image):
        raise TypeError("image must be a PIL.Image.Image")
    if not isinstance(box, (tuple, list)) or len(box) != 4:
        raise ValueError("box must be a 4-integer (x1, y1, x2, y2) tuple")
    try:
        x1, y1, x2, y2 = (int(v) for v in box)
    except (TypeError, ValueError):
        raise ValueError("box must be a 4-integer (x1, y1, x2, y2) tuple") from None
    width = x2 - x1
    height = y2 - y1
    if width <= 0 or height <= 0:
        return None
    margin = max(0, int(round(height * RELIC_COUNT_TOP_MARGIN_FRACTION)))
    crop_x1 = max(0, min(image.width, x1))
    crop_x2 = max(0, min(image.width, x1 + int(round(width * RELIC_COUNT_WIDTH_FRACTION))))
    crop_y1 = max(0, min(image.height, y1 - margin))
    crop_y2 = max(0, min(image.height, y1 + int(round(height * RELIC_COUNT_HEIGHT_FRACTION))))
    if crop_x2 <= crop_x1 or crop_y2 <= crop_y1:
        return None
    return image.crop((crop_x1, crop_y1, crop_x2, crop_y2))


# --------------------------------------------------------------------------- quantity
def _relic_quantity_values_text(value: Any) -> tuple[int, ...]:
    found: set[int] = set()
    for line in _normalized_lines(value):
        match = _QTY_LINE_RE.match(line)
        if match is None:
            continue
        try:
            number = int(match.group(1))
        except ValueError:
            continue
        if RELIC_MIN_QTY <= number <= RELIC_MAX_QTY:
            found.add(number)
    return tuple(sorted(found))


def relic_quantity_values(value: Any) -> tuple[int, ...]:
    """All distinct leading-count values found in ``value`` (``x18`` line etc.)."""
    return _relic_quantity_values_text(value)


def parse_relic_quantity(value: Any) -> Optional[int]:
    """One consistent leading ``x``/``х``/``×`` count, else ``None``.

    Only the start of an OCR line is considered (trailing junk is ignored);
    quantities are 1..9999.  A malformed/zero/ambiguous text returns ``None``.
    """
    found = _relic_quantity_values_text(value)
    return found[0] if len(found) == 1 else None


# --------------------------------------------------------------------------- normalization / code confusion
def _fold_line(line: str) -> str:
    return fold_homoglyphs(str(line)).casefold().replace("ё", "е")


def _raw_tokens(value: Any) -> list[str]:
    """Case-preserving OCR tokens used to distinguish count x from code X."""
    out: list[str] = []
    for line in _normalized_lines(value):
        # Strip a leading count marker BEFORE splitting on whitespace: a real
        # OCR-spaced "х 19" would otherwise yield ["х", "19"] and the digits
        # alone would be (wrongly) treated as a possible relic code.
        without_count = _QTY_LINE_RE.sub(" ", str(line))
        for token in _TOKEN_SPLIT_RE.split(without_count):
            clean = token.strip(_EDGE_PUNCT)
            if clean:
                out.append(clean)
    return out


def normalize_relic_ocr_text(value: Any) -> str:
    """Normalize relic OCR text for fuzzy comparison with RU/EN names.

    Folds Latin look-alikes to Cyrillic, case-folds, ``ё -> е``, maps common
    OCR code confusions (``\\``/``/`` → v, ``\\/``/``/\\`` → w, ``$`` → s,
    ``№`` → n, ``|`` → i), drops line-leading count tokens and punctuation.
    This is a *text* normalization only; conservative matching/ambiguity is
    handled by :func:`match_relic_name`.
    """
    parts: list[str] = []
    for line in _normalized_lines(value):
        text = _QTY_LINE_RE.sub(" ", str(line))
        text = _fold_line(text)
        text = re.sub(r"\\/|/\\", "w", text)
        text = re.sub(r"[\\/]", "v", text)
        text = text.replace("$", "s").replace("№", "n").replace("|", "i")
        text = re.sub(r"[^\w]+", " ", text, flags=re.UNICODE)
        text = " ".join(text.split())
        if text:
            parts.append(text)
    return " ".join(parts)


_FIRST_LETTER_OPTIONS: dict[str, frozenset[str]] = {}
for _letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    _FIRST_LETTER_OPTIONS[_letter] = frozenset({_letter})
_FIRST_LETTER_OPTIONS.update({
    # Cyrillic look-alikes (after fold_homoglyphs Russian OCR tokens are Cyrillic).
    "А": frozenset({"A", "R"}),  # OCR "Аб" is ambiguous between A6 and R6
    "В": frozenset({"B", "V"}),
    "С": frozenset({"C", "S"}),
    "Е": frozenset({"E"}),
    "Н": frozenset({"H"}),
    "К": frozenset({"K"}),
    "М": frozenset({"M"}),
    "О": frozenset({"O"}),
    "Р": frozenset({"P"}),
    "Т": frozenset({"T"}),
    "У": frozenset({"Y"}),
    "Х": frozenset({"X"}),
    "І": frozenset({"I"}),
    "Ј": frozenset({"J"}),
    "$": frozenset({"S"}),
    "№": frozenset({"N"}),
    # Digits at the first position: Tesseract reads "18" for "T8" and "514" for "S14".
    "1": frozenset({"T", "L", "I"}),
    "5": frozenset({"S"}),
    "0": frozenset({"O"}),
    "8": frozenset({"B"}),
    "6": frozenset({"G"}),
    "2": frozenset({"Z"}),
})
_DIGIT_OPTIONS: dict[str, frozenset[str]] = {
    str(d): frozenset({str(d)}) for d in range(10)
}
_DIGIT_OPTIONS.update({
    "O": frozenset({"0"}),
    "О": frozenset({"0"}),
    "I": frozenset({"1"}),
    "L": frozenset({"1"}),
    "І": frozenset({"1"}),
    "|": frozenset({"1"}),
    # In this game font Tesseract reads both 3 and 9 as Cyrillic З: keep both.
    "З": frozenset({"3", "9"}),
    "Б": frozenset({"6"}),
})
_ROMAN_LOOKALIKE_CHARS = frozenset("I|1Іі")
_ETERNA_VARIANTS = frozenset({"ETERNA", "ЕТЕРНА"})


def _interpret_relic_code_token(token: str) -> set[str]:
    """Possible canonical candidate codes for one OCR token (conservative).

    Every genuine ambiguity stays ambiguous (e.g. ``КЗ`` -> {K3, K9},
    ``18`` -> {T8, L8}, ``Аб`` -> {A6, R6}); the caller accepts a code only if
    exactly one candidate of the detected era is possible.
    """
    raw = token.strip(_EDGE_PUNCT)
    if not raw:
        return set()
    folded = _fold_line(raw)
    if not folded:
        return set()
    up = folded.upper()
    if up in _ETERNA_VARIANTS or raw.casefold().replace("ё", "е") == "eterna":
        return {"ETERNA"}
    # Roman numerals: exact I/II/III/IV or pipe/one look-alikes (e.g. "|||").
    roman_text = up.replace("І", "I").replace("|", "I").replace("1", "I")
    if _ROMAN_RE.fullmatch(roman_text):
        return {roman_text}
    if up and all(ch in _ROMAN_LOOKALIKE_CHARS for ch in up):
        return {roman_text} if _ROMAN_RE.fullmatch(roman_text) else set()
    # Slash/backslash-confused first letter: "\10" -> V10, "\/4" -> V4/W4/L4,
    # "\l10" -> V10/W10.  All allowed letters remain possible.
    slash = re.fullmatch(r"([\\/]+)([A-Za-zА-Яа-я]?)(\d+)", raw)
    if slash:
        run, extra, digits = slash.groups()
        if extra and extra.upper() not in {"L", "I"}:
            choices = {extra.upper(), "V", "W"}
        elif extra:
            # The glyph of V/W is often read as "\" followed by "l"/"I".
            choices = {"V", "W"}
        else:
            choices = {"V", "W", "L"}
        if len(digits) > 2:
            return set()
        return {f"{letter}{digits}" for letter in choices}
    if len(up) < 2 or len(up) > 3:
        return set()
    first_options = _FIRST_LETTER_OPTIONS.get(up[0])
    if not first_options:
        return set()
    digit_choices: list[frozenset[str]] = []
    for ch in up[1:]:
        options = _DIGIT_OPTIONS.get(ch)
        if not options:
            return set()
        digit_choices.append(options)
    out: set[str] = set()
    for first in first_options:
        combos = [""]
        for options in digit_choices:
            combos = [prefix + d for prefix in combos for d in options]
        for suffix in combos:
            out.add(first + suffix)
    return out


# --------------------------------------------------------------------------- matching
def _candidate_keys(candidate: RelicCandidate) -> tuple[str, ...]:
    keys: list[str] = []
    seen: set[str] = set()
    for raw in (candidate.name, candidate.ref, *candidate.aliases):
        norm = normalize_relic_ocr_text(raw)
        if norm and norm not in seen:
            seen.add(norm)
            keys.append(norm)
    return tuple(keys)


def _detect_eras(tokens: list[str]) -> set[str]:
    eras: set[str] = set()
    for token in tokens:
        candidates = (
            _fold_line(token),
            str(token).casefold().replace("ё", "е"),
        )
        for candidate in candidates:
            if not candidate:
                continue
            for alias, era in _ERA_BY_ALIAS.items():
                if candidate == alias or (len(alias) >= 3 and alias in candidate):
                    eras.add(era)
    return eras


def _fuzzy_relic_match(
    value: Any,
    candidates: tuple[RelicCandidate, ...],
    era: str,
    accept: float,
    margin: float,
) -> StackNameMatch:
    """High-confidence rapidfuzz fallback over RU/EN candidate names."""
    norm = normalize_relic_ocr_text(value)
    if not norm:
        return StackNameMatch("unknown")
    pool: list[RelicCandidate] = []
    for candidate in candidates:
        if not era or _derive_era_code(candidate)[0].casefold() == era:
            pool.append(candidate)
    if not pool:
        return StackNameMatch("unknown")
    scored: list[tuple[float, int]] = []
    for idx, candidate in enumerate(pool):
        best = 0.0
        for key in _candidate_keys(candidate):
            # Full-length similarity, not a partial prefix score: "Реликвия Лит"
            # alone must never become "Реликвия Лит T9" just because a compact
            # candidate pool has one Lith entry.
            score = float(fuzz.ratio(norm, key))
            if score > best:
                best = score
        if best > 0.0:
            scored.append((best, idx))
    if not scored:
        return StackNameMatch("unknown")
    scored.sort(key=lambda item: (-item[0], item[1]))
    best_score, best_idx = scored[0]
    alternatives = tuple(
        (pool[i].ref, round(score, 2)) for score, i in scored[:5]
    )
    if best_score < accept:
        return StackNameMatch("unknown", None, round(best_score, 2), alternatives)
    second = scored[1][0] if len(scored) > 1 else 0.0
    if len(scored) == 1 or (best_score - second) >= margin:
        return StackNameMatch(
            "matched", pool[best_idx].ref, round(best_score, 2), alternatives
        )
    return StackNameMatch("ambiguous", None, round(best_score, 2), alternatives)


def match_relic_name(
    text: Any,
    candidates: Any,
    *,
    accept: float = RELIC_ACCEPT_SCORE,
    margin: float = RELIC_AMBIGUITY_MARGIN,
) -> StackNameMatch:
    """Conservatively match one OCR text result against relic candidates.

    Structured path: detect the era from the name tokens, expand every
    code-like OCR token through the explicit confusion sets and require
    **exactly one** candidate of that era.  Ambiguous token interpretations
    (``КЗ`` -> K3/K9, ``18`` -> T8/L8, ``Аб`` -> A6/R6, ...) never pick a
    winner.  Only when no code token matched any candidate at all does a
    high-confidence unique rapidfuzz comparison over the RU/EN names run.
    """
    if isinstance(accept, bool) or not isinstance(accept, (int, float)):
        raise ValueError("accept must be a number")
    if isinstance(margin, bool) or not isinstance(margin, (int, float)) or margin < 0:
        raise ValueError("margin must be a non-negative number")
    cands = coerce_relic_candidates(candidates)
    tokens = _raw_tokens(text)
    code_tokens = [
        token for token in tokens if not _QTY_TOKEN_RE.match(token)
    ]
    eras = _detect_eras(code_tokens)
    if len(eras) > 1:
        return StackNameMatch("ambiguous", None, 0.0, ())
    era = next(iter(eras)) if eras else ""
    interpretations: set[str] = set()
    for token in code_tokens:
        interpretations.update(_interpret_relic_code_token(token))
    plausible: list[RelicCandidate] = []
    if era:
        for candidate in cands:
            cand_era, cand_code = _derive_era_code(candidate)
            if cand_era.casefold() == era and cand_code in interpretations:
                plausible.append(candidate)
    if len(plausible) == 1:
        candidate = plausible[0]
        return StackNameMatch("matched", candidate.ref, 100.0, ((candidate.ref, 100.0),))
    if len(plausible) > 1:
        alternatives = tuple((candidate.ref, 100.0) for candidate in plausible[:5])
        return StackNameMatch("ambiguous", None, 100.0, alternatives)
    if interpretations:
        # A code-like token WAS readable but matched no candidate (e.g. a
        # truncated/garbled code).  Never let fuzzy text matching guess a near
        # code in that case (S1 must not silently become S14).
        return StackNameMatch("unknown", None, 0.0, ())
    # No code token at all: a unique high-confidence name match may still help
    # (e.g. OCR dropped the code line entirely).
    return _fuzzy_relic_match(text, cands, era, float(accept), float(margin))


# --------------------------------------------------------------------------- fusion scan
def _source_text(value: Any) -> str:
    lines = _normalized_lines(value)
    return " ".join(lines).strip()


def _source_nonempty(value: Any) -> bool:
    return bool(_source_text(value))


def _scan_with_engines(
    image: Image.Image,
    *,
    text_ocr: Any,
    fast_ocr: Any,
    cands: tuple[RelicCandidate, ...],
    grid: InventoryGridGeometry,
) -> InventoryScanResult:
    candidate_by_ref = {candidate.ref: candidate for candidate in cands}
    boxes = grid.cell_boxes((image.width, image.height))
    cells: list[ScannedCell] = []
    for index, box in boxes:
        cell_crop = image.crop(box)
        try:
            text_result = _call_ocr(text_ocr, cell_crop, variant="mask")
        except Exception as exc:  # noqa: BLE001 - one bad cell must not kill the scan
            cells.append(
                ScannedCell(
                    index=index,
                    box=box,
                    status="error",
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
            continue

        fast_result: Any = None
        fast_error = ""
        if fast_ocr is not None:
            try:
                fast_result = _call_ocr(fast_ocr, cell_crop, variant="color")
            except Exception as exc:  # noqa: BLE001 - fast OCR is optional
                fast_error = f"{type(exc).__name__}: {exc}"

        source_results: list[tuple[str, Any]] = [("text_mask", text_result)]
        if fast_ocr is not None and not fast_error:
            source_results.append(("fast_color", fast_result))
        full_labels = {"text_mask", "fast_color"}
        matches: list[StackNameMatch] = []
        for label, value in source_results:
            if label in full_labels:
                matches.append(match_relic_name(value, cands))

        # Count crop: the text/mask pass is always attempted; text/color is
        # added only when the count is still missing (it can misread a valid
        # "x13" as "x1 34", so it never votes against an already-consistent 13).
        count_crop = extract_relic_count_region(image, box)
        if count_crop is not None:
            try:
                result = _call_ocr(text_ocr, count_crop, variant="mask")
            except Exception:  # noqa: BLE001 - count is auxiliary
                result = None
            if result is not None:
                source_results.append(("text_count_mask", result))

        def qty_values() -> set[int]:
            values: set[int] = set()
            for _label, value in source_results:
                values.update(relic_quantity_values(value))
            return values

        def matched_refs() -> set[str]:
            return {
                match.ref
                for match in matches
                if match.status == "matched" and match.ref
            }

        quantity_values = qty_values()
        refs = matched_refs()
        # A direct disagreement among sources is final (never majority-guess qty).
        conflict = len(quantity_values) > 1 or len(refs) > 1

        x2_called = False
        if not conflict and not quantity_values and count_crop is not None:
            try:
                color_count = _call_ocr(text_ocr, count_crop, variant="color")
            except Exception:  # noqa: BLE001
                color_count = None
            if color_count is not None:
                source_results.append(("text_count_color", color_count))
                quantity_values = qty_values()
                conflict = len(quantity_values) > 1 or len(refs) > 1

        if not conflict and (not quantity_values or not refs):
            # Secondary full-cell gray: resolves OCR-confusable codes and often
            # supplies the missing count for the lower rows.
            try:
                gray_result = _call_ocr(text_ocr, cell_crop, variant="gray")
            except Exception:  # noqa: BLE001
                gray_result = None
            if gray_result is not None:
                source_results.append(("text_gray", gray_result))
                matches.append(match_relic_name(gray_result, cands))
            quantity_values = qty_values()
            refs = matched_refs()
            conflict = len(quantity_values) > 1 or len(refs) > 1

        if not conflict and not quantity_values and count_crop is not None:
            # Fast count badge fallback (very cheap) when text variants missed it.
            if fast_ocr is not None and not fast_error:
                try:
                    fast_count = _call_ocr(fast_ocr, count_crop, variant="mask3")
                except Exception:  # noqa: BLE001
                    fast_count = None
                if fast_count is not None:
                    source_results.append(("fast_count_mask3", fast_count))
                    quantity_values = qty_values()
                    conflict = len(quantity_values) > 1 or len(refs) > 1

        if not conflict and not quantity_values:
            # Last text variant x2: reads the count of the row-2 cells that gray
            # misses (e.g. "Х17 0%" for Meso P4 17).
            if not x2_called:
                try:
                    x2_result = _call_ocr(text_ocr, cell_crop, variant="x2")
                except Exception:  # noqa: BLE001
                    x2_result = None
                x2_called = True
                if x2_result is not None:
                    source_results.append(("text_x2", x2_result))
                    matches.append(match_relic_name(x2_result, cands))
                    quantity_values = qty_values()
                    refs = matched_refs()
                    conflict = len(quantity_values) > 1 or len(refs) > 1

        if not conflict and not refs and not x2_called:
            # Name still unresolved: one more visual variant can disambiguate.
            try:
                x2_result = _call_ocr(text_ocr, cell_crop, variant="x2")
            except Exception:  # noqa: BLE001
                x2_result = None
            x2_called = True
            if x2_result is not None:
                source_results.append(("text_x2", x2_result))
                matches.append(match_relic_name(x2_result, cands))
                refs = matched_refs()
                quantity_values = qty_values()
                conflict = len(quantity_values) > 1 or len(refs) > 1

        raw_texts: list[str] = []
        for _label, value in source_results:
            raw = _source_text(value)
            if raw and raw not in raw_texts:
                raw_texts.append(raw)
        combined_text = " | ".join(raw_texts)
        primary_text = _source_text(text_result)

        quantity = next(iter(quantity_values)) if len(quantity_values) == 1 else None
        matched_ref = next(iter(refs)) if len(refs) == 1 else None
        alternatives: list[tuple[str, float]] = []
        for match in matches:
            for ref, score in match.alternatives:
                if ref not in [r for r, _s in alternatives]:
                    alternatives.append((ref, float(score)))
        alternatives_t = tuple(alternatives[:5])

        if conflict:
            status = "ambiguous"
            ref_out: Optional[str] = None
            qty_out: Optional[int] = None
            score = 0.0
        elif matched_ref is not None:
            ref_out = matched_ref
            score = max(
                (float(m.score) for m in matches if m.ref == matched_ref), default=100.0
            )
            if quantity is not None and quantity > 0:
                status = "matched"
                qty_out = quantity
            else:
                status = "no_qty"
                qty_out = None
        else:
            ref_out = None
            score = 0.0
            qty_out = quantity
            any_ambiguous = any(m.status == "ambiguous" for m in matches)
            any_text = any(_source_nonempty(value) for _l, value in source_results)
            if any_ambiguous:
                status = "ambiguous"
            elif any_text:
                status = "unknown"
            else:
                status = "empty"

        cells.append(
            ScannedCell(
                index=index,
                box=box,
                status=status,
                text=combined_text,
                name=(
                    candidate_by_ref[ref_out].name
                    if ref_out is not None and ref_out in candidate_by_ref
                    else ""
                ),
                qty=qty_out,
                ref=ref_out,
                score=float(score),
                alternatives=alternatives_t,
                match_via="fused" if ref_out is not None else "",
                error="",
            )
        )

    counts = {key: 0 for key in SUMMARY_KEYS}
    counts["scanned"] = len(cells)
    for cell in cells:
        if cell.status in counts and cell.status != "scanned":
            counts[cell.status] += 1

    groups: dict[str, list[ScannedCell]] = {}
    for cell in cells:
        if cell.status == "matched" and cell.ref and cell.qty and cell.qty > 0:
            groups.setdefault(cell.ref, []).append(cell)
    suggestions: list[ScanSuggestion] = []
    conflicts: list[str] = []
    for ref, group in groups.items():
        quantities = {int(cell.qty or 0) for cell in group}
        if len(quantities) != 1:
            conflicts.append(ref)
            continue
        qty = next(iter(quantities))
        if qty <= 0:
            continue
        best = max(group, key=lambda cell: (cell.score, -cell.index))
        candidate = candidate_by_ref.get(ref)
        # ocr_name is the raw OCR evidence from the best cell (not the catalog name).
        # ScannedCell.text holds the fused raw OCR lines for that cell.
        raw_name = best.text or ""
        suggestions.append(
            ScanSuggestion(
                ref=ref,
                name=candidate.name if candidate is not None else (best.name or ref),
                qty=qty,
                cell_indices=tuple(cell.index for cell in group),
                score=best.score,
                ocr_name=raw_name,
                match_via="fused",
            )
        )
    return InventoryScanResult(
        cells=tuple(cells),
        suggestions=tuple(suggestions),
        summary=MappingProxyType(counts),
        conflicts=tuple(conflicts),
    )


def scan_inventory_relics(
    image: Image.Image,
    *,
    text_ocr: Any = None,
    fast_ocr: Any = None,
    candidates: Any,
    grid: Optional[InventoryGridGeometry] = None,
) -> InventoryScanResult:
    """Scan the visible relic grid and return conservative suggestions.

    ``text_ocr`` is the primary Tesseract-psm6-like engine (full cell ``mask``,
    optional count/color variants).  If it is ``None`` a private
    ``TesseractOcr(psm="6")`` is lazily created and closed in ``finally``;
    caller-supplied engines are left open.  ``fast_ocr`` is optional
    Windows-like OCR (never auto-created); it is only read if supplied.
    Per-cell primary-text OCR exceptions become ``error`` cells and do not
    abort the scan; optional fast/count exceptions are ignored for that cell.
    The image is never mutated and this function has no DB/UI/state access.
    """
    if not isinstance(image, Image.Image):
        raise TypeError("image must be a PIL.Image.Image")
    if image.width <= 0 or image.height <= 0:
        raise ValueError("image has an empty size")
    if grid is None:
        grid = default_relic_grid(image.width, image.height)
    elif not isinstance(grid, InventoryGridGeometry):
        raise TypeError("grid must be an InventoryGridGeometry or None")
    cands = coerce_relic_candidates(candidates)
    owned_text = text_ocr is None
    if owned_text:
        try:
            from .ocr import TesseractOcr

            text_ocr = TesseractOcr(psm="6")
        except Exception as exc:  # noqa: BLE001 - clear setup failure
            raise InventoryScanError(
                f"Tesseract OCR engine is unavailable: {type(exc).__name__}: {exc}"
            ) from exc
    try:
        return _scan_with_engines(
            image, text_ocr=text_ocr, fast_ocr=fast_ocr, cands=cands, grid=grid
        )
    finally:
        if owned_text:
            close = getattr(text_ocr, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001 - best-effort private-engine cleanup
                    pass
