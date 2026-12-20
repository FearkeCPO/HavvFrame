"""RewardRecognizer: reward screenshot → N (1–4) OCR'd, fuzzy-matched RewardCards.

Pipeline (docs/research/relic-ocr-overlay.md §3.5, v0.1.1 compat in
``docs/dev/compat_011.md``)::

    screenshot (mss or a fixture image)
      → detect card count 1..4 + UI scale (layout_detect; conservative, falls
        back to the configured 4-card layout) and build ScreenLayout
        (4 name-band column crops, anchored at the screen centre, y 540–622 @ 1440p)
      → WindowsOcr ru-RU with the brightness mask (×2 LANCZOS)
      → join OCR lines → RewardMatcher.match(text, pool=<relic pool>)
      → confidence acceptance (score ≥ 92, margin ≥ 5); doubtful cards are retried
        with mask×3 / colour×3 and the best attempt wins
      → local player's reward from EE.log overrides card 0 (ground truth)
      → list[RewardCard] (index 0..N-1, status ok | ambiguous | unknown)

Debug capture: when ``HAVVFRAME_CAPTURE_DIR`` is set (or ``capture_dir=`` is
passed), the full frame, card crops, OCR diagnostics and layout info are saved
under ``<dir>/ready_<HHMMSS>_<pid>/``; see :mod:`havvframe.vision.capture`.
Without the env var nothing is written.
"""
from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from PIL import Image

from havvframe.core.models import RewardCard

from .capture import CaptureResult, capture_dir_from_env, save_debug_capture
from .items import (
    item_get,
    normalize_candidate,
    normalize_game_ref,
    normalize_item,
)
from .layout_detect import CardDetection, detect_cards
from .ocr import OcrError, TesseractOcr, WindowsOcr, create_ocr, preprocess_card
from .screen import CARD_COUNT, ScreenLayout, capture_screen
from .ui_scale import UiScaleInfo, read_ui_scale, resolve_ui_scale

__all__ = [
    "RewardRecognizer",
    "DEFAULT_ACCEPT_SCORE",
    "DEFAULT_ACCEPT_MARGIN",
    "DEFAULT_MIN_SCORE",
    "DEFAULT_VARIANTS",
]

DEFAULT_ACCEPT_SCORE = 92.0
DEFAULT_ACCEPT_MARGIN = 5.0
DEFAULT_MIN_SCORE = 60.0  # below this a fuzzy hit is treated as "unknown"
DEFAULT_VARIANTS: tuple[str, ...] = ("mask", "mask3", "x3")


