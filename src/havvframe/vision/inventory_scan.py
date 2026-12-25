"""Assisted OCR/icon inventory scanner for LedgerX stack rows (read-only).

This module is pure: it never touches the database, the UI or the network and
never writes anything.  The caller supplies a screenshot, an OCR engine (or the
scanner lazily creates one), the *positive stack rows* it is allowed to propose
values for, and optional grid geometry + icon templates.  The result is only a
list of suggestions; confirming them is the job of the existing manual stack
reconciliation (``StackReconcileDialog`` -> ``stack_reconcile_commit``).

Geometry
--------
The default grid is calibrated on real RU Warframe inventory screenshots at
2560x1440 (UI scale 100%): 6 columns x 4 rows, 240x240 px cells starting at
(128, 264), gaps 35/40 px.  :func:`default_stack_grid` scales those proportions
proportionally (reference for 16:9); other layouts/UI scales should be
calibrated through ``HAVVFRAME_SCAN_GRID`` (see :func:`parse_grid_spec`) or an
explicit :class:`InventoryGridGeometry`::

    HAVVFRAME_SCAN_GRID="columns,rows,left,top,cell_width,cell_height,gap_x,gap_y"
    # gap_x / gap_y are optional and default to 0
    HAVVFRAME_SCAN_GRID="6,4,128,264,240,240,35,40"

Each cell is cropped from the screenshot and passed to the injected OCR engine
as ``recognize(crop, variant="mask")`` (or simply ``ocr(crop)`` when the engine
is a plain callable).  The OCR text is split into lines; the *last* line may be
a quantity (``12``, ``x12``, ``× 12``, ``1 200``) and is stripped before the
item name is matched.  Digits inside the item name are never treated as the
quantity.

Quantity badges
---------------
In the real inventory a stack quantity above 1 is shown only as a small badge
in the top-left corner of the tile; the full-cell OCR pass usually does not
read it.  Pass a separate ``badge_ocr`` engine (e.g. Tesseract with
``psm="10"``) to :func:`scan_inventory_stacks`: the badge region (see
:func:`extract_badge_region`) is cropped from the same cell and only a single
integer 2..9999 is accepted (:func:`parse_badge_quantity`).  A valid badge
quantity overrides the cell quantity; without one the cell stays ``no_qty``
(quantity 1 is never inferred).  Badge OCR failures are ignored per cell.

Matching
--------
Names and aliases of the supplied :class:`StackCandidate` objects are
normalized (case-fold, ``ё -> е``, Latin OCR look-alikes folded to Cyrillic,
punctuation/extra spaces) and compared with
``rapidfuzz.fuzz.WRatio``.  A unique exact normalized match wins; otherwise the
best score must reach :data:`SCAN_ACCEPT_SCORE` and beat the runner-up by
:data:`SCAN_AMBIGUITY_MARGIN`.  Otherwise the cell is ``ambiguous`` (a close
runner-up exists) or ``unknown``.

Owned candidates (``unseen=False``) are matched in their own index first and
their result is authoritative: a matched or ambiguous owned name is never
changed by discovery candidates.  Only an ``unknown`` owned result falls back
to the separate ``unseen`` index (so a new Prime blueprint can still be found
when no owned row is close).

Icons (optional, uncalibrated)
------------------------------
:class:`IconTemplateIndex` is a lightweight average-hash + thumbnail distance
over synthetic/PIL images.  Its keys must equal candidate refs.  No game
templates are bundled and the defaults are not calibrated for real screenshots.
When OCR is ambiguous/unknown (or only a quantity was read), the top region of
the cell is matched against the index and a confident icon may pick/identify a
candidate.  OCR still wins whenever it produced a unique match, and an icon
never supplies a quantity: a suggestion always needs a positive parsed number.

Duplicate cells
---------------
Cells that resolve to the same ref with the same positive quantity collapse
into one suggestion carrying all ``cell_indices``.  If two cells disagree about
the quantity, the ref is excluded from ``suggestions`` and listed in
``conflicts`` (the cells stay ``matched`` for transparency).

Presence-only discovery
-----------------------
A candidate may be flagged ``unseen=True`` (a catalog-backed item that is not
in the current LedgerX stack rows).  Unseen candidates never change how a
quantity is read: a positive quantity is still a normal suggestion (marked
``provisional``).  When a matched unseen candidate has no readable quantity
(cell status ``no_qty``) the scan additionally reports one :class:`ScanPresence`
per ref in :attr:`InventoryScanResult.presence`.  A presence entry only proves
that the name was seen: it carries cell indices, never a measured quantity (the
persistence layer records a provisional qty=1 placeholder for it).  Presence is
never emitted for an owned/regular candidate, nor for a ref that already has a
suggestion or a quantity conflict in the same scan; duplicate tiles collapse
into one entry and are never summed.  Regular candidates behave exactly as
before.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Iterable, Mapping, NamedTuple, Optional

from PIL import Image
from rapidfuzz import fuzz

from ..core.matching import fold_homoglyphs

__all__ = [
    "MAX_SCAN_CELLS",
    "MAX_SCAN_CANDIDATES",
    "SCAN_GRID_ENV",
    "SCAN_ACCEPT_SCORE",
    "SCAN_AMBIGUITY_MARGIN",
    "ICON_REGION_FRACTION",
    "BADGE_X0_FRACTION",
    "BADGE_X1_FRACTION",
    "BADGE_Y0_FRACTION",
    "BADGE_Y1_FRACTION",
    "BADGE_MIN_QTY",
    "BADGE_MAX_QTY",
    "SUMMARY_KEYS",
    "InventoryScanError",
    "InventoryGridGeometry",
    "default_stack_grid",
    "parse_grid_spec",
    "grid_from_env",
    "StackCandidate",
    "StackNameMatch",
    "ScannedCell",
    "ScanSuggestion",
    "ScanPresence",
    "InventoryScanResult",
    "normalize_scan_text",
    "parse_stack_cell_text",
    "parse_badge_quantity",
    "match_stack_name",
    "coerce_scan_candidates",
    "extract_icon_region",
    "extract_badge_region",
    "IconMatch",
    "IconTemplateIndex",
    "scan_inventory_stacks",
]

#: Hard cap on the number of grid cells one scan may crop/OCR (5x100 etc.).
MAX_SCAN_CELLS = 500
#: Hard cap on the number of candidate rows the scanner accepts.  The OCR
#: monitor pool is the owned LedgerX stack rows (~1k) plus the full conservative
#: game-item registry (~3.3k unseen), so 2000 would drop registry candidates.
MAX_SCAN_CANDIDATES = 6000
#: Environment variable holding the optional grid calibration spec.
SCAN_GRID_ENV = "HAVVFRAME_SCAN_GRID"
#: Minimum fuzzy score (0..100) for a non-exact name match.
SCAN_ACCEPT_SCORE = 88.0
#: Minimum lead over the runner-up for a unique fuzzy match.
SCAN_AMBIGUITY_MARGIN = 5.0
#: Upper part of a cell (icon area) used for optional icon matching.
ICON_REGION_FRACTION = 0.7
#: Top-left quantity-badge box, relative to the cell (calibrated at 240x240:
#: x 48..78, y 8..44).  The narrow box avoids reading neighbouring art.
BADGE_X0_FRACTION = 0.200
BADGE_X1_FRACTION = 0.325
BADGE_Y0_FRACTION = 0.033
BADGE_Y1_FRACTION = 0.183
#: A badge exists only for quantities above 1 (1 is never inferred).
BADGE_MIN_QTY = 2
BADGE_MAX_QTY = 9999
#: Keys always present in :attr:`InventoryScanResult.summary`.
SUMMARY_KEYS = (
    "scanned", "empty", "matched", "ambiguous", "unknown", "no_qty", "error",
)

_MAX_MATCH_ALTERNATIVES = 5
_MIN_FUZZY_QUERY_LEN = 2
_MAX_ICON_ALTERNATIVES = 3


class InventoryScanError(RuntimeError):
    """The scan could not be set up (e.g. no OCR engine could be created)."""


def _plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# --------------------------------------------------------------------------- geometry
@dataclass(frozen=True)
class InventoryGridGeometry:
    """Rectangular grid of inventory cells in screen pixels.

    Validation happens in ``__post_init__``: positive columns/rows/cell sizes,
    non-negative offsets and gaps, at most :data:`MAX_SCAN_CELLS` cells.
    """

    columns: int
    rows: int
    left: int
    top: int
    cell_width: int
    cell_height: int
    gap_x: int = 0
    gap_y: int = 0

    def __post_init__(self) -> None:
        for name in ("columns", "rows", "cell_width", "cell_height"):
            value = getattr(self, name)
            if not _plain_int(value) or value <= 0:
                raise ValueError(f"{name} must be a positive integer, got {value!r}")
        for name in ("left", "top", "gap_x", "gap_y"):
            value = getattr(self, name)
            if not _plain_int(value) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer, got {value!r}")
        total = self.columns * self.rows
        if total > MAX_SCAN_CELLS:
            raise ValueError(
                f"grid has {total} cells; the maximum is {MAX_SCAN_CELLS} "
                f"({self.columns}x{self.rows})"
            )

    @property
    def cell_count(self) -> int:
        return int(self.columns) * int(self.rows)

    def as_dict(self) -> dict[str, int]:
        return {
            "columns": self.columns,
            "rows": self.rows,
            "left": self.left,
            "top": self.top,
            "cell_width": self.cell_width,
            "cell_height": self.cell_height,
            "gap_x": self.gap_x,
            "gap_y": self.gap_y,
        }

    def cell_boxes(self, image_size: tuple[int, int]) -> list[tuple[int, tuple[int, int, int, int]]]:
        """Row-major ``(index, (x1, y1, x2, y2))`` boxes clamped to the image.

        Indices are kept stable even when cells fall outside the image; boxes
        that would be completely outside (or collapse to zero area after
        clamping) are omitted.
        """
        if not isinstance(image_size, (tuple, list)) or len(image_size) != 2:
            raise ValueError("image_size must be a (width, height) pair")
        width, height = image_size
        if not _plain_int(width) or not _plain_int(height) or width <= 0 or height <= 0:
            raise ValueError(f"image_size must be positive integers, got {image_size!r}")
        out: list[tuple[int, tuple[int, int, int, int]]] = []
        index = 0
        for row in range(self.rows):
            y1 = self.top + row * (self.cell_height + self.gap_y)
            y2 = y1 + self.cell_height
            for col in range(self.columns):
                x1 = self.left + col * (self.cell_width + self.gap_x)
                x2 = x1 + self.cell_width
                cx1, cy1 = max(0, min(width, x1)), max(0, min(height, y1))
                cx2, cy2 = max(0, min(width, x2)), max(0, min(height, y2))
                if cx2 > cx1 and cy2 > cy1:
                    out.append((index, (cx1, cy1, cx2, cy2)))
                index += 1
        return out


def default_stack_grid(width: int, height: int) -> InventoryGridGeometry:
    """Calibrated proportional stack grid (6x4; reference 2560x1440 RU UI 100%).

    The real-screen calibration is left=0.05W, top=0.18333H, cell_w=0.09375W,
    cell_h=0.16667H, gap_x=0.013672W, gap_y=0.02778H, giving
    ``6,4,128,264,240,240,35,40`` at 2560x1440.  Fractions are rounded per
    screen size (geometries in other aspect ratios/UI scales may need explicit
    calibration via ``HAVVFRAME_SCAN_GRID``).
    """
    if not _plain_int(width) or not _plain_int(height) or width <= 0 or height <= 0:
        raise ValueError(f"screen size must be positive integers, got {width!r}x{height!r}")
    left = int(round(width * 0.05))
    top = int(round(height * 0.18333))
    cell_width = max(1, int(round(width * 0.09375)))
    cell_height = max(1, int(round(height * 0.16667)))
    gap_x = max(0, int(round(width * 0.013672)))
    gap_y = max(0, int(round(height * 0.02778)))
    return InventoryGridGeometry(6, 4, left, top, cell_width, cell_height, gap_x, gap_y)


def parse_grid_spec(spec: str, *, env_name: str = SCAN_GRID_ENV) -> InventoryGridGeometry:
    """Parse ``"cols,rows,left,top,cell_w,cell_h[,gap_x[,gap_y]]"``.

    Comma, semicolon and whitespace separators are accepted.  Raises
    :class:`ValueError` with a message naming ``env_name`` (default
    ``HAVVFRAME_SCAN_GRID``) for malformed or invalid geometry.
    """
    env_name = str(env_name or SCAN_GRID_ENV)
    if not isinstance(spec, str):
        raise ValueError(f"{env_name}: expected a comma-separated string")
    text = spec.strip()
    if not text:
        raise ValueError(
            f"{env_name}: empty spec; expected "
            "'columns,rows,left,top,cell_width,cell_height[,gap_x[,gap_y]]'"
        )
    tokens = [token for token in re.split(r"[\s,;]+", text) if token]
    if not 6 <= len(tokens) <= 8:
        raise ValueError(
            f"{env_name}: expected 6..8 integers "
            "'columns,rows,left,top,cell_width,cell_height[,gap_x[,gap_y]]', "
            f"got {len(tokens)} value(s) in {spec!r}"
        )
    try:
        values = [int(token, 10) for token in tokens]
    except ValueError:
        raise ValueError(
            f"{env_name}: non-integer value in {spec!r}; expected integers only"
        ) from None
    values.extend([0] * (8 - len(values)))
    try:
        return InventoryGridGeometry(*values)
    except ValueError as exc:
        raise ValueError(f"{env_name}: {exc}") from None


def grid_from_env(
    environ: Optional[Mapping[str, str]] = None, *, env_name: str = SCAN_GRID_ENV
) -> Optional[InventoryGridGeometry]:
    """Read and parse ``env_name`` (default ``HAVVFRAME_SCAN_GRID``); unset -> None."""
    env = os.environ if environ is None else environ
    raw = env.get(env_name)
    if raw is None or not str(raw).strip():
        return None
    return parse_grid_spec(str(raw), env_name=env_name)


# --------------------------------------------------------------------------- candidates / results
@dataclass(frozen=True)
class StackCandidate:
    """One stack candidate the scanner may match.

    ``unseen=True`` marks a catalog-backed candidate that is not in the current
    LedgerX stack rows: only such candidates may produce presence-only evidence
    (and suggestions flagged ``provisional``).  The default ``False`` keeps the
    existing owned-row behaviour.
    """

    ref: str
    name: str
    aliases: tuple[str, ...] = ()
    section: str = "stack"
    unseen: bool = False

    def __post_init__(self) -> None:
        ref = self.ref.strip() if isinstance(self.ref, str) else ""
        name = self.name.strip() if isinstance(self.name, str) else ""
        if not ref:
            raise ValueError("StackCandidate.ref must be a non-empty string")
        if not name:
            raise ValueError("StackCandidate.name must be a non-empty string")
        aliases = self.aliases
        if aliases is None:
            aliases = ()
        elif isinstance(aliases, str):
            aliases = (aliases,)
        try:
            alias_items = tuple(aliases)
        except TypeError:
            raise ValueError("StackCandidate.aliases must be an iterable of strings") from None
        clean_aliases: list[str] = []
        for alias in alias_items:
            if not isinstance(alias, str):
                raise ValueError("StackCandidate.aliases must contain only strings")
            stripped = alias.strip()
            if stripped:
                clean_aliases.append(stripped)
        section = self.section.strip() if isinstance(self.section, str) else ""
        if not section:
            raise ValueError("StackCandidate.section must be a non-empty string")
        if not isinstance(self.unseen, bool):
            raise ValueError("StackCandidate.unseen must be a bool")
        object.__setattr__(self, "ref", ref)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "aliases", tuple(clean_aliases))
        object.__setattr__(self, "section", section)


def coerce_scan_candidates(
    candidates: Any, *, limit: int = MAX_SCAN_CANDIDATES
) -> tuple[StackCandidate, ...]:
    """Validate a candidate list (stack section only, unique refs, bounded).

    Accepts :class:`StackCandidate` objects or mappings with ``ref``/``name``/
    optional ``aliases``/``section``.  Raises :class:`ValueError` for invalid
    input; an empty list is allowed here (each cell then stays ``unknown``) but
    the application refuses to start a scan without candidates.
    """
    if isinstance(candidates, (str, bytes, Mapping)):
        raise ValueError("candidates must be an iterable of StackCandidate/mapping")
    try:
        items = list(candidates)
    except TypeError:
        raise ValueError("candidates must be an iterable of StackCandidate/mapping") from None
    if limit is not None and len(items) > int(limit):
        raise ValueError(f"too many candidates: {len(items)} > {int(limit)}")
    out: list[StackCandidate] = []
    seen: set[str] = set()
    for i, item in enumerate(items):
        if isinstance(item, StackCandidate):
            cand = item
        elif isinstance(item, Mapping):
            try:
                cand = StackCandidate(
                    ref=item.get("ref"),  # type: ignore[arg-type]
                    name=item.get("name"),  # type: ignore[arg-type]
                    aliases=item.get("aliases") or (),
                    section=item.get("section") or "stack",
                    unseen=item.get("unseen", False),
                )
            except (TypeError, ValueError) as exc:
                raise ValueError(f"candidates[{i}]: {exc}") from None
        else:
            raise ValueError(f"candidates[{i}]: expected StackCandidate or mapping")
        if str(cand.section).strip().lower() != "stack":
            raise ValueError(
                f"candidates[{i}]: section must be 'stack', got {cand.section!r}"
            )
        if cand.ref in seen:
            raise ValueError(f"candidates[{i}]: duplicate ref {cand.ref!r}")
        seen.add(cand.ref)
        out.append(cand)
    return tuple(out)


@dataclass(frozen=True)
class ScannedCell:
    """Outcome of one grid cell (crop + OCR + optional icon lookup)."""

    index: int
    box: tuple[int, int, int, int]
    status: str
    text: str = ""
    name: str = ""
    qty: Optional[int] = None
    ref: Optional[str] = None
    score: float = 0.0
    alternatives: tuple[tuple[str, float], ...] = ()
    match_via: str = ""
    icon_key: Optional[str] = None
    icon_distance: Optional[float] = None
    error: str = ""


@dataclass(frozen=True)
class ScanSuggestion:
    """A unique positive quantity proposed for one stack candidate.

    ``provisional`` is True only when the ref came from an ``unseen``
    catalog candidate (a new-item sighting that still needs manual review); the
    default keeps regular owned-row suggestions unchanged.
    """

    ref: str
    name: str
    qty: int
    cell_indices: tuple[int, ...] = ()
    score: float = 0.0
    ocr_name: str = ""
    match_via: str = ""
    provisional: bool = False


@dataclass(frozen=True)
class ScanPresence:
    """Presence-only evidence for one matched ``unseen`` candidate.

    There is deliberately no ``qty``: the scanner only proves that the name was
    seen in these cells.  The caller/persistence layer may record a provisional
    placeholder, but the scanner never guesses, sums or infers a quantity.
    """

    ref: str
    name: str
    cell_indices: tuple[int, ...] = ()
    score: float = 0.0
    ocr_name: str = ""
    match_via: str = ""


@dataclass(frozen=True)
class InventoryScanResult:
    """Pure result of :func:`scan_inventory_stacks` (never applied anywhere)."""

    cells: tuple[ScannedCell, ...] = ()
    suggestions: tuple[ScanSuggestion, ...] = ()
    summary: Mapping[str, int] = field(default_factory=dict)
    conflicts: tuple[str, ...] = ()
    presence: tuple[ScanPresence, ...] = ()

    def suggestion_for(self, ref: str) -> Optional[ScanSuggestion]:
        for suggestion in self.suggestions:
            if suggestion.ref == ref:
                return suggestion
        return None

    def presence_for(self, ref: str) -> Optional[ScanPresence]:
        for presence in self.presence:
            if presence.ref == ref:
                return presence
        return None


@dataclass(frozen=True)
class StackNameMatch:
    """Result of matching one OCR name against the candidates."""

    status: str
    ref: Optional[str] = None
    score: float = 0.0
    alternatives: tuple[tuple[str, float], ...] = ()


# --------------------------------------------------------------------------- text parsing
_WS_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[\W_]+", re.UNICODE)
_QTY_PREFIX = r"[xXхХ×]\s*"
_QTY_VALID_RE = re.compile(
    r"^(?:" + _QTY_PREFIX + r")?(?P<num>\d+|\d{1,3}(?:[ ,\u00a0]\d{3})+)$"
)
_QTY_LIKE_RE = re.compile(
    r"^(?:" + _QTY_PREFIX + r")?[+-]?\d[\d\s.,\u00a0]*[xXхХ×]?$"
)
#: Punctuation Tesseract may glue around a badge digit ("2.", ":3,"); a
#: leading sign is deliberately NOT stripped so "-3"/"+3" are rejected.
_BADGE_EDGE_CHARS = " \t\r\n\u00a0.,;:!?'\"«»()[]{}"
_BADGE_DIGITS_RE = re.compile(r"^[0-9]+$")


def normalize_scan_text(value: Any) -> str:
    """Fold Latin OCR look-alikes, case-fold, ``ё -> е``, strip punctuation."""
    text = "" if value is None else str(value)
    text = fold_homoglyphs(text).casefold().replace("ё", "е")
    text = _NON_WORD_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()


def _normalized_lines(value: Any) -> list[str]:
    """Get non-empty stripped OCR lines from a string or an OcrResult-like."""
    raw_lines: Optional[Iterable[Any]] = None
    if value is not None:
        if isinstance(value, Mapping):
            lines_attr = value.get("lines")
        else:
            lines_attr = getattr(value, "lines", None)
        if lines_attr:
            try:
                raw_lines = list(lines_attr)
            except TypeError:
                raw_lines = None
    if raw_lines is None:
        if isinstance(value, str):
            raw = value
        else:
            if isinstance(value, Mapping):
                text_attr = value.get("text")
            else:
                text_attr = getattr(value, "text", None)
            raw = text_attr if isinstance(text_attr, str) else ("" if value is None else str(value))
        raw_lines = raw.splitlines()
    out: list[str] = []
    for line in raw_lines:
        clean = " ".join(str(line).replace("\u00a0", " ").split())
        if clean:
            out.append(clean)
    return out


def _parse_lines(lines: Iterable[str]) -> tuple[str, Optional[int]]:
    cleaned = [str(line).strip() for line in lines if str(line).strip()]
    if not cleaned:
        return "", None
    last = cleaned[-1]
    qty: Optional[int] = None
    name_lines = cleaned
    match = _QTY_VALID_RE.fullmatch(last)
    if match is not None:
        name_lines = cleaned[:-1]
        digits = re.sub(r"[ ,\u00a0]", "", match.group("num"))
        try:
            value = int(digits)
        except ValueError:
            value = 0
        if value > 0:
            qty = value
    elif _QTY_LIKE_RE.fullmatch(last) is not None:
        # Looks like a quantity but is not a valid positive integer (0, -3,
        # 12.5, "x", ...): drop it from the name, never guess a number.
        name_lines = cleaned[:-1]
    return " ".join(name_lines).strip(), qty


def parse_stack_cell_text(text: Any) -> tuple[str, Optional[int]]:
    """Split OCR text into ``(name, qty|None)``.

    Empty/whitespace text gives ``("", None)``.  Only the *last* non-empty
    line is considered as a quantity; digits inside the item name stay there.
    Accepted positive quantity forms: ``12``, ``x12``, ``× 12`` and simple
    thousands grouping (``1 200``).  A line that looks like a malformed, zero
    or negative quantity (``0``, ``-3``, ``12.5``, ...) is dropped from the
    name and yields ``None``; other trailing text stays part of the name with
    ``qty=None``.  A string or an ``OcrResult``-like object (its ``lines`` win
    over ``text``) is accepted.
    """
    return _parse_lines(_normalized_lines(text))


def parse_badge_quantity(text: Any) -> Optional[int]:
    """Strictly parse a top-left badge read: a single integer 2..9999.

    Accepts a string or an ``OcrResult``-like object.  Every non-empty line is
    stripped of surrounding whitespace/punctuation; the whole result must
    contain exactly one token consisting only of ASCII digits and representing
    an integer in :data:`BADGE_MIN_QTY`..:data:`BADGE_MAX_QTY`.  Garbage
    (``—``, ``-=``, ``=``, ``р``), 0/1, negatives, multiple numbers, booleans
    and out-of-range values return ``None`` (quantity 1 is never inferred).
    """
    tokens: list[str] = []
    for line in _normalized_lines(text):
        token = line.strip(_BADGE_EDGE_CHARS)
        if token:
            tokens.append(token)
    if len(tokens) != 1:
        return None
    token = tokens[0]
    if not _BADGE_DIGITS_RE.fullmatch(token) or len(token) > 4:
        return None
    value = int(token)
    if value < BADGE_MIN_QTY or value > BADGE_MAX_QTY:
        return None
    return value


# --------------------------------------------------------------------------- name matching
def _candidate_keys(candidate: StackCandidate) -> tuple[str, ...]:
    keys: list[str] = []
    seen: set[str] = set()
    for raw in (candidate.name, *candidate.aliases):
        normalized = normalize_scan_text(raw)
        if normalized and normalized not in seen:
            seen.add(normalized)
            keys.append(normalized)
    return tuple(keys)


def _build_name_index(
    candidates: tuple[StackCandidate, ...],
) -> tuple[tuple[tuple[StackCandidate, tuple[str, ...]], ...], dict[str, tuple[int, ...]]]:
    entries: list[tuple[StackCandidate, tuple[str, ...]]] = []
    exact: dict[str, list[int]] = {}
    for idx, candidate in enumerate(candidates):
        keys = _candidate_keys(candidate)
        entries.append((candidate, keys))
        for key in keys:
            exact.setdefault(key, []).append(idx)
    return tuple(entries), {key: tuple(value) for key, value in exact.items()}


def _match_in_index(
    text: Any,
    entries: tuple[tuple[StackCandidate, tuple[str, ...]], ...],
    exact: Mapping[str, tuple[int, ...]],
    accept: float,
    margin: float,
) -> StackNameMatch:
    query = normalize_scan_text(text)
    if not query:
        return StackNameMatch("unknown")
    hits = exact.get(query)
    if hits:
        unique_hits = list(dict.fromkeys(hits))
        if len(unique_hits) == 1:
            cand = entries[unique_hits[0]][0]
            return StackNameMatch("matched", cand.ref, 100.0, ((cand.ref, 100.0),))
        alternatives = tuple(
            (entries[i][0].ref, 100.0) for i in unique_hits[:_MAX_MATCH_ALTERNATIVES]
        )
        return StackNameMatch("ambiguous", None, 100.0, alternatives)
    scored: list[tuple[float, int]] = []
    for idx, (_candidate, keys) in enumerate(entries):
        best = 0.0
        for key in keys:
            score = float(fuzz.WRatio(query, key))
            if score > best:
                best = score
        if best > 0.0:
            scored.append((best, idx))
    if not scored:
        return StackNameMatch("unknown")
    scored.sort(key=lambda item: (-item[0], item[1]))
    best_score, best_idx = scored[0]
    alternatives = tuple(
        (entries[i][0].ref, round(score, 2)) for score, i in scored[:_MAX_MATCH_ALTERNATIVES]
    )
    if len(query) < _MIN_FUZZY_QUERY_LEN or best_score < accept:
        return StackNameMatch("unknown", None, round(best_score, 2), alternatives)
    second = scored[1][0] if len(scored) > 1 else 0.0
    if len(scored) == 1 or (best_score - second) >= margin:
        ref = entries[best_idx][0].ref
        return StackNameMatch("matched", ref, round(best_score, 2), alternatives)
    return StackNameMatch("ambiguous", None, round(best_score, 2), alternatives)


def _build_split_name_index(
    candidates: tuple[StackCandidate, ...],
) -> tuple[
    tuple[tuple[StackCandidate, tuple[str, ...]], ...],
    dict[str, tuple[int, ...]],
    tuple[tuple[StackCandidate, tuple[str, ...]], ...],
    dict[str, tuple[int, ...]],
]:
    """Build separate owned and unseen (discovery) indexes."""
    owned = tuple(candidate for candidate in candidates if not candidate.unseen)
    unseen = tuple(candidate for candidate in candidates if candidate.unseen)
    owned_entries, owned_exact = _build_name_index(owned)
    unseen_entries, unseen_exact = _build_name_index(unseen)
    return owned_entries, owned_exact, unseen_entries, unseen_exact


def _match_in_split_index(
    text: Any,
    owned_entries: tuple[tuple[StackCandidate, tuple[str, ...]], ...],
    owned_exact: Mapping[str, tuple[int, ...]],
    unseen_entries: tuple[tuple[StackCandidate, tuple[str, ...]], ...],
    unseen_exact: Mapping[str, tuple[int, ...]],
    accept: float,
    margin: float,
) -> StackNameMatch:
    """Match owned candidates first; discovery candidates must never alter them.

    An owned ``matched``/``ambiguous``/``unknown`` result is returned as-is
    unless it is ``unknown``.  Only then is the separate unseen-candidate index
    consulted, so an unseen ``build_aliases`` key (e.g. the core name of a
    blueprint) can never turn an owned match into an ambiguity or outscore an
    owned component.  An owned match is never reinterpreted as a new item.
    """
    owned_match = _match_in_index(
        text, owned_entries, owned_exact, accept, margin
    )
    if owned_match.status != "unknown" or not unseen_entries:
        return owned_match
    return _match_in_index(text, unseen_entries, unseen_exact, accept, margin)


def match_stack_name(
    text: Any,
    candidates: Any,
    *,
    accept: float = SCAN_ACCEPT_SCORE,
    margin: float = SCAN_AMBIGUITY_MARGIN,
) -> StackNameMatch:
    """Match one OCR name against candidate names/aliases.

    Exact normalized matches win; fuzzy matches need ``accept`` and a lead of
    at least ``margin`` over the runner-up.  Close runner-ups -> ``ambiguous``
    with ``alternatives``; low scores -> ``unknown``.

    Owned candidates (``unseen=False``) are matched first: their result is
    authoritative and only an ``unknown`` owned result falls back to the
    separate ``unseen`` discovery index.  This keeps the owned-row behaviour
    (and fuzzy costs) unchanged when discovery candidates share the pool.
    """
    if not isinstance(accept, (int, float)) or isinstance(accept, bool):
        raise ValueError("accept must be a number")
    if not isinstance(margin, (int, float)) or isinstance(margin, bool) or margin < 0:
        raise ValueError("margin must be a non-negative number")
    cands = coerce_scan_candidates(candidates)
    owned_entries, owned_exact, unseen_entries, unseen_exact = (
        _build_split_name_index(cands)
    )
    return _match_in_split_index(
        text,
        owned_entries,
        owned_exact,
        unseen_entries,
        unseen_exact,
        float(accept),
        float(margin),
    )


# --------------------------------------------------------------------------- icon matching
class IconMatch(NamedTuple):
    """Result of :meth:`IconTemplateIndex.match`: key (or None), distance, top list."""

    key: Optional[str]
    distance: float
    alternatives: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class _IconSignature:
    bits: int
    thumb: bytes


def _icon_signature(image: Image.Image, hash_size: int, thumb_size: int) -> _IconSignature:
    rgb = image.convert("RGB")
    gray = rgb.convert("L").resize((hash_size, hash_size), Image.Resampling.BILINEAR)
    values = gray.tobytes()
    mean = sum(values) / float(len(values)) if values else 0.0
    bits = 0
    for value in values:
        bits = (bits << 1) | (1 if value >= mean else 0)
    thumb = rgb.resize((thumb_size, thumb_size), Image.Resampling.BILINEAR).tobytes()
    return _IconSignature(bits, thumb)


def _icon_distance(a: _IconSignature, b: _IconSignature, bits_len: int, thumb_len: int) -> float:
    hash_part = (a.bits ^ b.bits).bit_count() / float(bits_len) if bits_len else 0.0
    if thumb_len:
        total = sum(abs(x - y) for x, y in zip(a.thumb, b.thumb))
        thumb_part = total / (255.0 * thumb_len)
    else:
        thumb_part = 0.0
    return 0.5 * hash_part + 0.5 * thumb_part


class IconTemplateIndex:
    """Optional tiny-image matcher: 8x8 average hash + 16x16 thumbnail distance.

    ``templates`` maps *candidate refs* to PIL images (the icon area of a cell,
    top ~70%).  ``match(icon_crop)`` returns ``(key|None, distance, alternatives)``.
    A key is returned only when the best distance is at most ``max_distance``
    and beats the runner-up by at least ``margin``.  Distances are in 0..1
    (lower is closer).  These defaults are NOT calibrated against the game and
    no templates are bundled.
    """

    def __init__(
        self,
        templates: Mapping[str, Image.Image],
        *,
        hash_size: int = 8,
        thumb_size: int = 16,
        max_distance: float = 0.12,
        margin: float = 0.04,
    ) -> None:
        if not isinstance(templates, Mapping):
            raise TypeError("templates must be a mapping of ref -> PIL.Image.Image")
        if not _plain_int(hash_size) or hash_size <= 0:
            raise ValueError("hash_size must be a positive integer")
        if not _plain_int(thumb_size) or thumb_size <= 0:
            raise ValueError("thumb_size must be a positive integer")
        if not isinstance(max_distance, (int, float)) or isinstance(max_distance, bool):
            raise ValueError("max_distance must be a number in 0..1")
        if not 0.0 <= float(max_distance) <= 1.0:
            raise ValueError("max_distance must be in 0..1")
        if not isinstance(margin, (int, float)) or isinstance(margin, bool):
            raise ValueError("margin must be a non-negative number")
        if float(margin) < 0.0:
            raise ValueError("margin must be a non-negative number")
        names: list[str] = []
        signatures: list[_IconSignature] = []
        for key, template in templates.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("icon template keys must be non-empty strings")
            if not isinstance(template, Image.Image):
                raise TypeError(f"template {key!r} is not a PIL.Image.Image")
            if template.width <= 0 or template.height <= 0:
                raise ValueError(f"template {key!r} has an empty image")
            names.append(key)
            signatures.append(_icon_signature(template, int(hash_size), int(thumb_size)))
        self.hash_size = int(hash_size)
        self.thumb_size = int(thumb_size)
        self.max_distance = float(max_distance)
        self.margin = float(margin)
        self._names = tuple(names)
        self._signatures = tuple(signatures)
        self._bits_len = self.hash_size * self.hash_size
        self._thumb_len = self.thumb_size * self.thumb_size * 3

    def __len__(self) -> int:
        return len(self._names)

    def match(self, icon_crop: Image.Image) -> IconMatch:
        if not isinstance(icon_crop, Image.Image):
            raise TypeError("icon_crop must be a PIL.Image.Image")
        if not self._signatures:
            return IconMatch(None, 1.0, ())
        if icon_crop.width <= 0 or icon_crop.height <= 0:
            raise ValueError("icon_crop has an empty image")
        signature = _icon_signature(icon_crop, self.hash_size, self.thumb_size)
        distances = [
            (
                round(
                    _icon_distance(signature, other, self._bits_len, self._thumb_len), 6
                ),
                idx,
            )
            for idx, other in enumerate(self._signatures)
        ]
        distances.sort(key=lambda item: (item[0], self._names[item[1]]))
        alternatives = tuple(
            (self._names[idx], distance)
            for distance, idx in distances[:_MAX_ICON_ALTERNATIVES]
        )
        best_distance, best_idx = distances[0]
        if len(distances) > 1:
            gap = distances[1][0] - best_distance
            unique = gap > 0.0 and gap >= self.margin
        else:
            unique = True
        confident = best_distance <= self.max_distance and unique
        return IconMatch(
            self._names[best_idx] if confident else None,
            best_distance,
            alternatives,
        )


def extract_icon_region(
    cell_crop: Image.Image, fraction: float = ICON_REGION_FRACTION
) -> Image.Image:
    """Return the top part of a cell crop (where the item icon is expected)."""
    if not isinstance(cell_crop, Image.Image):
        raise TypeError("cell_crop must be a PIL.Image.Image")
    if not isinstance(fraction, (int, float)) or isinstance(fraction, bool):
        raise ValueError("fraction must be a number in (0, 1]")
    if not 0.0 < float(fraction) <= 1.0:
        raise ValueError("fraction must be in (0, 1]")
    height = max(1, int(round(cell_crop.height * float(fraction))))
    return cell_crop.crop((0, 0, cell_crop.width, height))


def extract_badge_region(cell_crop: Image.Image) -> Optional[Image.Image]:
    """Return the top-left quantity-badge crop of a cell, or ``None`` if tiny.

    The box is proportional to the actual cell size (x 0.200..0.325,
    y 0.033..0.183; at 240x240 this is x 48..78, y 8..44), rounded and then
    clamped to the cell.  A cell whose badge box collapses to zero width or
    height yields ``None`` so the caller can skip badge OCR safely.
    """
    if not isinstance(cell_crop, Image.Image):
        raise TypeError("cell_crop must be a PIL.Image.Image")
    width, height = cell_crop.width, cell_crop.height
    if width <= 0 or height <= 0:
        return None
    x1 = max(0, min(width, int(round(width * BADGE_X0_FRACTION))))
    x2 = max(0, min(width, int(round(width * BADGE_X1_FRACTION))))
    y1 = max(0, min(height, int(round(height * BADGE_Y0_FRACTION))))
    y2 = max(0, min(height, int(round(height * BADGE_Y1_FRACTION))))
    if x2 <= x1 or y2 <= y1:
        return None
    return cell_crop.crop((x1, y1, x2, y2))


# --------------------------------------------------------------------------- the scan
def _call_ocr(ocr: Any, crop: Image.Image, variant: str = "mask") -> Any:
    recognize = getattr(ocr, "recognize", None)
    if callable(recognize):
        return recognize(crop, variant=variant)
    if callable(ocr):
        return ocr(crop)
    raise TypeError(
        f"ocr must provide recognize(image, variant={variant!r}) or be callable"
    )


def _read_ocr_result(value: Any) -> tuple[str, tuple[str, ...]]:
    if value is None:
        return "", ()
    if isinstance(value, str):
        lines = tuple(_normalized_lines(value))
        return " ".join(lines), lines
    if isinstance(value, Mapping):
        text_attr = value.get("text")
        raw_lines = value.get("lines")
        if isinstance(raw_lines, (list, tuple)) and raw_lines:
            lines = tuple(_normalized_lines({"lines": list(raw_lines)}))
        elif isinstance(text_attr, str):
            lines = tuple(_normalized_lines(text_attr))
        else:
            lines = ()
        text = " ".join(lines) if lines else (
            text_attr.strip() if isinstance(text_attr, str) else ""
        )
        return text, lines
    if hasattr(value, "text") or hasattr(value, "lines"):
        lines = tuple(_normalized_lines(value))
        text_attr = getattr(value, "text", "")
        text = " ".join(lines) if lines else (
            text_attr.strip() if isinstance(text_attr, str) else ""
        )
        return text, lines
    raise TypeError("OCR result must be a string or an OcrResult-like object")


def scan_inventory_stacks(
    image: Image.Image,
    *,
    ocr: Any = None,
    candidates: Any,
    grid: Optional[InventoryGridGeometry] = None,
    icon_index: Optional[IconTemplateIndex] = None,
    badge_ocr: Any = None,
) -> InventoryScanResult:
    """Crop grid cells, OCR them and return read-only stack suggestions.

    ``image`` is never mutated.  Per-cell OCR exceptions become ``error``
    cells and do not abort the scan.  ``ocr=None`` lazily creates an engine via
    ``vision.ocr.create_ocr()`` (a setup failure raises
    :class:`InventoryScanError`); that privately created engine is closed at
    the end of the call, while a caller-supplied engine is left open.  The
    caller owns its engine.  ``grid=None`` uses :func:`default_stack_grid`;
    geometry outside the image simply yields fewer cells.  The function is
    stateless and does no DB/UI/network access.

    ``badge_ocr`` is an optional separate engine for the top-left quantity
    badge (called with ``variant="mask3"``); with the default ``None`` no badge
    OCR is attempted and behaviour/call counts are unchanged.  A valid badge
    quantity (2..9999, see :func:`parse_badge_quantity`) overrides the cell's
    parsed quantity; badge errors only lose that quantity, never the cell.
    Badge OCR is only called for cells that resolved to a candidate (unique
    name match or confident icon); ambiguous/unknown/empty cells are skipped
    for speed.  The caller owns and closes ``badge_ocr`` (the scanner never
    closes it).
    """
    if not isinstance(image, Image.Image):
        raise TypeError("image must be a PIL.Image.Image")
    if image.width <= 0 or image.height <= 0:
        raise ValueError("image has an empty size")
    if grid is None:
        grid = default_stack_grid(image.width, image.height)
    elif not isinstance(grid, InventoryGridGeometry):
        raise TypeError("grid must be an InventoryGridGeometry or None")
    if icon_index is not None and not isinstance(icon_index, IconTemplateIndex):
        raise TypeError("icon_index must be an IconTemplateIndex or None")
    cands = coerce_scan_candidates(candidates)
    owned_ocr = ocr is None
    if owned_ocr:
        try:
            from .ocr import create_ocr

            ocr = create_ocr()
        except Exception as exc:  # noqa: BLE001 - report a clear setup failure
            raise InventoryScanError(
                f"OCR engine is unavailable: {type(exc).__name__}: {exc}"
            ) from exc
    try:
        return _scan_with_ocr(
            image,
            ocr=ocr,
            cands=cands,
            grid=grid,
            icon_index=icon_index,
            badge_ocr=badge_ocr,
        )
    finally:
        if owned_ocr:
            close = getattr(ocr, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001 - best-effort private-engine cleanup
                    pass


def _scan_with_ocr(
    image: Image.Image,
    *,
    ocr: Any,
    cands: tuple[StackCandidate, ...],
    grid: InventoryGridGeometry,
    icon_index: Optional[IconTemplateIndex],
    badge_ocr: Any = None,
) -> InventoryScanResult:
    """Body of :func:`scan_inventory_stacks` over an already resolved engine."""
    (
        owned_entries,
        owned_exact,
        unseen_entries,
        unseen_exact,
    ) = _build_split_name_index(cands)
    candidate_refs = {cand.ref for cand in cands}
    candidate_by_ref = {cand.ref: cand for cand in cands}
    boxes = grid.cell_boxes((image.width, image.height))
    cells: list[ScannedCell] = []
    for index, box in boxes:
        cell_crop = image.crop(box)
        try:
            raw = _call_ocr(ocr, cell_crop)
            text, lines = _read_ocr_result(raw)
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
        name, qty = _parse_lines(lines) if lines else ("", None)
        name_match = (
            _match_in_split_index(
                name,
                owned_entries,
                owned_exact,
                unseen_entries,
                unseen_exact,
                SCAN_ACCEPT_SCORE,
                SCAN_AMBIGUITY_MARGIN,
            )
            if name
            else StackNameMatch("unknown")
        )
        final_ref: Optional[str] = None
        match_via = ""
        score = 0.0
        icon_key: Optional[str] = None
        icon_distance: Optional[float] = None
        if name_match.status == "matched":
            final_ref, match_via, score = name_match.ref, "ocr", name_match.score
        elif icon_index is not None:
            try:
                icon_key, icon_distance, _icon_alts = icon_index.match(
                    extract_icon_region(cell_crop)
                )
            except Exception:  # noqa: BLE001 - optional signal, ignore icon failures
                icon_key, icon_distance = None, None
            if icon_key is not None and icon_key in candidate_refs:
                close_alternatives = {
                    ref
                    for ref, alt_score in name_match.alternatives
                    if alt_score >= SCAN_ACCEPT_SCORE
                    and name_match.score - alt_score < SCAN_AMBIGUITY_MARGIN
                }
                if name_match.status == "ambiguous" and icon_key in close_alternatives:
                    final_ref, match_via = icon_key, "icon"
                    score = next(
                        (s for ref, s in name_match.alternatives if ref == icon_key), 0.0
                    )
                elif name_match.status == "unknown":
                    final_ref, match_via = icon_key, "icon"
                    if icon_distance is not None:
                        score = round(max(0.0, 1.0 - float(icon_distance)) * 100.0, 2)
        # Badge OCR is the expensive part (one Tesseract process per cell), so
        # it only runs for cells that already resolved to a candidate by name or
        # by a confident icon.  Ambiguous/unknown/empty cells keep qty=None and
        # are never proposed (they could not produce a suggestion anyway).
        if final_ref is not None and badge_ocr is not None:
            badge_crop = extract_badge_region(cell_crop)
            if badge_crop is not None:
                try:
                    badge_raw = _call_ocr(badge_ocr, badge_crop, variant="mask3")
                    badge_qty = parse_badge_quantity(badge_raw)
                except Exception:  # noqa: BLE001 - optional badge read; keep the name
                    badge_qty = None
                if badge_qty is not None:
                    qty = badge_qty
        if final_ref is not None:
            if isinstance(qty, int) and not isinstance(qty, bool) and qty > 0:
                cells.append(
                    ScannedCell(
                        index=index,
                        box=box,
                        status="matched",
                        text=text,
                        name=name,
                        qty=qty,
                        ref=final_ref,
                        score=float(score),
                        alternatives=name_match.alternatives,
                        match_via=match_via,
                        icon_key=icon_key,
                        icon_distance=icon_distance,
                    )
                )
            else:
                cells.append(
                    ScannedCell(
                        index=index,
                        box=box,
                        status="no_qty",
                        text=text,
                        name=name,
                        qty=None,
                        ref=final_ref,
                        score=float(score),
                        alternatives=name_match.alternatives,
                        match_via=match_via,
                        icon_key=icon_key,
                        icon_distance=icon_distance,
                    )
                )
            continue
        if name_match.status == "ambiguous":
            status = "ambiguous"
        elif name_match.status == "unknown" and (text or icon_key is not None):
            status = "unknown"
        else:
            status = "empty"
        cells.append(
            ScannedCell(
                index=index,
                box=box,
                status=status,
                text=text,
                name=name,
                qty=qty,
                alternatives=name_match.alternatives,
                icon_key=icon_key,
                icon_distance=icon_distance,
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
        via = "ocr" if any(cell.match_via == "ocr" for cell in group) else best.match_via
        suggestions.append(
            ScanSuggestion(
                ref=ref,
                name=candidate.name if candidate is not None else (best.name or ref),
                qty=qty,
                cell_indices=tuple(cell.index for cell in group),
                score=best.score,
                ocr_name=best.name,
                match_via=via,
                provisional=bool(candidate is not None and candidate.unseen),
            )
        )

    # Presence-only discovery for UNSEEN candidates: a unique-name `no_qty` cell
    # is not dropped for them.  This is additive only: a ref that already has a
    # quantity suggestion (or a quantity conflict) is never also reported as
    # presence, and an owned/no_qty cell keeps its old behaviour.  Duplicate
    # tiles for one ref collapse into a single entry whose cell_indices list
    # every matching cell -- quantities are never summed or guessed.
    suggested_refs = {suggestion.ref for suggestion in suggestions}
    conflict_refs = set(conflicts)
    presence_groups: dict[str, list[ScannedCell]] = {}
    for cell in cells:
        if cell.status != "no_qty" or not cell.ref:
            continue
        candidate = candidate_by_ref.get(cell.ref)
        if candidate is None or not candidate.unseen:
            continue
        if cell.ref in suggested_refs or cell.ref in conflict_refs:
            continue
        presence_groups.setdefault(cell.ref, []).append(cell)
    presence: list[ScanPresence] = []
    for ref, group in presence_groups.items():
        best = max(group, key=lambda cell: (cell.score, -cell.index))
        candidate = candidate_by_ref[ref]
        via = "ocr" if any(cell.match_via == "ocr" for cell in group) else best.match_via
        presence.append(
            ScanPresence(
                ref=ref,
                name=candidate.name,
                cell_indices=tuple(cell.index for cell in group),
                score=float(best.score),
                ocr_name=best.name,
                match_via=via,
            )
        )
    return InventoryScanResult(
        cells=tuple(cells),
        suggestions=tuple(suggestions),
        summary=MappingProxyType(counts),
        conflicts=tuple(conflicts),
        presence=tuple(presence),
    )
