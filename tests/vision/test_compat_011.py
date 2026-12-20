"""v0.1.1 compatibility: UI scale, 16:10/21:9/1080p/4K, 1–4 cards, HUD offset, capture.

Everything here runs on the existing 4-card live fixtures, synthetic frames
built from them (scaled / re-centred / re-laid-out with the same model), and
the HUD offscreen renderer.  Live solo/2/3-player, 1080p and UI-125% frames are
still required — see ``docs/dev/compat_011.md``.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from havvframe.core.models import PriceQuote, RewardCard
from havvframe.vision.capture import (
    ENV_CAPTURE_DIR,
    capture_dir_from_env,
    save_debug_capture,
)
from havvframe.vision.layout_detect import (
    MAX_DEV,
    CardDetection,
    detect_cards,
)
from havvframe.vision.ocr import OcrError, OcrResult, WindowsOcr, join_ocr_lines
from havvframe.vision.reward_parser import RewardRecognizer
from havvframe.vision.screen import (
    REF_COLUMN_X,
    REF_ROI_Y,
    ScreenLayout,
    classify_aspect,
)
from havvframe.vision.ui_scale import (
    DEFAULT_UI_SCALE,
    ENV_UI_SCALE,
    clear_ui_scale_cache,
    normalize_ui_scale,
    parse_ui_scale_text,
    read_ui_scale,
    resolve_ui_scale,
)
from _vision_fixtures import (  # noqa: F401  (pytest fixtures + constants)
    FIXTURE_GT,
    FIXTURES_DIR,
    fallback_components,
    fallback_recognizer,
)

U = "reward_user_0324.png"
R1 = "reward_live_R1.jpg"
R2 = "reward_live_R2.jpg"
ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "layout_probe.py"

GYRE_SYSTEMS_REF = "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"


# --------------------------------------------------------------------------- helpers
def _fixture(name: str) -> Image.Image:
    return Image.open(FIXTURES_DIR / name).convert("RGB")


def synth_cards(src: Image.Image, n: int, *, w: int = 2560, h: int = 1440, ui: float = 1.0) -> Image.Image:
    """Build an N-card reward frame from the first N card columns of ``src``.

    Uses the same (WFInfo-style, centred) N-card model as the detector; only
    the name band is kept, which is all the detector looks at.
    """
    src = src.convert("RGB")
    out = Image.new("RGB", (w, h), (0, 0, 0))
    cols4 = ScreenLayout.for_size(w, h, ui_scale=ui, card_count=4).columns
    tgt = ScreenLayout.for_size(w, h, ui_scale=ui, card_count=n).columns
    for i in range(n):
        x0, y0, x1, y1 = cols4[i]
        tx0, ty0, tx1, ty1 = tgt[i]
        # Exact column x-range (no x margin: on R2 the neighbouring card's text
        # starts 4 px before x1+15) and a little y margin.
        band = src.crop((x0, y0 - 25, x1, y1 + 25))
        out.paste(band, (tx0, ty0 - 25))
    return out


def scaled_frame(
    src: Image.Image, w: int, h: int, *, ui: float = 1.0, base: tuple[int, int] = (2560, 1440),
) -> Image.Image:
    """Re-render ``src`` as it would look on a W×H screen at UI scale ``ui``.

    Content is scaled by ``s = min(W/2560, H/1440) * ui`` around the centre and
    pasted centred on a black canvas — the centre-anchored model under test.
    """
    s = min(w / base[0], h / base[1]) * ui
    big = src.convert("RGB").resize((int(round(base[0] * s)), int(round(base[1] * s))), Image.LANCZOS)
    out = Image.new("RGB", (w, h), (0, 0, 0))
    out.paste(big, ((w - big.width) // 2, (h - big.height) // 2))
    return out


class _FakeOcr:
    """Feeds canned OCR lines per card (one entry per card, in call order)."""

    def __init__(self, per_card):
        self._per_card = [list(x) for x in per_card]
        self._idx = 0
        self.calls: list[str] = []
        self.sizes: list[tuple[int, int]] = []

    def recognize(self, image, variant="mask"):
        self.calls.append(variant)
        self.sizes.append(tuple(image.size))
        lines = self._per_card[min(self._idx, len(self._per_card) - 1)]
        self._idx += 1
        return OcrResult(text=join_ocr_lines(lines), lines=list(lines), elapsed_ms=1.0, variant=variant)


def _lines_for(truth: list[str]) -> list[list[str]]:
    """Split catalog names into plausible OCR lines for the fake engine."""
    out: list[list[str]] = []
    for name in truth:
        base = name.replace(" (Чертеж)", "").replace(" (Чертеж)", "")
        if name.startswith("Чертёж: "):
            rest = name[len("Чертёж: "):]
            if rest == "Форма":
                out.append(["Чертёж: Форма"])
            elif "Прайм" in rest and ":" in rest:
                head, tail = rest.split(": ", 1)
                out.append([f"Чертёж: {head}", tail])
            else:
                out.append([f"Чертёж: {rest}"])
        elif "Прайм: " in name:
            head, tail = name.split(": ", 1)
            out.append([f"{head}: {tail}"])
        else:
            out.append([base])
    return out


def _make_rec(fallback_components, ocr=None, **kw) -> RewardRecognizer:
    rec = RewardRecognizer(fallback_components.catalog, fallback_components.matcher, ocr=ocr, **kw)
    return rec


# --------------------------------------------------------------------------- UI scale config
def test_parse_and_normalize_ui_scale():
    text = "Graphics.WindowMode=MODE_BORDERLESS\nFlash.FlashDrawScale=1.25\nOther=1\n"
    assert parse_ui_scale_text(text) == "1.25"
    assert parse_ui_scale_text("flash.flashdrawscale = 0.9") == "0.9"
    assert parse_ui_scale_text("Flash.FlashDrawScale=1,1") == "1,1"
    assert parse_ui_scale_text("Graphics.WindowMode=MODE_BORDERLESS") is None
    assert parse_ui_scale_text("") is None

    assert normalize_ui_scale("1.0") == 1.0
    assert normalize_ui_scale("1,25") == 1.25
    assert normalize_ui_scale(1.13) == 1.15       # 5% steps
    assert normalize_ui_scale(0.5) == 0.5
    assert normalize_ui_scale(0.1) == 0.5         # clamped
    assert normalize_ui_scale(2.0) == 1.25        # clamped
    assert normalize_ui_scale("abc") is None
    assert normalize_ui_scale(float("nan")) is None
    assert normalize_ui_scale(None) is None


def test_ee_cfg_path(monkeypatch, tmp_path):
    from havvframe.core.paths import ee_cfg_path

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert ee_cfg_path() == tmp_path / "Warframe" / "EE.cfg"
    # Same folder as EE.log.
    from havvframe.core.paths import ee_log_path

    assert ee_cfg_path().parent == ee_log_path().parent


def test_read_ui_scale_from_cfg(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_UI_SCALE, raising=False)
    clear_ui_scale_cache()
    cfg = tmp_path / "EE.cfg"
    try:
        # Missing file -> default 100%, ok.
        info = read_ui_scale(cfg, use_env=False)
        assert info.scale == DEFAULT_UI_SCALE and info.ok and info.source == "default"
        assert info.warning == ""

        # Missing key -> 100%.
        cfg.write_text("Graphics.WindowMode=MODE_BORDERLESS\n", encoding="utf-8")
        info = read_ui_scale(cfg, use_env=False)
        assert info.scale == 1.0 and info.ok and info.source == "default"

        # 125% (the friends' case).
        cfg.write_text("Graphics.WindowMode=MODE_BORDERLESS\nFlash.FlashDrawScale=1.25\n", encoding="utf-8")
        clear_ui_scale_cache()
        info = read_ui_scale(cfg, use_env=False)
        assert info.scale == 1.25 and info.ok and info.source == "config" and info.raw == "1.25"
        assert info.path == str(cfg)

        # 5% rounding + comma decimal + spaces.
        cfg.write_text("Flash.FlashDrawScale = 1,13\n", encoding="utf-8")
        clear_ui_scale_cache()
        info = read_ui_scale(cfg, use_env=False)
        assert info.scale == 1.15 and info.ok and "rounded" in info.warning

        # Garbage -> not ok, fall back to 100% with a warning (layout becomes unsupported).
        cfg.write_text("Flash.FlashDrawScale=big\n", encoding="utf-8")
        clear_ui_scale_cache()
        info = read_ui_scale(cfg, use_env=False)
        assert info.scale == 1.0 and not info.ok and "not a number" in info.warning

        # Out of range -> clamped + not ok.
        cfg.write_text("Flash.FlashDrawScale=1.9\n", encoding="utf-8")
        clear_ui_scale_cache()
        info = read_ui_scale(cfg, use_env=False)
        assert info.scale == 1.25 and not info.ok and "outside" in info.warning

        # Cache invalidation: file changes are picked up (size/mtime changes).
        cfg.write_text("Flash.FlashDrawScale=1.0\n", encoding="utf-8")
        clear_ui_scale_cache()
        assert read_ui_scale(cfg, use_env=False).scale == 1.0
        cfg.write_text("Flash.FlashDrawScale=1.25\n\n\n", encoding="utf-8")
        assert read_ui_scale(cfg, use_env=False).scale == 1.25
    finally:
        clear_ui_scale_cache()


def test_ui_scale_env_override_and_for_size(tmp_path, monkeypatch):
    cfg = tmp_path / "EE.cfg"
    cfg.write_text("Flash.FlashDrawScale=1.25\n", encoding="utf-8")
    clear_ui_scale_cache()
    try:
        # env wins over the config file
        monkeypatch.setenv(ENV_UI_SCALE, "1.0")
        info = read_ui_scale(cfg)
        assert info.scale == 1.0 and info.source == "env" and info.ok

        monkeypatch.setenv(ENV_UI_SCALE, "not-a-number")
        info = read_ui_scale(cfg)
        assert info.scale == 1.0 and not info.ok and info.source == "invalid"

        # resolve_ui_scale(explicit) wins over env, and does not read the file.
        info = resolve_ui_scale(0.9)
        assert info.scale == 0.9 and info.source == "explicit" and info.ok

        # for_size(ui_scale=None) reads the config (patched path), UI 125% geometry.
        monkeypatch.delenv(ENV_UI_SCALE, raising=False)
        monkeypatch.setattr("havvframe.vision.ui_scale.ee_cfg_path", lambda: cfg)
        clear_ui_scale_cache()
        lay = ScreenLayout.for_size(2560, 1440)
        assert lay.supported and lay.ui_scale == 1.25 and lay.ui_scale_source == "config"
        assert lay.columns == ((476, 495, 866, 598), (878, 495, 1268, 598), (1281, 495, 1670, 598), (1681, 495, 2072, 598))
        assert lay.plate_top == 732 and lay.plate_height == 165

        # Explicit ui_scale=1.0 ignores the config.
        ref = ScreenLayout.for_size(2560, 1440, ui_scale=1.0)
        assert ref.is_reference and ref.columns[0] == (637, 540, 949, 622)

        # An unreadable UI scale -> unsupported with a "UI scale" warning.
        cfg.write_text("Flash.FlashDrawScale=???\n", encoding="utf-8")
        clear_ui_scale_cache()
        bad = ScreenLayout.for_size(2560, 1440)
        assert not bad.supported and "UI scale" in bad.warning
    finally:
        clear_ui_scale_cache()


# --------------------------------------------------------------------------- layouts
def test_aspect_classification():
    assert classify_aspect(1920, 1080) == "16:9"
    assert classify_aspect(2560, 1440) == "16:9"
    assert classify_aspect(3840, 2160) == "16:9"
    assert classify_aspect(1366, 768) == "16:9"
    assert classify_aspect(1920, 1200) == "16:10"
    assert classify_aspect(1680, 1050) == "16:10"
    assert classify_aspect(2560, 1600) == "16:10"
    assert classify_aspect(3440, 1440) == "21:9"
    assert classify_aspect(2560, 1080) == "21:9"
    assert classify_aspect(3840, 1600) == "21:9"
    assert classify_aspect(1280, 1024) == "other"   # 5:4
    assert classify_aspect(1024, 768) == "other"    # 4:3
    assert classify_aspect(5120, 1440) == "other"   # 32:9
    assert classify_aspect(0, 0) == "other"


def test_16_9_layout_matches_old_formula_at_all_resolutions():
    for w, h in [(1280, 720), (1600, 900), (1920, 1080), (2560, 1440), (3840, 2160)]:
        lay = ScreenLayout.for_size(w, h, ui_scale=1.0)
        assert lay.supported and lay.aspect == "16:9" and lay.card_count == 4
        expected = tuple(
            (int(round(x0 * w / 2560)), int(round(REF_ROI_Y[0] * h / 1440)),
             int(round(x1 * w / 2560)), int(round(REF_ROI_Y[1] * h / 1440)))
            for x0, x1 in REF_COLUMN_X
        )
        assert lay.columns == expected
        assert lay.plate_top == int(round(730 * h / 1440))
        assert lay.scale_x == lay.scale_y == w / 2560.0


def test_center_anchored_geometry_16_10_and_21_9():
    # 16:10: width constrains -> same 0.75 scale as 1080p, shifted down by 60 px.
    ten = ScreenLayout.for_size(1920, 1200, ui_scale=1.0)
    hd = ScreenLayout.for_size(1920, 1080, ui_scale=1.0)
    assert ten.supported and hd.supported
    assert ten.scale == hd.scale == 0.75
    for c10, chd in zip(ten.columns, hd.columns):
        assert c10[0] == chd[0] and c10[2] == chd[2]
        assert c10[1] == chd[1] + 60 and c10[3] == chd[3] + 60
    assert ten.plate_top == hd.plate_top + 60 == 608

    # 21:9 (3440x1440): height constrains -> scale 1.0, shifted right by 440 px.
    uw = ScreenLayout.for_size(3440, 1440, ui_scale=1.0)
    ref = ScreenLayout.for_size(2560, 1440, ui_scale=1.0)
    assert uw.supported and uw.aspect == "21:9" and uw.scale == 1.0
    for cuw, cref in zip(uw.columns, ref.columns):
        assert cuw[0] == cref[0] + 440 and cuw[2] == cref[2] + 440
        assert cuw[1] == cref[1] and cuw[3] == cref[3]
    assert uw.plate_top == ref.plate_top == 730
    # The reward strip is centred on the ultrawide screen (within the measured asymmetry).
    strip_center = (uw.columns[0][0] + uw.columns[-1][2]) / 2.0
    assert abs(strip_center - 3440 / 2) <= 6

    # 2560x1080 and 1680x1050 are recognised as 21:9 / 16:10.
    assert ScreenLayout.for_size(2560, 1080, ui_scale=1.0).supported
    assert ScreenLayout.for_size(1680, 1050, ui_scale=1.0).supported
    # 4:3 / 5:4 / 32:9 stay unsupported and say why.
    for w, h in [(1024, 768), (1280, 1024), (5120, 1440)]:
        lay = ScreenLayout.for_size(w, h, ui_scale=1.0)
        assert not lay.supported and "aspect" in lay.warning


def test_ui_scale_geometry_scales_around_centre():
    ref = ScreenLayout.for_size(2560, 1440, ui_scale=1.0)
    big = ScreenLayout.for_size(2560, 1440, ui_scale=1.25)
    small = ScreenLayout.for_size(2560, 1440, ui_scale=0.5)
    assert big.supported and small.supported
    # Centres of each column scale around the screen centre (1280, 720).
    for a, b in zip(ref.columns, big.columns):
        rc = ((a[0] + a[2]) / 2.0 - 1280) * 1.25 + 1280
        bc = (b[0] + b[2]) / 2.0
        assert abs(rc - bc) <= 2.0
        assert b[2] - b[0] > a[2] - a[0]
    # The strip still fits on screen and the plate band moves only slightly (centre-anchored).
    assert big.columns[0][0] >= 0 and big.columns[-1][2] <= 2560
    assert 720 <= big.plate_top <= 740
    assert big.plate_height == 165
    # 1080p + UI 125%: scale 0.75 * 1.25 = 0.9375.
    hd125 = ScreenLayout.for_size(1920, 1080, ui_scale=1.25)
    assert hd125.supported and abs(hd125.scale - 0.9375) < 1e-9
    assert hd125.plate_top == 549
    # UI 50%: strip still centred and on screen.
    assert small.supported and small.columns[0][0] > 0 and abs(small.scale - 0.5) < 1e-9


def test_one_to_three_card_columns_are_centred():
    ref = ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=4)
    assert ref.columns == tuple((x0, 540, x1, 622) for x0, x1 in REF_COLUMN_X)

    one = ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=1)
    assert one.card_count == 1 and len(one.columns) == 1
    assert one.columns == ((1124, 540, 1436, 622),)
    assert (one.columns[0][0] + one.columns[0][2]) / 2.0 == 1280
    assert one.plate_rect(0) == (1129, 730, 302, 132)

    two = ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=2)
    assert two.columns == ((963, 540, 1275, 622), (1285, 540, 1597, 622))
    assert two.plate_rect(0) == (968, 730, 302, 132)
    assert two.plate_rect(1) == (1290, 730, 302, 132)
    assert (two.columns[0][0] + two.columns[1][2]) / 2.0 == 1280
    with pytest.raises(IndexError):
        two.crop_box(2)

    three = ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=3)
    assert three.columns == ((802, 540, 1114, 622), (1124, 540, 1436, 622), (1446, 540, 1758, 622))
    centers = [(c[0] + c[2]) / 2.0 for c in three.columns]
    assert centers == [958.0, 1280.0, 1602.0]
    assert [three.plate_rect(i) for i in range(3)] == [
        (807, 730, 302, 132), (1129, 730, 302, 132), (1451, 730, 302, 132),
    ]

    # The same N-card model scales with resolution / UI scale.
    two_hd = ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=2)
    assert two_hd.columns == ((722, 405, 956, 466), (964, 405, 1198, 466))
    assert two_hd.plate_rect(0) == (726, 548, 226, 99)
    three_125 = ScreenLayout.for_size(2560, 1440, ui_scale=1.25, card_count=3)
    assert three_125.columns == ((683, 495, 1073, 598), (1085, 495, 1475, 598), (1487, 495, 1877, 598))
    assert three_125.plate_rect(0) == (689, 732, 378, 165)

    # card_count out of range -> unsupported + warning, falls back to 4 columns.
    bad = ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=9)
    assert not bad.supported and "card_count" in bad.warning and len(bad.columns) == 4


# --------------------------------------------------------------------------- detector
@pytest.mark.parametrize("fname", [U, R1, R2])
def test_detector_finds_four_cards_on_live_fixtures(fname):
    det = detect_cards(_fixture(fname), ui_scale=1.0)
    assert det.ok and det.card_count == 4 and det.ui_scale == 1.0
    assert det.layout is not None
    assert det.layout.columns == ScreenLayout.for_size(2560, 1440, ui_scale=1.0).columns
    assert det.layout.auto_detected is True
    assert det.recall >= 0.95 and det.max_deviation <= MAX_DEV
    assert len(det.slot_masses) == 4 and min(det.slot_masses) > 500
    assert "4 card" in det.reason


@pytest.mark.parametrize("n", [1, 2, 3])
def test_detector_detects_one_to_three_cards(n):
    for fname in (U, R2):
        frame = synth_cards(_fixture(fname), n)
        det = detect_cards(frame, ui_scale=1.0)
        assert det.ok, f"{fname} synth N={n}: {det.reason} rejected={det.rejected}"
        assert det.card_count == n and len(det.slot_masses) == n
        assert det.layout is not None
        assert det.layout.columns == ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=n).columns
        assert det.recall >= 0.95 and det.max_deviation <= MAX_DEV
        assert det.ui_scale == 1.0 and det.scale_search is False


@pytest.mark.parametrize(
    ("w", "h", "ui"),
    [
        (1920, 1080, 1.0),
        (3840, 2160, 1.0),
        (1920, 1200, 1.0),
        (3440, 1440, 1.0),
        (2560, 1440, 1.25),
        (2560, 1440, 0.75),
    ],
)
def test_detector_accepts_resolutions_and_ui_scale(w, h, ui):
    frame = scaled_frame(_fixture(R2), w, h, ui=ui)
    det = detect_cards(frame, ui_scale=ui)
    assert det.ok, f"{w}x{h} ui={ui}: {det.reason} rejected={det.rejected}"
    assert det.card_count == 4 and abs(det.ui_scale - ui) < 1e-9
    assert det.layout is not None
    expected = ScreenLayout.for_size(w, h, ui_scale=ui, card_count=4)
    assert det.layout.columns == expected.columns
    assert det.scale_search is False
    assert det.recall >= 0.95


@pytest.mark.parametrize(
    ("w", "h", "true_ui", "wrong_ui"),
    [
        (1920, 1080, 1.0, 1.25),
        (2560, 1440, 1.25, 1.0),
        (3440, 1440, 1.0, 0.75),
    ],
)
def test_detector_recovers_ui_scale_when_config_is_wrong(w, h, true_ui, wrong_ui):
    frame = scaled_frame(_fixture(R2), w, h, ui=true_ui)
    det = detect_cards(frame, ui_scale=wrong_ui)
    assert det.ok, f"wrong_ui={wrong_ui}: {det.reason}"
    assert det.card_count == 4
    assert abs(det.ui_scale - true_ui) < 1e-9
    assert det.scale_search is True and det.layout is not None
    assert det.layout.ui_scale_source == "detected" and det.layout.auto_detected is True
    assert det.layout.columns == ScreenLayout.for_size(w, h, ui_scale=true_ui, card_count=4).columns


def test_detector_force_count_and_negative_cases():
    frame4 = _fixture(U)
    # Forcing 2 cards onto a 4-card screen must NOT pass.
    det = detect_cards(frame4, ui_scale=1.0, card_count=2)
    assert not det.ok and "card_count" not in det.reason
    # Forcing 2 on a real 2-card synthetic frame passes.
    det2 = detect_cards(synth_cards(frame4, 2), ui_scale=1.0, card_count=2)
    assert det2.ok and det2.card_count == 2
    # search_scales=False evaluates ONLY the configured scale (no rescue).
    only = detect_cards(frame4, ui_scale=1.25, search_scales=False)
    assert only.tried_scales == (1.25,)
    assert only.scale_search is False
    # ... whereas the default search rescues the same wrong config to 4 cards @ 1.0.
    rescued = detect_cards(frame4, ui_scale=1.25)
    assert rescued.ok and rescued.card_count == 4 and rescued.ui_scale == 1.0

    # Blank frame -> no confident pattern (caller falls back to 4 cards).
    blank = Image.new("RGB", (2560, 1440), (0, 0, 0))
    det = detect_cards(blank, ui_scale=1.0)
    assert not det.ok and det.reason and det.layout is None
    # Uniformly bright frame -> every candidate has too much mass outside its slots.
    white = Image.new("RGB", (2560, 1440), (255, 255, 255))
    assert not detect_cards(white, ui_scale=1.0).ok
    # Unsupported aspect -> detector refuses immediately.
    det = detect_cards(Image.new("RGB", (1280, 1024), (0, 0, 0)), ui_scale=1.0)
    assert not det.ok and "aspect" in det.reason
    # Out-of-range forced count.
    assert not detect_cards(frame4, ui_scale=1.0, card_count=7).ok
    # CardDetection is JSON-friendly.
    doc = detect_cards(frame4, ui_scale=1.0).as_dict()
    assert doc["ok"] is True and doc["card_count"] == 4 and len(doc["slot_masses"]) == 4


# --------------------------------------------------------------------------- recognizer integration
def test_recognizer_returns_two_cards_with_fake_ocr(fallback_components):
    frame = synth_cards(_fixture(U), 2)
    fake = _FakeOcr(_lines_for(FIXTURE_GT[U][:2]))
    rec = _make_rec(fallback_components, fake)
    cards = rec.recognize(image=frame, local_item=GYRE_SYSTEMS_REF)
    assert [c.index for c in cards] == [0, 1]
    assert [c.status for c in cards] == ["ok", "ok"]
    assert [c.ru_name for c in cards] == FIXTURE_GT[U][:2]
    assert [c.is_local_player for c in cards] == [True, False]
    run = rec.last_run
    assert run["layout_supported"] is True and run["card_count"] == 2
    assert run["detection"]["ok"] is True and run["detection"]["card_count"] == 2
    assert len(run["cards"]) == 2 and all(len(c["attempts"]) == 1 for c in run["cards"])
    assert run["cards"][0]["crop"] == [963, 540, 1275, 622]
    assert rec.last_layout is not None and rec.last_layout.card_count == 2
    assert rec.last_layout.columns == ((963, 540, 1275, 622), (1285, 540, 1597, 622))
    assert fake.sizes == [(312, 82), (312, 82)]
    assert rec.last_run["layout"]["plates"][0] == [968, 730, 302, 132]
    assert rec.last_run["layout"]["plates"][1] == [1290, 730, 302, 132]


def test_recognizer_returns_three_cards_with_fake_ocr(fallback_components):
    frame = synth_cards(_fixture(U), 3)
    fake = _FakeOcr(_lines_for(FIXTURE_GT[U][:3]))
    rec = _make_rec(fallback_components, fake)
    cards = rec.recognize(image=frame)
    assert [c.index for c in cards] == [0, 1, 2]
    assert [c.ru_name for c in cards] == FIXTURE_GT[U][:3]
    assert rec.last_run["card_count"] == 3
    assert [c["crop"] for c in rec.last_run["cards"]] == [
        [802, 540, 1114, 622], [1124, 540, 1436, 622], [1446, 540, 1758, 622],
    ]
    assert not any(c.is_local_player for c in cards)


def test_recognizer_keeps_four_card_fallback_on_blank_and_forced_count(fallback_components):
    blank = Image.new("RGB", (2560, 1440), (0, 0, 0))
    fake = _FakeOcr([[""]] * 12)
    rec = _make_rec(fallback_components, fake)
    cards = rec.recognize(image=blank)
    assert len(cards) == 4 and all(c.status == "unknown" for c in cards)
    assert rec.last_run["detection"]["ok"] is False
    assert "fallback: 4 cards" in rec.last_run["detection"]["reason"]
    assert rec.last_run["card_count"] == 4 and rec.last_run["layout_supported"] is True

    # Forced count for calibration / the probe (fake OCR returns 2 names).
    frame = synth_cards(_fixture(U), 2)
    fake2 = _FakeOcr(_lines_for(FIXTURE_GT[U][:2]))
    rec2 = _make_rec(fallback_components, fake2)
    cards2 = rec2.recognize(image=frame, card_count=2)
    assert len(cards2) == 2 and [c.ru_name for c in cards2] == FIXTURE_GT[U][:2]


def test_recognizer_uses_ui_scale_from_env_for_125_percent(fallback_components, monkeypatch):
    monkeypatch.setenv(ENV_UI_SCALE, "1.25")
    frame = scaled_frame(_fixture(U), 2560, 1440, ui=1.25)
    fake = _FakeOcr(_lines_for(FIXTURE_GT[U]))
    rec = _make_rec(fallback_components, fake)
    cards = rec.recognize(image=frame)
    assert [c.ru_name for c in cards] == FIXTURE_GT[U]
    run = rec.last_run
    assert run["ui_scale"] == 1.25 and run["ui_scale_source"] == "env"
    assert run["layout"]["scale"] == 1.25
    assert rec.last_layout.plate_top == 732 and rec.last_layout.plate_height == 165
    # OCR crops were taken at the 125% geometry.
    assert fake.sizes[0] == (390, 103)  # (866-476, 598-495)


def test_recognizer_auto_rescues_bad_ui_scale_and_rejects_unsupported_without_detect(fallback_components):
    frame = _fixture(U)
    # detect_layout=False + out-of-range UI scale -> "?" on all four cards, no OCR calls.
    fake = _FakeOcr(_lines_for(FIXTURE_GT[U]))
    rec = _make_rec(fallback_components, fake, ui_scale=1.5, detect_layout=False)
    cards = rec.recognize(image=frame)
    assert len(cards) == 4 and all(c.status == "unknown" and c.raw_text == "" for c in cards)
    assert fake.calls == []
    run = rec.last_run
    assert run["layout_supported"] is False and "UI scale" in run["layout_warning"]
    assert run["detection"]["ok"] is False and run["card_count"] == 4

    # With detection on, the same wrong config is rescued from the frame (true scale 1.0).
    fake2 = _FakeOcr(_lines_for(FIXTURE_GT[U]))
    rec2 = _make_rec(fallback_components, fake2, ui_scale=1.5)
    cards2 = rec2.recognize(image=frame)
    assert [c.status for c in cards2] == ["ok"] * 4
    run2 = rec2.last_run
    assert run2["layout_supported"] is True and run2["ui_scale"] == 1.0
    assert run2["ui_scale_source"] == "detected"
    assert run2["ui_scale_warning"] and "outside" in run2["ui_scale_warning"]
    assert run2["detection"]["scale_search"] is True


def test_recognizer_unsupported_aspect_still_unknown(fallback_components):
    fake = _FakeOcr([[""]] * 4)
    rec = _make_rec(fallback_components, fake)
    cards = rec.recognize(image=Image.new("RGB", (1280, 1024), (0, 0, 0)))
    assert len(cards) == 4 and all(c.status == "unknown" for c in cards)
    assert rec.last_run["layout_supported"] is False
    assert "aspect" in rec.last_run["layout_warning"]
    assert fake.calls == []


def test_recognize_texts_autodetects_two_cards(fallback_components):
    frame = synth_cards(_fixture(U), 2)
    fake = _FakeOcr(_lines_for(FIXTURE_GT[U][:2]))
    rec = _make_rec(fallback_components, fake)
    texts = rec.recognize_texts(image=frame)
    assert len(texts) == 2
    assert "Джайра" in texts[0] and "Бёрстон" in texts[1]
    assert fake.sizes == [(312, 82), (312, 82)]


# --------------------------------------------------------------------------- debug capture
def test_capture_disabled_by_default(fallback_components, monkeypatch):
    monkeypatch.delenv(ENV_CAPTURE_DIR, raising=False)
    monkeypatch.delenv("HAVVFRAME_CAPTURE_FORMAT", raising=False)
    fake = _FakeOcr(_lines_for(FIXTURE_GT[U]))
    rec = _make_rec(fallback_components, fake)
    rec.recognize(image=_fixture(U))
    assert "capture" not in rec.last_run
    assert capture_dir_from_env() is None


def test_capture_saves_full_frame_crops_and_diag(fallback_components, tmp_path, monkeypatch):
    caps = tmp_path / "caps"
    monkeypatch.setenv(ENV_CAPTURE_DIR, str(caps))
    monkeypatch.delenv("HAVVFRAME_CAPTURE_FORMAT", raising=False)
    fake = _FakeOcr(_lines_for(FIXTURE_GT[U]))
    rec = _make_rec(fallback_components, fake)
    cards = rec.recognize(image=_fixture(U), local_item=GYRE_SYSTEMS_REF)
    assert [c.status for c in cards] == ["ok"] * 4

    cap = rec.last_run["capture"]
    assert cap["ok"] is True and cap["error"] == ""
    folder = Path(cap["folder"])
    assert folder.parent == caps and folder.name.startswith("ready_")
    assert folder.name.endswith(f"_{os.getpid()}")
    names = set(cap["files"])
    assert {"full.png", "info.json", "diag.json", "cards.json"} <= names
    assert {f"crop_{i}.png" for i in range(4)} <= names
    assert {f"crop_{i}_ocr_l.png" for i in range(4)} <= names
    assert (folder / "full.png").is_file() and (folder / "diag.json").is_file()
    assert Image.open(folder / "full.png").size == (2560, 1440)
    assert Image.open(folder / "crop_0.png").size == (312, 82)
    assert Image.open(folder / "crop_0_ocr_l.png").size == (624, 164)

    # latest pointer
    assert (caps / "latest.txt").read_text(encoding="utf-8").strip() == folder.name
    latest = json.loads((caps / "latest.json").read_text(encoding="utf-8"))
    assert latest["folder"] == folder.name and latest["path"] == str(folder)
    assert latest["image_size"] == [2560, 1440]

    # info.json: screen size, layout, UI scale, timestamp, detection; no PII keys.
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert info["schema"] == 1 and info["image_size"] == [2560, 1440]
    assert info["ui_scale"] == 1.0 and info["ui_scale_source"] == "env"
    assert info["layout"]["card_count"] == 4 and info["layout"]["supported"] is True
    assert info["layout"]["columns"][0] == [637, 540, 949, 622]
    assert info["layout"]["plates"][0] == [642, 730, 302, 132]
    assert info["detection"]["ok"] is True and info["detection"]["card_count"] == 4
    assert info["captured_at"] and info["captured_at_unix"] > 0
    assert not any(k in info for k in ("players", "nicknames", "account", "email"))

    # diag.json: OCR diagnostics (raw_text, score, margin, attempts) and crops.
    diag = json.loads((folder / "diag.json").read_text(encoding="utf-8"))
    ocr = diag["ocr"]
    assert len(ocr["cards"]) == 4
    for i, c in enumerate(ocr["cards"]):
        assert c["raw_text"] and c["score"] >= 92.0 and c["margin"] >= 5.0
        assert c["chosen_variant"] == "mask" and len(c["attempts"]) == 1
        assert c["crop"] == list(ScreenLayout.for_size(2560, 1440, ui_scale=1.0).crop_box(i))
    assert ocr["card_count"] == 4 and ocr["layout_supported"] is True
    assert ocr["local_matched_first"] is True

    cards_doc = json.loads((folder / "cards.json").read_text(encoding="utf-8"))
    assert len(cards_doc["cards"]) == 4
    assert cards_doc["cards"][0]["ru_name"] == FIXTURE_GT[U][0]
    assert cards_doc["cards"][0]["attempts"][0]["variant"] == "mask"

    # A second capture gets its own folder and moves latest.
    rec.recognize(image=_fixture(U), capture=True)
    cap2 = rec.last_run["capture"]
    assert cap2["ok"] and Path(cap2["folder"]) != folder
    assert (caps / "latest.txt").read_text(encoding="utf-8").strip() == Path(cap2["folder"]).name
    assert len(list(caps.glob("ready_*"))) == 2

    # capture=False skips writing.
    rec.recognize(image=_fixture(U), capture=False)
    assert "capture" not in rec.last_run
    assert len(list(caps.glob("ready_*"))) == 2


def test_capture_jpeg_and_unsupported_layout(fallback_components, tmp_path, monkeypatch):
    caps = tmp_path / "caps"
    monkeypatch.setenv(ENV_CAPTURE_DIR, str(caps))
    monkeypatch.setenv("HAVVFRAME_CAPTURE_FORMAT", "jpg")
    fake = _FakeOcr([[""]] * 4)
    rec = _make_rec(fallback_components, fake)
    cards = rec.recognize(image=Image.new("RGB", (1280, 1024), (0, 0, 0)))
    assert all(c.status == "unknown" for c in cards)
    cap = rec.last_run["capture"]
    assert cap["ok"] is True
    folder = Path(cap["folder"])
    assert (folder / "full.jpg").is_file() and not (folder / "full.png").exists()
    assert Image.open(folder / "full.jpg").size == (1280, 1024)
    assert not list(folder.glob("crop_*.png")), "no crops for an unsupported layout"
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert info["layout"]["supported"] is False and "aspect" in info["layout"]["warning"]
    assert info["detection"] is None
    diag = json.loads((folder / "diag.json").read_text(encoding="utf-8"))
    assert len(diag["ocr"]["cards"]) == 4 and diag["ocr"]["layout_supported"] is False


def test_capture_failure_never_breaks_recognition(fallback_components, tmp_path, monkeypatch):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv(ENV_CAPTURE_DIR, str(blocker))
    fake = _FakeOcr(_lines_for(FIXTURE_GT[U]))
    rec = _make_rec(fallback_components, fake)
    cards = rec.recognize(image=_fixture(U))
    assert [c.status for c in cards] == ["ok"] * 4, "recognition must survive a capture failure"
    cap = rec.last_run["capture"]
    assert cap["ok"] is False and cap["error"] and cap["folder"] == ""


def test_capture_saves_frame_when_ocr_fails(fallback_components, tmp_path, monkeypatch):
    """A failing OCR call still leaves a calibration frame + diagnostics (then re-raises)."""

    class _BoomOcr:
        def __init__(self):
            self.calls = 0

        def recognize(self, image, variant="mask"):
            self.calls += 1
            raise OcrError("boom")

    monkeypatch.delenv(ENV_CAPTURE_DIR, raising=False)
    rec = _make_rec(fallback_components, _BoomOcr())
    with pytest.raises(OcrError):
        rec.recognize(image=_fixture(U))
    assert "capture" not in rec.last_run and rec.last_run["error"].startswith("OcrError")
    assert rec.last_layout is not None and rec.last_layout.card_count == 4

    caps = tmp_path / "caps"
    monkeypatch.setenv(ENV_CAPTURE_DIR, str(caps))
    rec2 = _make_rec(fallback_components, _BoomOcr())
    with pytest.raises(OcrError):
        rec2.recognize(image=_fixture(U))
    run = rec2.last_run
    assert run["error"].startswith("OcrError") and run["capture"]["ok"] is True
    folder = Path(run["capture"]["folder"])
    assert (folder / "full.png").is_file() and (folder / "diag.json").is_file()
    diag = json.loads((folder / "diag.json").read_text(encoding="utf-8"))
    assert diag["ocr"]["error"].startswith("OcrError")
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert info["detection"]["card_count"] == 4 and info["layout"]["card_count"] == 4


def test_capture_for_two_cards_includes_two_crops(fallback_components, tmp_path, monkeypatch):
    caps = tmp_path / "caps"
    monkeypatch.setenv(ENV_CAPTURE_DIR, str(caps))
    frame = synth_cards(_fixture(U), 2)
    fake = _FakeOcr(_lines_for(FIXTURE_GT[U][:2]))
    rec = _make_rec(fallback_components, fake)
    rec.recognize(image=frame)
    cap = rec.last_run["capture"]
    assert cap["ok"] is True
    folder = Path(cap["folder"])
    assert (folder / "crop_0.png").is_file() and (folder / "crop_1.png").is_file()
    assert not (folder / "crop_2.png").exists()
    info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
    assert info["layout"]["card_count"] == 2
    assert info["layout"]["columns"] == [[963, 540, 1275, 622], [1285, 540, 1597, 622]]
    assert info["detection"]["card_count"] == 2


def test_save_debug_capture_direct(tmp_path):
    """The helper is usable on its own (layout_probe / future tooling)."""
    img = Image.new("RGB", (640, 360), (10, 20, 30))
    res = save_debug_capture(tmp_path / "c", img, info={"note": "x"}, now=1_700_000_000.0, pid=42)
    assert res.ok and res.folder is not None
    assert res.folder.name.startswith("ready_") and res.folder.name.endswith("_42")
    assert "full.png" in res.files and (res.folder / "info.json").is_file()
    info = json.loads((res.folder / "info.json").read_text(encoding="utf-8"))
    assert info["note"] == "x" and info["pid"] == 42 and info["image_size"] == [640, 360]
    # Same second + same pid -> a suffixed folder instead of overwriting.
    res2 = save_debug_capture(tmp_path / "c", img, now=1_700_000_000.0, pid=42)
    assert res2.ok and res2.folder != res.folder


# --------------------------------------------------------------------------- HUD: offsets / N cards / UI scale
@pytest.fixture(scope="module")
def qapp():
    prev = os.environ.get("QT_QPA_PLATFORM")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    created = QApplication.instance() is None
    app = QApplication.instance() or QApplication(["pytest-compat"])
    yield app
    if created:
        try:
            app.quit()
            app.shutdown()
        except Exception:  # noqa: BLE001
            pass
    if prev is None:
        os.environ.pop("QT_QPA_PLATFORM", None)
    else:
        os.environ["QT_QPA_PLATFORM"] = prev


def _cards(n: int) -> list[RewardCard]:
    names = ["Джайра Прайм: Система (Чертеж)", "Чертёж: Форма", "Акбронко Прайм (Чертеж)", "Брэйтон Прайм (Чертеж)"]
    out = []
    for i in range(n):
        out.append(RewardCard(
            index=i, ru_name=names[i % 4], raw_text=names[i % 4], status="ok",
            item_id=f"item-{i}", slug=f"item_{i}", score=100.0, margin=100.0,
            quote=PriceQuote(item_id=f"item-{i}", available=True, platinum=10 + i, per_trade=1,
                             unit_price=float(10 + i), seller_status="online", quantity=2,
                             fetched_at=1, stale=False, error=None),
        ))
    return out


def _render(path: Path, w: int, h: int, cards, **kw) -> np.ndarray:
    from havvframe.overlay.hud import render_hud_image

    kw.setdefault("show_caption", False)
    kw.setdefault("ui_scale", 1.0)
    img = render_hud_image(w, h, cards, **kw)
    assert img.save(str(path), "PNG")
    arr = np.asarray(Image.open(path).convert("RGBA"))
    assert arr.shape == (h, w, 4)
    return arr


def _alpha(arr: np.ndarray, rect: tuple[int, int, int, int], inset: int = 35, strip: int = 12) -> float:
    x, y, w, h = rect
    x0, x1 = x + inset, x + w - inset
    y0, y1 = y + h // 3, y + h // 3 + strip
    return float(arr[y0:y1, x0:x1, 3].mean())


def _alpha_runs(mask: np.ndarray, min_len: int = 20) -> list[tuple[int, int]]:
    """Contiguous horizontal runs of painted pixels (``mask`` = 1-D bool)."""
    xs = np.where(mask)[0]
    runs: list[tuple[int, int]] = []
    if len(xs) == 0:
        return runs
    start = prev = int(xs[0])
    for x in xs[1:]:
        x = int(x)
        if x - prev <= 2:
            prev = x
            continue
        if prev - start + 1 >= min_len:
            runs.append((start, prev))
        start = prev = x
    if prev - start + 1 >= min_len:
        runs.append((start, prev))
    return runs


def test_offset_shifts_plates_and_caption_reference_px(qapp, tmp_path):
    cards = _cards(4)
    lay = ScreenLayout.for_size(2560, 1440, ui_scale=1.0)
    capt = "HavvFrame · тест"
    base = _render(tmp_path / "base.png", 2560, 1440, cards, caption=capt, show_caption=True)
    shifted = _render(
        tmp_path / "shift.png", 2560, 1440, cards, caption=capt, show_caption=True,
        offset_x=350, offset_y=40,
    )
    # Base: four plate runs at row 740; caption above them.
    base_runs = _alpha_runs(base[740, :, 3] > 0)
    assert len(base_runs) == 4, base_runs
    for i, (s, e) in enumerate(base_runs):
        x, _y, w, _h = lay.plate_rect(i)
        assert abs(s - x) <= 2 and abs(e - (x + w - 1)) <= 3, (i, s, e, x, w)
    assert float(base[700:728, 645:900, 3].sum()) > 100, "caption should be painted in the baseline render"

    # Shifted (+350, +40): plates are at row 780+40, moved by exactly +350 px.
    shift_runs = _alpha_runs(shifted[780 + 40, :, 3] > 0)
    assert len(shift_runs) == 4, shift_runs
    for i, ((s, e), (bs, be)) in enumerate(zip(shift_runs, base_runs)):
        assert abs(s - (bs + 350)) <= 2 and abs(e - (be + 350)) <= 2, (i, s, e, bs, be)
        x, y, w, h = lay.plate_rect(i)
        assert _alpha(shifted, (x + 350, y + 40, w, h)) > 150, f"plate {i} not shifted"
    # Row 740 (inside base plates, above shifted plates at 770) is empty in the shifted render.
    assert _alpha_runs(shifted[740, :, 3] > 0) == []
    # Caption moved with the plates: old caption x is empty, the moved band has text pixels.
    assert float(shifted[700:728, 645:900, 3].sum()) == 0.0, "caption must not stay at the old x"
    assert float(shifted[740:768, 995:1350, 3].sum()) > 100, "caption must move with the plates"

    # Vertical offset only: plates move +200 px, nothing painted at the old band.
    down = _render(tmp_path / "down.png", 2560, 1440, cards, offset_y=200)
    assert _alpha_runs(down[740, :, 3] > 0) == []
    down_runs = _alpha_runs(down[740 + 200, :, 3] > 0)
    assert len(down_runs) == 4 and [s for s, _ in down_runs] == [s for s, _ in base_runs]
    for i in range(4):
        x, y, w, h = lay.plate_rect(i)
        assert _alpha(down, (x, y + 200, w, h)) > 150
    # Caption-only vertical move: -100 puts it above the plate band (y ~607..624).
    up = _render(tmp_path / "up.png", 2560, 1440, cards, caption=capt, show_caption=True, offset_y=-100)
    assert float(base[600:626, 645:900, 3].sum()) == 0.0
    assert float(up[600:626, 645:900, 3].sum()) > 100
    assert _alpha(up, (642, 630, 302, 132)) > 150


def test_offset_scales_with_screen_and_ui_scale(qapp, tmp_path):
    cards = _cards(4)
    # 1080p: layout scale 0.75 -> offset (40, 20) ref px = (30, 15) screen px.
    base = _render(tmp_path / "hd.png", 1920, 1080, cards)
    shifted = _render(tmp_path / "hd_shift.png", 1920, 1080, cards, offset_x=40, offset_y=20)
    lay = ScreenLayout.for_size(1920, 1080, ui_scale=1.0)
    x, y, w, h = lay.plate_rect(0)
    assert _alpha(base, (x, y, w, h), inset=25, strip=8) > 150
    assert _alpha(shifted, (x + 30, y + 15, w, h), inset=25, strip=8) > 150
    # Row 560 is inside the base plates (548..647) but above the shifted ones (563..).
    base_runs = _alpha_runs(base[560, :, 3] > 0)
    shift_runs = _alpha_runs(shifted[560 + 15, :, 3] > 0)
    assert len(base_runs) == 4 and len(shift_runs) == 4
    assert [s for s, _ in shift_runs] == [s + 30 for s, _ in base_runs], "40 ref px must be 30 px on 1080p"
    assert abs(base_runs[0][0] - x) <= 3, (base_runs[0], x)
    assert _alpha_runs(shifted[560, :, 3] > 0) == [], "offset must not be applied 1:1 on 1080p"

    # 2560x1440 + UI 125%: layout scale 1.25 -> offset (40, -20) = (50, -25) screen px.
    base2 = _render(tmp_path / "ui125.png", 2560, 1440, cards, ui_scale=1.25)
    shifted2 = _render(tmp_path / "ui125_shift.png", 2560, 1440, cards, ui_scale=1.25, offset_x=40, offset_y=-20)
    lay2 = ScreenLayout.for_size(2560, 1440, ui_scale=1.25)
    x, y, w, h = lay2.plate_rect(0)
    assert _alpha(base2, (x, y, w, h)) > 150
    assert _alpha(shifted2, (x + 50, y - 25, w, h)) > 150
    base_runs2 = _alpha_runs(base2[770, :, 3] > 0)
    shift_runs2 = _alpha_runs(shifted2[770, :, 3] > 0)
    assert len(base_runs2) == 4 and len(shift_runs2) == 4
    assert [s for s, _ in shift_runs2] == [s + 50 for s, _ in base_runs2]


def test_hud_plates_follow_one_to_three_card_columns(qapp, tmp_path):
    empty_ranges = {
        1: [(650, 900), (1600, 1900)],
        2: [(650, 900), (1610, 1900)],
        3: [(650, 790), (1770, 1900)],
    }
    for n in (1, 2, 3):
        cards = _cards(n)
        arr = _render(tmp_path / f"n{n}.png", 2560, 1440, cards)
        lay = ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=n)
        for i in range(n):
            assert _alpha(arr, lay.plate_rect(i)) > 150, f"N={n} plate {i} missing"
        # Plates exist exactly under the N reported columns: empty outside them.
        runs = _alpha_runs(arr[780, :, 3] > 0)
        assert len(runs) == n, (n, runs)
        for (s, e), rect in zip(runs, [lay.plate_rect(i) for i in range(n)]):
            assert abs(s - rect[0]) <= 2 and abs(e - (rect[0] + rect[2] - 1)) <= 3, (n, s, e, rect)
        for lo, hi in empty_ranges[n]:
            assert float(arr[780:800, lo:hi, 3].max()) == 0.0, (
                f"N={n}: no plate expected in x {lo}..{hi}"
            )
        # Explicit layout override works the same as the derived one.
        arr2 = _render(tmp_path / f"n{n}_layout.png", 2560, 1440, cards, layout=lay)
        assert np.array_equal(arr, arr2)


def test_hud_ui_scale_125_moves_plates(qapp, tmp_path):
    cards = _cards(4)
    arr = _render(tmp_path / "ui125.png", 2560, 1440, cards, ui_scale=1.25)
    lay = ScreenLayout.for_size(2560, 1440, ui_scale=1.25)
    assert _alpha(arr, lay.plate_rect(0)) > 150
    assert _alpha(arr, lay.plate_rect(3)) > 150
    # Above the 125% plate top (732) nothing is painted, while the 100% plate top is 730.
    assert float(arr[700:725, 600:2000, 3].max()) == 0.0
    # The 125% strip starts at x=476.. and ends at 2072 (wider than the 100% strip 642..1914).
    assert _alpha(arr, lay.plate_rect(0)) > 150
    assert float(arr[780:800, 620:650, 3].mean()) > 0  # inside plate 0 only when UI=125%
    # Explicit layout from the recognizer (auto-detected) is honoured over ui_scale.
    arr2 = _render(tmp_path / "ui125_layout.png", 2560, 1440, cards, layout=lay, ui_scale=1.0)
    assert np.array_equal(arr, arr2)


def test_hud_overlay_offset_and_layout_api(qapp):
    from havvframe.overlay.hud import HudOverlay

    overlay = HudOverlay(catalog=None, auto_show=True, foreground_watch=False, offset_x=12, offset_y=-8)
    try:
        assert (overlay.offset_x, overlay.offset_y) == (12, -8) and overlay.offsets == (12, -8)
        overlay.set_offset(30, 40)
        assert overlay.offsets == (30, 40)
        overlay.set_offset(offset_x=5)
        assert overlay.offsets == (5, 40), "None must keep the other axis"
        overlay.set_offset(offset_y=-15)
        assert overlay.offsets == (5, -15)
        overlay.offset_x = 7
        overlay.offset_y = 9
        assert overlay.offsets == (7, 9)
        assert overlay.set_offset() is None and overlay.offsets == (7, 9)

        cards = _cards(2)
        overlay.set_cards(cards)
        qapp.processEvents()
        assert overlay.is_visible and len(overlay.cards) == 2 and overlay.layout is None
        assert overlay.paint_count >= 1

        lay2 = ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=2)
        overlay.set_layout(lay2)
        assert overlay.layout == lay2
        qapp.processEvents()
        overlay.set_ui_scale(1.25)
        assert overlay.ui_scale == 1.25
        overlay.set_ui_scale(None)
        assert overlay.ui_scale is None

        # Explicit layout is kept while its column count matches, dropped on mismatch.
        overlay.set_cards(_cards(3))
        qapp.processEvents()
        assert overlay.layout is None
        overlay.set_cards(_cards(3), layout=ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=3))
        qapp.processEvents()
        assert overlay.layout is not None and overlay.layout.card_count == 3
        overlay.set_cards(_cards(4))
        qapp.processEvents()
        assert overlay.layout is None
        overlay.set_cards(_cards(4), layout=ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=4))
        qapp.processEvents()
        assert overlay.layout is not None and overlay.layout.card_count == 4
        # Clearing cards drops the layout and hides.
        overlay.set_cards([], layout=None)
        qapp.processEvents()
        assert not overlay.is_visible and overlay.layout is None
    finally:
        overlay.close()


def test_hud_overlay_paints_after_offset_change(qapp):
    from havvframe.overlay.hud import HudOverlay

    overlay = HudOverlay(auto_show=True, foreground_watch=False)
    try:
        overlay.set_cards(_cards(4))
        qapp.processEvents()
        before = overlay.paint_count
        overlay.set_offset(offset_x=25, offset_y=10)
        qapp.processEvents()
        assert overlay.offset_x == 25 and overlay.offset_y == 10
        assert overlay.paint_count > before, "set_offset must repaint a visible HUD"
    finally:
        overlay.close()


# --------------------------------------------------------------------------- tools/layout_probe.py
def _run_tool(args, *, timeout=120):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(TOOL), *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, env=env,
    )


def test_layout_probe_help_and_list(tmp_path):
    r = _run_tool(["--help"])
    assert r.returncode == 0 and "layout_probe" in r.stdout and "--ui-scale" in r.stdout

    cap = tmp_path / "caps"
    folder = cap / "ready_010203_1234"
    folder.mkdir(parents=True)
    _fixture(U).save(folder / "full.png")
    (folder / "info.json").write_text(json.dumps({
        "image_size": [2560, 1440], "ui_scale": 1.0, "layout": {"card_count": 4},
    }), encoding="utf-8")
    (cap / "latest.txt").write_text(folder.name + "\n", encoding="utf-8")
    r = _run_tool(["--capture-dir", str(cap), "--list"])
    assert r.returncode == 0 and folder.name in r.stdout and "2560" in r.stdout


def test_layout_probe_json_on_fixture_and_synthetic_two_cards(tmp_path):
    r = _run_tool([str(FIXTURES_DIR / R2), "--no-ocr", "--json"])
    assert r.returncode == 0, r.stderr
    doc = json.loads(r.stdout)
    assert doc["size"] == [2560, 1440] and doc["supported"] is True
    assert doc["aspect"] == "16:9" and doc["ui_scale"] == 1.0
    assert doc["card_count"] == 4 and doc["detection"]["ok"] is True
    assert doc["layout"]["columns"][0] == [637, 540, 949, 622]
    assert doc["plates"][0] == [642, 730, 302, 132]
    assert doc["cards"] == []

    # Synthetic 2-card frame + forced UI scale + no detection.
    frame = synth_cards(_fixture(U), 2)
    path = tmp_path / "two.png"
    frame.save(path)
    r = _run_tool([str(path), "--no-detect", "--no-ocr", "--ui-scale", "1.0", "--json"])
    assert r.returncode == 0, r.stderr
    doc = json.loads(r.stdout)
    assert doc["card_count"] == 4, "without detection the model layout stays 4 columns"
    r = _run_tool([str(path), "--no-ocr", "--json"])
    doc = json.loads(r.stdout)
    assert doc["card_count"] == 2 and doc["detection"]["ok"] is True
    assert doc["layout"]["columns"] == [[963, 540, 1275, 622], [1285, 540, 1597, 622]]
    assert doc["plates"] == [[968, 730, 302, 132], [1290, 730, 302, 132]]

    # Capture dir + --last resolves the capture's full.png.
    cap = tmp_path / "caps2"
    folder = cap / "ready_020304_77"
    folder.mkdir(parents=True)
    frame.save(folder / "full.png")
    (cap / "latest.txt").write_text(folder.name + "\n", encoding="utf-8")
    r = _run_tool(["--capture-dir", str(cap), "--last", "--no-ocr", "--json"])
    assert r.returncode == 0, r.stderr
    doc = json.loads(r.stdout)
    assert doc["image"].replace("\\", "/").endswith("ready_020304_77/full.png")
    assert doc["card_count"] == 2

    # A capture's info.json ui_scale is used as the primary hint (UI 125% frame).
    cap3 = tmp_path / "caps3"
    folder3 = cap3 / "ready_030405_88"
    folder3.mkdir(parents=True)
    scaled_frame(_fixture(R2), 2560, 1440, ui=1.25).save(folder3 / "full.png")
    (folder3 / "info.json").write_text(json.dumps({
        "image_size": [2560, 1440], "ui_scale": 1.25,
        "layout": {"card_count": 4}, "detection": {"ok": True, "card_count": 4},
    }), encoding="utf-8")
    (cap3 / "latest.txt").write_text(folder3.name + "\n", encoding="utf-8")
    r = _run_tool(["--capture-dir", str(cap3), "--last", "--no-ocr", "--json"])
    assert r.returncode == 0, r.stderr
    doc = json.loads(r.stdout)
    assert doc["ui_scale_hint"] == 1.25 and doc["ui_scale"] == 1.25
    assert doc["card_count"] == 4 and doc["detection"]["ok"] is True
    assert doc["detection"]["scale_search"] is False
    assert doc["layout"]["columns"][0] == [476, 495, 866, 598]

    # Non-existent input -> exit 2 and a clear message.
    r = _run_tool([str(tmp_path / "nope.png"), "--no-ocr"])
    assert r.returncode == 2 and "no images" in r.stderr


def test_layout_probe_ocr_text_on_fixture():
    if not WindowsOcr.is_available("ru-RU"):
        pytest.skip("Windows OCR ru-RU is not installed on this machine")
    r = _run_tool([str(FIXTURES_DIR / R2), "--json"], timeout=180)
    assert r.returncode == 0, r.stderr
    doc = json.loads(r.stdout)
    texts = [c["text"].lower() for c in doc["cards"]]
    assert len(texts) == 4
    assert "коринф" in texts[0] and "лезвие" in texts[1] and "форма" in texts[2] and "брэйтон" in texts[3]
    r2 = _run_tool([str(FIXTURES_DIR / R2)])
    assert r2.returncode == 0 and "detected 4 card" in r2.stdout and "Коринф" in r2.stdout
