"""Fallback OCR: bundled Tesseract 5 (rus) for Windows without the ru-RU OCR pack.

A friend's modified Windows cannot install the ru-RU OCR language pack
(`Add-WindowsCapability … 0x80072EE6`), so the release build bundles Tesseract
with the ``rus`` model; ``create_ocr()`` picks it when Windows OCR has no
Russian recognizer.  assets/tesseract is git-ignored (~120 MB) — these tests
skip in a clean clone / CI.
"""
from __future__ import annotations

import pytest
from PIL import Image

from havvframe.vision.ocr import OcrError, TesseractOcr, WindowsOcr, create_ocr
from havvframe.vision.reward_parser import RewardRecognizer
from havvframe.vision.screen import ScreenLayout

from _vision_fixtures import FIXTURE_GT, FIXTURES_DIR, fallback_components

U = "reward_user_0324.png"
HAS_TESS = TesseractOcr.is_available()


def _fixture(name: str = U) -> Image.Image:
    return Image.open(FIXTURES_DIR / name).convert("RGB")


def test_create_ocr_forced_engines():
    tess = create_ocr(engine="tesseract")
    try:
        assert isinstance(tess, TesseractOcr)
    finally:
        tess.close()
    win = create_ocr(engine="windows")
    assert isinstance(win, WindowsOcr)


def test_tesseract_missing_binary_raises_ocr_error(tmp_path):
    ocr = TesseractOcr(exe=tmp_path / "nope.exe", tessdata_dir=tmp_path)
    with pytest.raises(OcrError):
        ocr.recognize(Image.new("RGB", (80, 40), (0, 0, 0)))


@pytest.mark.skipif(not HAS_TESS, reason="bundled Tesseract not present (git-ignored assets/tesseract)")
def test_tesseract_reads_public_fixture_card():
    im = _fixture()
    lay = ScreenLayout.for_size(im.width, im.height, ui_scale=1.0, card_count=4)
    with TesseractOcr() as ocr:
        res = ocr.recognize(im.crop(lay.crop_box(0)), "mask")
        res3 = ocr.recognize(im.crop(lay.crop_box(3)), "mask3")
    assert "Джайра" in res.text and "Система" in res.text
    assert "Система" in res3.text  # the 2-line 4th card needs the x3 mask variant
    assert res.language == "ru-RU"


@pytest.mark.skipif(not HAS_TESS, reason="bundled Tesseract not present (git-ignored assets/tesseract)")
def test_recognizer_with_tesseract_fallback_reads_fixture(fallback_components):
    ocr = TesseractOcr()
    try:
        rec = RewardRecognizer(
            fallback_components.catalog, fallback_components.matcher, ocr=ocr,
        )
        cards = rec.recognize(image=_fixture(), capture=False)
    finally:
        ocr.close()
    assert [c.status for c in cards] == ["ok"] * 4
    assert [c.ru_name for c in cards] == FIXTURE_GT[U]