class RewardRecognizer:
    """Recognize the four relic reward columns from a screenshot.

    ``catalog`` / ``matcher`` follow the core contract (``Catalog``,
    ``RewardMatcher``).  Both may be built by
    :func:`havvframe.vision.fallback.create_components` for the offline demo;
    passing ``matcher=None`` builds the bundled fallback matcher.
    """

    def __init__(
        self,
        catalog: Any = None,
        matcher: Any = None,
        *,
        ocr: Optional[Union[WindowsOcr, TesseractOcr]] = None,
        accept_score: float = DEFAULT_ACCEPT_SCORE,
        accept_margin: float = DEFAULT_ACCEPT_MARGIN,
        min_score: float = DEFAULT_MIN_SCORE,
        variants: Sequence[str] = DEFAULT_VARIANTS,
        ui_scale: Optional[float] = None,
        detect_layout: bool = True,
        capture_dir: Optional[Union[str, Path]] = None,
    ) -> None:
        if catalog is None and matcher is None:
            from .fallback import create_components

            comp = create_components("auto")
            catalog, matcher = comp.catalog, comp.matcher
        if catalog is None and matcher is not None:
            catalog = getattr(matcher, "catalog", None)
        if matcher is None:
            from .fallback import FallbackMatcher

            matcher = FallbackMatcher(catalog)
        self.catalog = catalog
        self.matcher = matcher
        # Windows OCR (ru-RU) when installed; otherwise the bundled Tesseract
        # fallback (modified Windows without the ru-RU OCR language pack).
        self.ocr = ocr if ocr is not None else create_ocr()
        self.accept_score = float(accept_score)
        self.accept_margin = float(accept_margin)
        self.min_score = float(min_score)
        self.variants = tuple(variants) or ("mask",)
        #: Explicit UI scale override (None = EE.cfg / HAVVFRAME_UI_SCALE, default 1.0).
        self.ui_scale = ui_scale
        #: Auto-detect card count 1..4 and UI scale from the frame (fallback: 4 cards).
        self.detect_layout = bool(detect_layout)
        #: Debug capture root; None = read HAVVFRAME_CAPTURE_DIR at call time.
        self.capture_dir = Path(capture_dir) if capture_dir else None
        #: Diagnostics of the most recent :meth:`recognize` call.
        self.last_run: dict[str, Any] = {}
        #: Layout (and detection) of the most recent call — handy for the HUD/probe.
        self.last_layout: Optional[ScreenLayout] = None
        self.last_detection: Optional[CardDetection] = None
        self.last_ui_scale: Optional[UiScaleInfo] = None

    # ------------------------------------------------------------------ public
    def recognize(
        self,
        image: Union[Image.Image, str, Path, None] = None,
        pool: Optional[Iterable[Any]] = None,
        local_item: Any = None,
        *,
        ui_scale: Optional[float] = None,
        card_count: Optional[int] = None,
        capture: bool = True,
    ) -> list[RewardCard]:
        """Return N :class:`RewardCard` objects (index 0..N-1, left to right).

        ``image``      - PIL image, path, or ``None`` to grab the screen with mss.
        ``pool``       - reward-pool items (dicts/slugs) or relic uids; narrows matching.
        ``local_item`` - local player's reward from EE.log (game_ref path or item dict).
        ``ui_scale``   - override the UI scale (default: EE.cfg / env / 100%).
        ``card_count`` - force 1..4 cards (default: auto-detect; fallback 4).
        ``capture``    - False disables the debug capture for this call.
        """
        t_start = time.perf_counter()
        img = self._load_image(image)
        layout, detection, ui_info = self._resolve_layout(
            img, ui_scale=ui_scale, card_count=card_count
        )
        pool_items = self._resolve_pool(pool)
        local = self._resolve_local(local_item)
        diag: dict[str, Any] = {
            "image_size": [img.width, img.height],
            "layout_supported": layout.supported,
            "layout_warning": layout.warning,
            "ui_scale": layout.ui_scale,
            "ui_scale_source": layout.ui_scale_source,
            "ui_scale_warning": ui_info.warning,
            "aspect": layout.aspect,
            "card_count": len(layout.columns) if layout.supported else CARD_COUNT,
            "layout": layout.as_dict(),
            "detection": (
                detection.as_dict()
                if detection is not None
                else {"ok": False, "reason": "auto-detection disabled"}
            ),
            "pool_size": None if pool_items is None else len(pool_items),
            "local_reward": None if local is None else (item_get(local, "game_ref") or item_get(local, "id")),
            "variants": list(self.variants),
            "cards": [],
        }

        cards: list[RewardCard] = []
        n_cards = len(layout.columns) if layout.supported else CARD_COUNT
        capture_root = self.capture_dir or capture_dir_from_env()

        def _finish_diag() -> None:
            diag["elapsed_ms"] = round((time.perf_counter() - t_start) * 1000.0, 1)
            diag["ocr_ms"] = round(sum(c.get("ocr_ms", 0.0) for c in diag["cards"]), 1)
            # ---- optional debug capture (HAVVFRAME_CAPTURE_DIR) ----------------
            if capture and capture_root is not None:
                diag["capture"] = self._capture(img, layout, diag, detection, capture_root).as_dict()
            self.last_run = diag
            self.last_layout = layout
            self.last_detection = detection
            self.last_ui_scale = ui_info

        try:
            if not layout.supported:
                # Unverified layout: do not guess names/prices, surface "?" on every column.
                for i in range(CARD_COUNT):
                    cards.append(RewardCard(index=i, status="unknown", raw_text=""))
                    diag["cards"].append({"index": i, "status": "unknown", "attempts": []})
            else:
                for i in range(n_cards):
                    card, cdiag = self._recognize_card(
                        img, layout, i, pool_items, variants=self.variants, allow_retry=True
                    )
                    cards.append(card)
                    diag["cards"].append(cdiag)

            self._apply_local(cards, local, diag)
        except Exception as exc:  # noqa: BLE001 - keep diagnostics + capture of a failing frame
            diag["error"] = f"{type(exc).__name__}: {exc}"
            _finish_diag()
            raise
        _finish_diag()
        return cards

    def recognize_texts(
        self,
        image: Union[Image.Image, str, Path, None] = None,
        *,
        ui_scale: Optional[float] = None,
        card_count: Optional[int] = None,
    ) -> list[str]:
        """OCR only (no matching) — handy for debugging a screenshot."""
        img = self._load_image(image)
        layout, _detection, _info = self._resolve_layout(
            img, ui_scale=ui_scale, card_count=card_count
        )
        if not layout.supported:
            return [""] * CARD_COUNT
        out: list[str] = []
        for i in range(len(layout.columns)):
            res = self.ocr.recognize(img.crop(layout.crop_box(i)), self.variants[0])
            out.append(res.text)
        return out

    # ------------------------------------------------------------------ layout
    def _resolve_layout(
        self,
        img: Image.Image,
        *,
        ui_scale: Optional[float] = None,
        card_count: Optional[int] = None,
    ) -> tuple[ScreenLayout, Optional[CardDetection], UiScaleInfo]:
        """Resolve UI scale + card count + columns for ``img``.

        Order: configured/auto UI scale → 4-card base layout → auto-detect N
        (and, if the configured scale does not fit / yields N<4, the UI scale).
        Any failure keeps the 4-card base layout (old behaviour); an unsupported
        aspect/UI scale stays ``supported=False`` so the caller returns
        ``unknown`` cards.
        """
        explicit = self.ui_scale if ui_scale is None else ui_scale
        info = resolve_ui_scale(explicit) if explicit is not None else read_ui_scale()
        w, h = img.size
        base = ScreenLayout.for_size(w, h, ui_scale_info=info)
        layout = base
        detection: Optional[CardDetection] = None
        forced = None if card_count is None else int(card_count)
        if base.aspect != "other" and self.detect_layout:
            detection = detect_cards(img, ui_scale=info.scale, card_count=forced)
            if detection.ok and detection.layout is not None:
                layout = detection.layout
                if abs(layout.ui_scale - info.scale) < 1e-9:
                    # Same scale as the config/env: keep its source label ("config"/"env").
                    layout = replace(layout, ui_scale_source=info.source)
                    detection = replace(detection, layout=layout)
            elif forced is not None and base.supported:
                layout = ScreenLayout.for_size(w, h, ui_scale_info=info, card_count=forced)
        elif forced is not None and base.supported:
            layout = ScreenLayout.for_size(w, h, ui_scale_info=info, card_count=forced)
        return layout, detection, info

    # ------------------------------------------------------------------ capture
    def _capture(
        self,
        img: Image.Image,
        layout: ScreenLayout,
        diag: Mapping[str, Any],
        detection: Optional[CardDetection],
        capture_root: Union[str, Path],
        *,
        now: Optional[float] = None,
    ) -> CaptureResult:
        """Save a calibration capture (full frame, crops, diag). Never raises."""
        crops: list[Optional[Image.Image]] = []
        ocr_crops: list[Optional[Image.Image]] = []
        if layout.supported:
            for i in range(len(layout.columns)):
                try:
                    crop = img.crop(layout.crop_box(i))
                except Exception:  # noqa: BLE001
                    crop = None
                crops.append(crop)
                chosen = None
                try:
                    chosen = (diag.get("cards") or [])[i].get("chosen_variant")
                except (IndexError, AttributeError):
                    chosen = None
                if crop is not None and chosen:
                    try:
                        ocr_crops.append(preprocess_card(crop, str(chosen)))
                    except Exception:  # noqa: BLE001
                        ocr_crops.append(None)
                else:
                    ocr_crops.append(None)
        return save_debug_capture(
            capture_root,
            img,
            layout=layout,
            diag=diag,
            crops=crops,
            ocr_crops=ocr_crops,
            detections=detection,
            info={
                "app": "havvframe",
                "capture_reason": "debug calibration (HAVVFRAME_CAPTURE_DIR)",
            },
            now=now,
        )

    # ------------------------------------------------------------------ internals
    def _load_image(self, image: Union[Image.Image, str, Path, None]) -> Image.Image:
        if image is None:
            return capture_screen()
        if isinstance(image, (str, Path)):
            im = Image.open(image)
            im.load()
            return im.convert("RGB")
        if isinstance(image, Image.Image):
            return image.convert("RGB") if image.mode != "RGB" else image
        raise TypeError(f"unsupported image type: {type(image).__name__}")

    def _resolve_pool(self, pool: Optional[Iterable[Any]]) -> Optional[list[Any]]:
        if pool is None:
            return None
        seq = list(pool)
        if not seq:
            return None
        # Relic uids from EE.log: expand through the catalog's drop tables.
        if all(isinstance(x, str) for x in seq) and any(
            x.startswith("/Lotus/") or "VoidProjection" in x or "Projections/" in x for x in seq
        ):
            reward_pool = getattr(self.catalog, "reward_pool", None)
            if callable(reward_pool):
                resolved = reward_pool(seq)
                if resolved:
                    return list(resolved)
            return None
        return seq

    def _resolve_local(self, local_item: Any) -> Optional[dict[str, Any]]:
        if local_item is None:
            return None
        if isinstance(local_item, str):
            ref = normalize_game_ref(local_item)
            if not ref:
                return None
            find = getattr(self.catalog, "find_item_by_game_ref", None)
            if callable(find):
                try:
                    found = find(ref)
                except Exception:  # noqa: BLE001 - catalog is optional for this step
                    found = None
                if found:
                    item = normalize_item(found)
                    item.setdefault("game_ref", ref)
                    return item
            return {"id": None, "item_id": None, "slug": None, "ru_name": "", "game_ref": ref}
        item = normalize_item(local_item)
        if not item.get("id") and item.get("game_ref"):
            find = getattr(self.catalog, "find_item_by_game_ref", None)
            if callable(find):
                try:
                    found = find(item["game_ref"])
                except Exception:  # noqa: BLE001
                    found = None
                if found:
                    item = {**normalize_item(found), **{k: v for k, v in item.items() if v}}
        return item or None

    def _match_text(self, text: str, pool: Optional[list[Any]]) -> Any:
        matcher = self.matcher
        if pool is not None:
            try:
                return matcher.match(text, pool=pool)
            except TypeError:
                pass  # matcher has a narrower signature; try without the pool
        return matcher.match(text)

    def _match_best(self, text: str, pool: Optional[list[Any]]) -> tuple[Any, str]:
        """Match against the relic pool, falling back to the full reward catalog.

        The pool comes from EE.log ``ResourceLoader`` lines; in a 4-player squad it
        can be incomplete (missed/late lines): live 2026-12-20 22:10 the pool only
        had 2 of 4 relics, so «Чертёж: Бронко Прайм» became the best in-pool
        lookalike «Парис Прайм (Чертеж)» (ambiguous, 76) and «Акариус Прайм:
        Ствол» became «Лекс Прайм: Ствол» — wrong names on the HUD.

        Rule: trust a confident pool match; if it is not confident (or a full-scope
        match is an exact 100 for another item) use the full 618-item reward scope.
        """
        if pool is None:
            return self._match_text(text, None), "full"
        pool_res = self._match_text(text, pool)
        p_item, _p_status, p_score, p_margin, _p_c = self._outcome(pool_res)
        p_conf = self._confident(p_score, p_margin, p_item)
        if p_conf and p_score >= 100.0:
            return pool_res, "pool"
        full_res = self._match_text(text, None)
        f_item, _f_status, f_score, f_margin, _f_c = self._outcome(full_res)
        f_conf = self._confident(f_score, f_margin, f_item)
        full_exact = f_conf and f_score >= 100.0 and f_score > p_score
        if f_conf and (not p_conf or full_exact):
            return full_res, "pool+full"
        if p_conf:
            return pool_res, "pool"
        if f_conf:
            return full_res, "full"
        if f_item is not None and f_score > p_score:
            return full_res, "pool+full"
        return pool_res, "pool"

    def _outcome(self, res: Any) -> tuple[Optional[dict[str, Any]], str, float, float, list[dict[str, Any]]]:
        raw_item = getattr(res, "item", None)
        if raw_item is None:
            raw_item = getattr(res, "best", None)
        raw_cands = getattr(res, "candidates", None) or getattr(res, "top", None) or []
        cands: list[dict[str, Any]] = []
        for c in list(raw_cands)[:5]:
            sub = item_get(c, "item")
            base = normalize_candidate(c)
            if sub is not None and not base.get("ru_name"):
                merged = normalize_item(sub)
                merged.update({k: v for k, v in base.items() if v not in (None, "", 0)})
                base = merged
            if base.get("ru_name") or base.get("item_id"):
                cands.append(base)
        item = normalize_item(raw_item) if raw_item is not None else None
        if (item is None or not item.get("ru_name")) and cands:
            item = normalize_item(cands[0])
        if item and item.get("id") and (not item.get("ducats") or not item.get("slug")):
            # Enrich id-only items with catalog data (ducats, slug, game_ref, is_blueprint).
            get_item = getattr(self.catalog, "get_item", None)
            if callable(get_item):
                try:
                    full = get_item(item["id"])
                except Exception:  # noqa: BLE001
                    full = None
                if full:
                    merged = normalize_item(full)
                    merged.update({k: v for k, v in item.items() if v not in (None, "", 0)})
                    item = merged
        if item is not None and not item.get("ru_name"):
            item = None
        status = str(getattr(res, "status", "") or "").lower()
        try:
            score = float(getattr(res, "score", 0.0) or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        try:
            margin = float(getattr(res, "margin", 0.0) or 0.0)
        except (TypeError, ValueError):
            margin = 0.0
        return item, status, score, margin, cands

    def _recognize_card(
        self,
        img: Image.Image,
        layout: ScreenLayout,
        index: int,
        pool_items: Optional[list[Any]],
        *,
        variants: Sequence[str],
        allow_retry: bool = True,
    ) -> tuple[RewardCard, dict[str, Any]]:
        crop = img.crop(layout.crop_box(index))
        attempts: list[dict[str, Any]] = []
        best: Optional[dict[str, Any]] = None
        ocr_ms_total = 0.0

        for vi, variant in enumerate(variants):
            res = self.ocr.recognize(crop, variant)
            ocr_ms_total += res.elapsed_ms
            raw = " ".join(res.text.replace("\n", " ").split()).strip()
            att: dict[str, Any] = {
                "variant": variant,
                "lines": list(res.lines),
                "text": raw,
                "score": 0.0,
                "margin": 0.0,
                "status": "unknown",
                "item": None,
                "ocr_ms": round(res.elapsed_ms, 1),
                "matched": False,
            }
            if raw:
                t_m = time.perf_counter()
                scope = "full"
                try:
                    mres, scope = self._match_best(raw, pool_items)
                except Exception as exc:  # noqa: BLE001 - keep other variants usable
                    att["error"] = f"{type(exc).__name__}: {exc}"
                    mres = None
                att["match_ms"] = round((time.perf_counter() - t_m) * 1000.0, 2)
                att["match_scope"] = scope
                if mres is not None:
                    item, mstatus, score, margin, cands = self._outcome(mres)
                    att.update(score=round(score, 2), margin=round(margin, 2), status=mstatus,
                               item=item, candidates=cands, matched=item is not None)
                    att["status"] = (
                        "ok" if self._confident(score, margin, item)
                        else ("ambiguous" if (item is not None and score >= self.min_score) else "unknown")
                    )
            attempts.append(att)
            if best is None or self._rank(att) > self._rank(best):
                best = att
            if att["status"] == "ok":
                if isinstance(self.ocr, TesseractOcr) and vi < len(variants) - 1:
                    # Tesseract fallback: a garbled short read can still fuzzy-match
                    # an "ok" item (live: "…Джайра Прайм. ИЕ" -> 94.28, wrong
                    # blueprint); run the remaining variants and keep the best one.
                    continue
                break  # fast path: confident on the primary mask variant
            if not allow_retry:
                break
            if vi == len(variants) - 1:
                break
            # Otherwise loop: retry a doubtful card with the next preprocessing variant.

        diag = {
            "index": index,
            "crop": list(layout.crop_box(index)),
            "status": "unknown",
            "raw_text": "",
            "item_id": None,
            "ru_name": "",
            "score": 0.0,
            "margin": 0.0,
            "chosen_variant": None,
            "attempts": attempts,
            "ocr_ms": round(ocr_ms_total, 1),
        }
        if best is None:
            return RewardCard(index=index, status="unknown"), diag

        raw_text = best["text"]
        item = best.get("item")
        status = best["status"]
        score = float(best["score"])
        margin = float(best["margin"])
        card = RewardCard(index=index, raw_text=raw_text, score=round(score, 2), margin=round(margin, 2))
        if status == "ok" and item:
            card.status = "ok"
            card.item_id = item.get("id")
            card.slug = item.get("slug")
            card.ru_name = item.get("ru_name") or ""
            card.candidates = list(best.get("candidates") or [])
        elif status == "ambiguous" and item:
            card.status = "ambiguous"
            card.item_id = item.get("id")
            card.slug = item.get("slug")
            card.ru_name = item.get("ru_name") or ""
            card.candidates = list(best.get("candidates") or [])
        else:
            card.status = "unknown"
            card.item_id = None
            card.slug = None
            card.ru_name = ""
            card.candidates = list(best.get("candidates") or [])
        diag.update(
            status=card.status,
            raw_text=raw_text,
            item_id=card.item_id,
            ru_name=card.ru_name,
            score=card.score,
            margin=card.margin,
            chosen_variant=best["variant"],
        )
        return card, diag

    def _confident(self, score: float, margin: float, item: Optional[dict[str, Any]]) -> bool:
        if item is None or not (item.get("id") or item.get("slug")):
            return False
        return score >= self.accept_score and margin >= self.accept_margin

    def _rank(self, att: Mapping[str, Any]) -> tuple[int, float, float]:
        tier = 2 if att.get("status") == "ok" else (1 if att.get("item") is not None else 0)
        return (tier, float(att.get("score", 0.0)), float(att.get("margin", 0.0)))

    def _apply_local(
        self,
        cards: list[RewardCard],
        local: Optional[dict[str, Any]],
        diag: dict[str, Any],
    ) -> None:
        """Use the local player's reward from EE.log as ground truth for one card.

        The local player is normally the leftmost (index 0) card — verified on
        4-player screens; for 1–3 players the leftmost position is assumed (see
        ``docs/dev/compat_011.md``: needs a live check).  If OCR disagrees
        with the log, the log wins and the mismatch is kept in ``candidates`` (and
        diagnostics) so the UI can flag it.  Any other card with the same item is
        also marked ``is_local_player``.
        """
        if local is None or not cards:
            return
        local_id = local.get("id") or local.get("item_id")
        local_ref = normalize_game_ref(local.get("game_ref") or "")
        local_ru = local.get("ru_name") or ""
        if not local_id and not local_ref:
            cards[0].is_local_player = True
            return

        def same_item(card: RewardCard) -> bool:
            if local_id and card.item_id and card.item_id == local_id:
                return True
            if local_ref:
                item = None
                get_item = getattr(self.catalog, "get_item", None)
                if callable(get_item) and card.item_id:
                    try:
                        item = get_item(card.item_id)
                    except Exception:  # noqa: BLE001
                        item = None
                ref = normalize_game_ref(item_get(item, "game_ref") or "")
                if ref and ref == local_ref:
                    return True
            return False

        first = cards[0]
        matched_first = same_item(first)
        mismatch = not matched_first
        if mismatch and (local_id or local_ru):
            old = {
                "item_id": first.item_id,
                "slug": first.slug,
                "ru_name": first.ru_name,
                "status": first.status,
                "score": first.score,
                "margin": first.margin,
            }
            first.item_id = local_id
            first.slug = local.get("slug")
            first.ru_name = local_ru or first.ru_name
            first.status = "ok"
            # Log-confirmed ground truth: treat as fully confident.
            if first.score < 100.0:
                first.score = 100.0
            if first.margin < 100.0:
                first.margin = 100.0
            note = {"warning": "ocr_mismatch", "ocr_item_id": old["item_id"],
                    "ocr_ru_name": old["ru_name"], "ocr_status": old["status"],
                    "ocr_score": old["score"]}
            local_cand = normalize_candidate(local) if local_id else None
            first.candidates = (
                [note]
                + ([local_cand] if local_cand and local_cand.get("ru_name") else [])
                + [c for c in first.candidates if c.get("item_id") != local_id]
            )
            diag["local_override"] = {**old, "local_item_id": local_id, "local_ru_name": local_ru}
        elif matched_first and first.status != "ok":
            # EE.log ground truth agrees with the OCR's best candidate, but OCR was
            # not confident (live 17:58: Tesseract read «Ортос Праим: Рукоять» ->
            # ambiguous 91.05).  The log confirms the item: trust it and show the
            # price instead of "?".
            prev = {
                "status": first.status,
                "score": first.score,
                "margin": first.margin,
                "raw_text": first.raw_text,
            }
            first.status = "ok"
            if first.score < 100.0:
                first.score = 100.0
            if first.margin < 100.0:
                first.margin = 100.0
            diag["local_confirmed"] = prev
        first.is_local_player = True
        for c in cards[1:]:
            if same_item(c) or c.item_id == local_id:
                c.is_local_player = True
        diag["local_matched_first"] = matched_first
