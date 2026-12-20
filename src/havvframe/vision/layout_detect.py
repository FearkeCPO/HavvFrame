"""Auto-detect the reward card count (1..4) and UI scale from a frame.

Why: v0.1.0 hard-coded four cards at 2560x1440.  Solo / 2 / 3-player rewards
have fewer cards, centred on the screen (WFInfo lays the reward box out around
the screen centre; 1–2 cards shift by an extra 1/8 of the box width, 3 cards by
1/8, 4 cards not at all — see ``Ocr.cs`` ``startX`` and
``FilterAndSeparatePartsFromPartBox``).  UI scale can also differ from what
``EE.cfg`` says (or ``EE.cfg`` may be missing).

Detection is a template fit on the bright name text (the same
``max(R,G,B) > 135`` mask the OCR uses):

1. build the candidate geometry for each N (1..4) and UI scale from
   :class:`~havvframe.vision.screen.ScreenLayout`;
2. take the horizontal projection of bright pixels in the name band;
3. a candidate is accepted only when almost all bright mass inside the reward
   area falls into its card slots (``recall >= RECALL_MIN``), every slot has
   enough text mass and the text centroid of every slot sits near that slot's
   centre (``deviation <= MAX_DEV`` in column-pitch units);
4. N=4 → 3 → 2 → 1 is tried at the configured UI scale.  A confident **4-card**
   fit at the configured scale is accepted immediately.  A confident N<4 fit is
   re-checked against the other 5% UI-scale steps (a 4-card frame at a wrong
   larger scale can look like 3 cards): the best ``recall - 0.35*dev`` wins
   (near-ties prefer the configured scale), so a wrong/missing ``EE.cfg`` is
   rescued instead of corrupting the layout.  When the configured scale yields
   nothing, all other 5% steps are tried with stricter thresholds.

If nothing fits (blank / heavily occluded frame, unknown HUD theme with bright
name band, ...) the caller falls back to the configured 4-card layout — the
old behaviour — and records the reason.  Real 1–3 player frames are still
needed to confirm the centred model (see ``docs/dev/compat_011.md``); the
detector is deliberately conservative so a 4-player screen never loses cards.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Iterable, Optional, Sequence, Union

import numpy as np
from PIL import Image

from .screen import CARD_COUNT, REF_STEP, ScreenLayout, classify_aspect

__all__ = [
    "CardDetection",
    "detect_cards",
    "BRIGHT_THRESHOLD",
    "UI_SCALE_CANDIDATES",
    "RECALL_MIN",
    "MAX_DEV",
    "MIN_SLOT_FRACTION",
    "MIN_TOTAL_MASS",
]

BRIGHT_THRESHOLD = 135
#: All 5% UI-scale steps supported by the Warframe slider.
UI_SCALE_CANDIDATES: tuple[float, ...] = tuple(round(0.50 + 0.05 * i, 2) for i in range(16))

RECALL_MIN = 0.90
#: Max |text centroid - slot centre| in column-pitch units.
MAX_DEV = 0.14
#: Stricter limits for a UI scale that did NOT come from EE.cfg (scale search).
SEARCH_RECALL_MIN = 0.95
SEARCH_MAX_DEV = 0.08
SEARCH_CONFIDENCE_MIN = 0.93
#: Every expected slot needs at least this share of the average slot mass.
MIN_SLOT_FRACTION = 0.08
#: Minimum total bright mass in the reward name band at 1440p/100% (scaled by s^2).
MIN_TOTAL_MASS = 240.0
#: Margin around the card strip (in column pitches) used for the "outside" mass.
AREA_MARGIN = 0.25
#: Reward underline (the orange line under every card, rows 635-641 at 2560x1440/100%):
#: a geometry fallback for screens whose cards have NO text label (Requiem mods etc.).
UNDERLINE_Y_REF = 635.0
UNDERLINE_ROWS_REF = 7.0
#: Underline line-mask fit: orange colour test OR luminance contrast vs the rows
#: just above/below (the line is orange for "Создано" cards and GREY for "в наличии").
UNDERLINE_ORANGE_FRAC = 0.40
UNDERLINE_DELTA = 10.0
UNDERLINE_COVERAGE_MIN = 0.55
UNDERLINE_RECALL_MIN = 0.85
UNDERLINE_MIN_RUN = 40


@dataclass(frozen=True)
class CardDetection:
    """Outcome of :func:`detect_cards` (always safe to ignore: fallback is 4)."""

    ok: bool
    card_count: int = CARD_COUNT
    ui_scale: float = 1.0
    layout: Optional[ScreenLayout] = None
    confidence: float = 0.0
    recall: float = 0.0
    max_deviation: float = 0.0
    slot_masses: tuple[int, ...] = ()
    reason: str = ""
    scale_search: bool = False
    tried_scales: tuple[float, ...] = ()
    rejected: tuple[dict[str, object], ...] = field(default_factory=tuple)
    #: How the layout was found: ``"text"`` (bright name-band fit) or
    #: ``"underline"`` (the reward underline geometry — cards without a text label).
    method: str = "text"

    def as_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "card_count": self.card_count,
            "ui_scale": self.ui_scale,
            "confidence": round(self.confidence, 4),
            "recall": round(self.recall, 4),
            "max_deviation": round(self.max_deviation, 4),
            "slot_masses": list(self.slot_masses),
            "reason": self.reason,
            "method": self.method,
            "scale_search": self.scale_search,
            "tried_scales": list(self.tried_scales),
        }


def _score_candidate(
    proj: np.ndarray,
    layout: ScreenLayout,
    *,
    step: float,
    area: tuple[int, int],
) -> tuple[bool, dict[str, object]]:
    """Evaluate one (ui_scale, card_count) template against the x-projection.

    ``area`` is the reward strip of the *4-card* layout for this UI scale
    (``(x0, x1)``): it must be the same for every candidate N, otherwise a
    tiny 1-card slot would trivially "explain" all bright text (recall = 1).
    """
    w = layout.width
    cols = layout.columns
    n = len(cols)
    inside = 0
    masses: list[int] = []
    devs: list[float] = []
    for i, (x0, _y0, x1, _y1) in enumerate(cols):
        x0 = max(0, min(w, x0))
        x1 = max(0, min(w, x1))
        seg = proj[x0:x1]
        m = int(seg.sum())
        masses.append(m)
        inside += m
        if m > 0 and x1 > x0:
            xs = np.arange(x0, x1, dtype=np.float64)
            centroid = float((xs * seg.astype(np.float64)).sum() / m)
            center = (x0 + x1) / 2.0
            devs.append(abs(centroid - center) / step if step > 0 else 1.0)
        else:
            devs.append(9.0)
    ra0 = max(0, min(w, int(area[0])))
    ra1 = max(ra0, min(w, int(area[1])))
    total = int(proj[ra0:ra1].sum())
    recall = (inside / total) if total > 0 else 0.0
    max_dev = max(devs) if devs else 9.0
    min_mass = min(masses) if masses else 0
    avg_mass = inside / n if n else 0.0
    return True, {
        "n": n,
        "recall": recall,
        "max_dev": max_dev,
        "masses": tuple(masses),
        "min_mass": min_mass,
        "avg_mass": avg_mass,
        "inside": inside,
        "total": total,
        "step": step,
    }


def _is_confident(st: dict[str, object], *, s: float, strict: bool = False) -> bool:
    recall = float(st["recall"])  # type: ignore[arg-type]
    max_dev = float(st["max_dev"])  # type: ignore[arg-type]
    min_mass = int(st["min_mass"])  # type: ignore[arg-type]
    avg_mass = float(st["avg_mass"])  # type: ignore[arg-type]
    total = int(st["total"])  # type: ignore[arg-type]
    min_total = max(60.0, MIN_TOTAL_MASS * s * s)
    recall_min = SEARCH_RECALL_MIN if strict else RECALL_MIN
    dev_max = SEARCH_MAX_DEV if strict else MAX_DEV
    return (
        total >= min_total
        and recall >= recall_min
        and max_dev <= dev_max
        and min_mass >= max(25.0, MIN_SLOT_FRACTION * avg_mass)
    )


def _underline_cols(arr: np.ndarray, s: float) -> Optional[np.ndarray]:
    """Per-column mask of the reward underline band at scale ``s``.

    Every reward card sits on a thin horizontal line just under the card
    (rows 635-640 at 2560x1440/100%, centre-anchored; non-16:9 aspects leave a
    vertical offset, e.g. 16:10 -> +60 px at 1920x1200).  The line is ORANGE for
    some card states (e.g. "Создано") and GREY for others ("в наличии") — live
    1080p 3-card frame, 15:18: only the middle card's line was orange.  So the
    mask combines the orange colour test with a luminance-contrast test (band
    rows brighter than the rows just above/below).
    """
    h, w = int(arr.shape[0]), int(arr.shape[1])
    if w <= 0 or h <= 0:
        return None
    oy = (h - 1440.0 * s) / 2.0
    y0 = int(round(UNDERLINE_Y_REF * s + oy))
    y1 = max(y0 + 2, int(round((UNDERLINE_Y_REF + UNDERLINE_ROWS_REF) * s + oy)))
    if y0 < 0 or y1 > h:
        return None
    band = arr[y0:y1].astype(np.int32)
    r = band[..., 0]
    g = band[..., 1]
    b = band[..., 2]
    orange = (r > 90) & (r > g + 18) & (g > b - 10) & (r < 235)
    orange_frac = orange.sum(axis=0) / float(y1 - y0)
    lum = arr.astype(np.float32).max(axis=2)
    band_mean = lum[y0:y1].mean(axis=0)
    above = lum[max(0, y0 - 6):max(1, y0 - 2)].mean(axis=0)
    below = lum[min(h - 1, y1 + 2):min(h, y1 + 6)].mean(axis=0)
    delta = band_mean - (above + below) / 2.0
    return (orange_frac >= UNDERLINE_ORANGE_FRAC) | (delta > UNDERLINE_DELTA)


def _drop_short_runs(mask: np.ndarray, min_len: int = UNDERLINE_MIN_RUN, gap: int = 30) -> np.ndarray:
    """Keep only runs of at least ``min_len`` columns (drops isolated glow/noise)."""
    xs = np.where(mask)[0]
    out = np.zeros_like(mask, dtype=bool)
    if len(xs) == 0:
        return out
    runs: list[tuple[int, int]] = []
    start = prev = int(xs[0])
    for xv in xs[1:]:
        x = int(xv)
        if x - prev > gap:
            runs.append((start, prev))
            start = x
        prev = x
    runs.append((start, prev))
    for a, b_ in runs:
        if b_ - a + 1 >= min_len:
            out[a:b_ + 1] = True
    return out


def _detect_by_underline(
    arr: np.ndarray,
    w: int,
    h: int,
    ui0: float,
    counts: Sequence[int],
    candidates: Sequence[float],
) -> Optional[CardDetection]:
    """Geometry detection for reward cards, independent of any text.

    Live 2026-12-20 14:57 (3 Requiem mods, 125% UI): the text-mass fit failed for
    every scale -> fallback 4 columns -> 4 plates on 3 cards.  Live 15:18 (1080p,
    3 players, cards WITH names): only ONE underline was orange, the other two
    were grey -> an orange-only span looked exactly like a 1-card layout -> 1
    plate.  So each candidate layout is fitted to the whole line mask: every
    column of the layout must be covered by the line (>= UNDERLINE_COVERAGE_MIN)
    and the line must not extend outside the layout (recall >= UNDERLINE_RECALL_MIN).
    """
    for sc in candidates:
        base = ScreenLayout.for_size(w, h, ui_scale=sc, card_count=4)
        if not base.ui_scale:
            continue
        s = float(base.scale)
        raw = _underline_cols(arr, s)
        if raw is None:
            continue
        line = _drop_short_runs(raw)
        step = REF_STEP * s
        margin = int(round(AREA_MARGIN * step))
        a0 = max(0, base.columns[0][0] - margin)
        a1 = min(w, base.columns[-1][2] + margin)
        total = int(line[a0:a1].sum())
        if total < UNDERLINE_MIN_RUN:
            continue
        best: Optional[tuple[float, int, ScreenLayout, float, float]] = None
        for n in counts:
            layout = ScreenLayout.for_size(w, h, ui_scale=sc, card_count=n)
            cols = layout.columns
            if len(cols) != n:
                continue
            inside = 0
            covs: list[float] = []
            for (x0, _y0, x1, _y1) in cols:
                x0c = max(0, min(w, x0))
                x1c = max(0, min(w, x1))
                seg = line[x0c:x1c]
                m = int(seg.sum())
                inside += m
                covs.append(m / float(max(1, x1c - x0c)))
            recall = inside / float(total) if total else 0.0
            cov = min(covs) if covs else 0.0
            if recall >= UNDERLINE_RECALL_MIN and cov >= UNDERLINE_COVERAGE_MIN:
                score = recall + cov
                if best is None or score > best[0]:
                    best = (score, n, layout, recall, cov)
        if best is None:
            continue
        _score, n, layout, _line_recall, _cov = best
        search_used = abs(sc - ui0) > 1e-6
        layout = replace(
            layout,
            auto_detected=True,
            ui_scale_source="detected" if search_used else layout.ui_scale_source,
        )
        # Also report the *text* statistics of the chosen layout (recall,
        # slot masses) for diagnostics / ranking; on mod-only screens they are
        # simply zero (no text at all) while the underline still decides.
        mask = arr.max(axis=2) > BRIGHT_THRESHOLD
        cols = layout.columns
        ty0 = max(0, min(h, int(cols[0][1])))
        ty1 = max(ty0, min(h, int(cols[0][3])))
        proj = mask[ty0:ty1].sum(axis=0, dtype=np.int64) if ty1 > ty0 else np.zeros(w, dtype=np.int64)
        area = (max(0, base.columns[0][0] - margin), min(w, base.columns[-1][2] + margin))
        _ok, st = _score_candidate(proj, layout, step=step, area=area)
        return CardDetection(
            ok=True,
            card_count=n,
            ui_scale=sc,
            layout=layout,
            confidence=0.90,
            recall=float(st["recall"]),
            max_deviation=float(st["max_dev"]),
            slot_masses=tuple(int(m) for m in st["masses"]),  # type: ignore[union-attr]
            reason=(
                f"detected {n} card(s) by reward underline at UI scale {sc:.2f}"
                + (" (scale auto-detected)" if search_used else "")
            ),
            scale_search=search_used,
            method="underline",
        )
    return None


def detect_cards(
    image: Union[Image.Image, np.ndarray],
    *,
    ui_scale: float = 1.0,
    card_count: Optional[int] = None,
    search_scales: bool = True,
    scales: Optional[Iterable[float]] = None,
    bright_threshold: int = BRIGHT_THRESHOLD,
    max_attempts: int = 20,
) -> CardDetection:
    """Detect N (1..4) and UI scale from ``image``.

    ``card_count`` forces a count (still scores it); otherwise all counts are
    tried.  ``search_scales=False`` restricts the fit to ``ui_scale``.
    """
    if isinstance(image, Image.Image):
        arr = np.asarray(image.convert("RGB"), dtype=np.uint8)
    else:
        arr = np.asarray(image)
        if arr.ndim != 3 or arr.shape[2] < 3:
            return CardDetection(ok=False, ui_scale=float(ui_scale), reason="unsupported image array")
    h, w = int(arr.shape[0]), int(arr.shape[1])
    ui0 = float(ui_scale)
    aspect = classify_aspect(w, h)
    if aspect == "other":
        return CardDetection(
            ok=False, ui_scale=ui0, reason=f"aspect {w}x{h} is not 16:9/16:10/21:9",
        )
    if card_count is not None and not 1 <= int(card_count) <= CARD_COUNT:
        return CardDetection(
            ok=False, ui_scale=ui0, reason=f"card_count {card_count} is out of range 1..{CARD_COUNT}",
        )
    counts = [int(card_count)] if card_count is not None else [4, 3, 2, 1]
    mask = arr.max(axis=2) > int(bright_threshold)

    # Candidate scales: the configured value first, then other 5% steps (only
    # used if the configured scale yields no confident fit).
    primary = round(ui0, 2)
    candidates: list[float] = [ui0]
    if scales is not None:
        for sc in scales:
            if abs(float(sc) - ui0) > 1e-6:
                candidates.append(float(sc))
    elif search_scales:
        ordered = sorted(UI_SCALE_CANDIDATES, key=lambda sc: (abs(sc - ui0), sc))
        candidates.extend(sc for sc in ordered if abs(sc - ui0) > 1e-6)

    tried: list[float] = []
    rejected: list[dict[str, object]] = []
    best: Optional[tuple[float, float, dict[str, object], ScreenLayout, float]] = None
    search_used = False
    # (search_used is derived from the winning scale vs the configured one below)

    # Geometry first: the orange underline under the cards encodes the layout width
    # even when the cards have no text at all (Requiem mods).  It is an exact
    # template match (span + left edge + screen centre), so it is safe to trust;
    # the text-mass fit below remains the fallback (e.g. while hovering a card the
    # game replaces the underline with a highlight frame).
    for ci, sc in enumerate(candidates):
        if ci >= max_attempts:
            break
        if ci > 0 and not search_scales and scales is None:
            break
        base = ScreenLayout.for_size(w, h, ui_scale=sc, card_count=4)
        if not base.ui_scale:
            continue
        s = float(base.scale)
        step = REF_STEP * s
        y0, y1 = base.columns[0][1], base.columns[0][3]
        y0 = max(0, min(h, y0))
        y1 = max(0, min(h, y1))
        if y1 <= y0:
            continue
        proj = mask[y0:y1].sum(axis=0, dtype=np.int64)
        tried.append(base.ui_scale)
        strict = ci > 0
        margin = int(round(AREA_MARGIN * step))
        area = (max(0, base.columns[0][0] - margin), min(w, base.columns[-1][2] + margin))
        scale_best: Optional[tuple[float, dict[str, object], ScreenLayout]] = None
        for n in counts:
            layout = ScreenLayout.for_size(w, h, ui_scale=base.ui_scale, card_count=n)
            if len(layout.columns) != n:
                continue
            _ok, st = _score_candidate(proj, layout, step=step, area=area)
            confident = _is_confident(st, s=s, strict=strict)
            if confident:
                conf = float(st["recall"]) - 0.35 * float(st["max_dev"])
                if strict and conf < SEARCH_CONFIDENCE_MIN:
                    confident = False
            if confident:
                # Prefer higher confidence; on near-ties prefer the larger count.
                if (
                    scale_best is None
                    or conf > scale_best[0] + 0.01
                    or (abs(conf - scale_best[0]) <= 0.01 and n > int(scale_best[1]["n"]))
                ):
                    scale_best = (conf, st, layout)
            elif len(rejected) < 12:
                rejected.append({
                    "ui_scale": base.ui_scale, "n": n,
                    "recall": round(float(st["recall"]), 3),
                    "max_dev": round(float(st["max_dev"]), 3),
                    "min_mass": int(st["min_mass"]),
                })
        if scale_best is not None:
            conf, st, layout = scale_best
            cand = (conf, base.ui_scale, st, layout, s)
            # Near-ties prefer the configured UI scale (live 15:33 at UI 125%:
            # 0.95 scored 0.963 vs configured 1.0 = 0.939, but the card text
            # centres 720/959/1202 align with 1.0's columns 719/960/1201, not
            # with 0.95's 731/960/1189).  The configured-scale incumbent stays
            # unless another fit is clearly better (0.035).  Between two
            # non-configured scales the old 0.01 rule applies, so a wrong EE.cfg
            # is still rescued to the true scale.
            cfg_incumbent = best is not None and abs(best[1] - ui0) < 1e-6
            cfg_challenger = abs(base.ui_scale - ui0) < 1e-6
            if best is None:
                take = True
            elif cfg_incumbent:
                take = conf > best[0] + 0.035
            elif cfg_challenger:
                take = conf > best[0] - 0.035
            else:
                take = conf > best[0] + 0.01 or (
                    abs(conf - best[0]) <= 0.01 and abs(base.ui_scale - ui0) < abs(best[1] - ui0)
                )
            if take:
                best = cand
            if ci == 0 and int(st["n"]) == CARD_COUNT:
                # A confident 4-card fit at the configured scale is the strongest
                # signal (the verified 4-player layout) — trust it, no scale search.
                break
            # A non-4 fit at the configured scale could be a wrong-scale artefact
            # (e.g. a 4-card screen fitted as 3 cards at 125%); keep searching the
            # other UI scales and let the best confidence win.

    if best is None:
        # Text fit found nothing.  Fall back to the reward underline geometry
        # (mod-only screens have no card names).  Only at the configured scale:
        # at wrong scales another layout can "cover" a long line (live: a 1.05
        # step matched a 2-card line; 1426's blurred line matched n=3), and the
        # text-mass fit above already rescues a wrong EE.cfg when text exists.
        by_line = _detect_by_underline(arr, w, h, ui0, counts, [ui0])
        if by_line is not None:
            return by_line
        return CardDetection(
            ok=False, ui_scale=ui0, reason="no confident card pattern (fallback: 4 cards)",
            tried_scales=tuple(tried), rejected=tuple(rejected),
        )
    conf, sc, st, layout, s = best
    n = int(st["n"])
    search_used = abs(sc - ui0) > 1e-6
    if n == CARD_COUNT and abs(sc - ui0) < 1e-6:
        # Keep the measured 4-column reference untouched.
        layout = ScreenLayout.for_size(w, h, ui_scale=sc, card_count=n)
    layout = replace(
        layout,
        auto_detected=True,
        ui_scale_source="detected" if abs(sc - ui0) > 1e-6 else layout.ui_scale_source,
    )
    reason = (
        f"detected {n} card(s) at UI scale {sc:.2f}"
        + (" (scale auto-detected)" if abs(sc - ui0) > 1e-6 else "")
    )
    return CardDetection(
        ok=True,
        card_count=n,
        ui_scale=sc,
        layout=layout,
        confidence=conf,
        recall=float(st["recall"]),
        max_deviation=float(st["max_dev"]),
        slot_masses=tuple(int(m) for m in st["masses"]),  # type: ignore[union-attr]
        reason=reason,
        scale_search=search_used,
        tried_scales=tuple(tried),
    )
