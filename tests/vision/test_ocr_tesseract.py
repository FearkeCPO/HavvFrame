"""Fallback OCR: bundled Tesseract 5 (rus) for Windows without the ru-RU OCR pack.

A friend's modified Windows cannot install the ru-RU OCR language pack
(`Add-WindowsCapability … 0x80072EE6`), so the release build bundles Tesseract
with the ``rus`` model; ``create_ocr()`` picks it when Windows OCR has no
Russian recognizer.  assets/tesseract is git-ignored (~120 MB) — these tests
skip in a clean clone / CI.
"""
from __future__ import annotations

import shutil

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


def _windows_ocr(tmp_path, **kwargs):
    return WindowsOcr(**kwargs)


def _tesseract_ocr(tmp_path, **kwargs):
    return TesseractOcr(exe=tmp_path / "nope.exe", tessdata_dir=tmp_path, **kwargs)


def test_create_ocr_forced_engines():
    tess = create_ocr(engine="tesseract")
    try:
        assert isinstance(tess, TesseractOcr)
    finally:
        tess.close()
    win = create_ocr(engine="windows")
    try:
        assert isinstance(win, WindowsOcr)
    finally:
        win.close()


@pytest.mark.parametrize(
    "make_ocr", [_windows_ocr, _tesseract_ocr], ids=["windows", "tesseract"]
)
def test_close_removes_owned_temp_dir_and_is_idempotent(make_ocr, tmp_path):
    ocr = make_ocr(tmp_path)
    temp_dir = ocr._temp_dir
    try:
        assert temp_dir.is_dir()
        ocr._temp_path.write_bytes(b"generated")
        (temp_dir / "leftover.tmp").write_bytes(b"owned")
    finally:
        ocr.close()
    assert not temp_dir.exists()
    ocr.close()


@pytest.mark.parametrize(
    "make_ocr", [_windows_ocr, _tesseract_ocr], ids=["windows", "tesseract"]
)
def test_close_preserves_caller_temp_dir(make_ocr, tmp_path):
    caller_dir = tmp_path / "caller_ocr"
    caller_dir.mkdir()
    sentinel = caller_dir / "keep.txt"
    sentinel.write_bytes(b"caller data")
    ocr = make_ocr(tmp_path, temp_dir=caller_dir)
    try:
        assert ocr._temp_dir == caller_dir
        ocr._temp_path.write_bytes(b"generated")
    finally:
        ocr.close()
    assert not ocr._temp_path.exists()
    assert caller_dir.is_dir()
    assert sentinel.read_bytes() == b"caller data"


@pytest.mark.parametrize(
    "make_ocr", [_windows_ocr, _tesseract_ocr], ids=["windows", "tesseract"]
)
def test_close_is_best_effort_when_cleanup_fails(make_ocr, tmp_path, monkeypatch):
    ocr = make_ocr(tmp_path)
    temp_dir = ocr._temp_dir

    def broken_cleanup(*args, **kwargs):
        raise OSError("cleanup failed")

    with monkeypatch.context() as patch:
        patch.setattr(type(ocr._temp_path), "unlink", broken_cleanup)
        patch.setattr(shutil, "rmtree", broken_cleanup)
        ocr.close()
    shutil.rmtree(temp_dir, ignore_errors=True)


def test_windows_ocr_engine_setup_stays_lazy(monkeypatch):
    def unexpected_setup():
        raise AssertionError("OCR engine must be created only by recognize()")

    monkeypatch.setattr(WindowsOcr, "_get_engine", unexpected_setup)
    ocr = WindowsOcr()
    ocr.close()
    assert ocr._engine is None


def test_tesseract_missing_binary_raises_ocr_error(tmp_path):
    ocr = TesseractOcr(exe=tmp_path / "nope.exe", tessdata_dir=tmp_path)
    try:
        with pytest.raises(OcrError):
            ocr.recognize(Image.new("RGB", (80, 40), (0, 0, 0)))
    finally:
        ocr.close()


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
