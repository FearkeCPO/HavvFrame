"""Windows OCR (WinRT ``Windows.Media.Ocr``, ru-RU) with the reward-card preprocessing.

The verified recipe (docs/research/relic-ocr-overlay.md §3.3) is:

1. crop the card's name band (four column crops, y 540–622 at 2560x1440);
2. mask bright text: ``mask = (max(R, G, B) > 135) -> 255`` (dark card background drops out);
3. upscale x2 with LANCZOS;
4. feed the 8-bit PNG to the ru-RU Windows OCR engine and join its lines with spaces.

On the three reference frames this gives 4/4 exact names in ~0.10–0.15 s per frame
(the first call pays ~0.4 s engine start-up).  ``OcrResult`` keeps the raw lines so
that the recognizer can retry a doubtful card with a different variant
(``mask3`` / ``x3`` colour).
"""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

import numpy as np
from PIL import Image

__all__ = [
    "OcrError",
    "OcrResult",
    "WindowsOcr",
    "TesseractOcr",
    "create_ocr",
    "preprocess_card",
    "join_ocr_lines",
    "VARIANT_NAMES",
    "DEFAULT_LANG",
]

DEFAULT_LANG = "ru-RU"
DEFAULT_THRESHOLD = 135

#: Preprocessing variants understood by :func:`preprocess_card`.
VARIANT_NAMES = ("mask", "mask3", "x2", "x3", "color", "gray")


class OcrError(RuntimeError):
    """Windows OCR is unavailable or failed for this image."""


@dataclass
class OcrResult:
    """Result of one OCR pass over one card crop."""

    text: str = ""
    lines: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0
    variant: str = "mask"
    language: str = DEFAULT_LANG

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()


def join_ocr_lines(lines: list[str]) -> str:
    """Join OCR lines into one string (two-line card names are read separately)."""
    parts: list[str] = []
    for line in lines:
        s = " ".join(str(line).replace("\u00a0", " ").split())
        if s:
            parts.append(s)
    return " ".join(parts).strip()


def preprocess_card(
    image: Image.Image,
    variant: str = "mask",
    *,
    threshold: int = DEFAULT_THRESHOLD,
    scale: Optional[int] = None,
) -> Image.Image:
    """Preprocess a reward-card crop for Windows OCR.

    ``mask``  - brightness mask ``max(R,G,B) > threshold`` (L mode), x2 LANCZOS.
    ``mask3`` - the same mask upscaled x3.
    ``x2`` / ``x3`` - colour image upscaled (fallback variant).
    ``color`` - the crop as-is; ``gray`` - autocontrast grayscale.
    """
    img = image.convert("RGB") if image.mode != "RGB" else image
    if variant == "color":
        return img
    if variant == "gray":
        from PIL import ImageOps

        return ImageOps.autocontrast(img.convert("L"), cutoff=1)
    if variant in ("mask", "mask3"):
        arr = np.asarray(img, dtype=np.uint8)
        mx = arr.max(axis=2)
        m = Image.fromarray(((mx > int(threshold)).astype(np.uint8)) * 255, "L")
        factor = scale if scale is not None else (2 if variant == "mask" else 3)
        if factor != 1:
            m = m.resize((m.width * factor, m.height * factor), Image.LANCZOS)
        return m
    if variant in ("x2", "x3"):
        factor = scale if scale is not None else (2 if variant == "x2" else 3)
        return img.resize((img.width * factor, img.height * factor), Image.LANCZOS)
    raise ValueError(f"unknown OCR preprocessing variant: {variant!r}")


def _cleanup_ocr_temp(temp_path: Path, temp_dir: Path, owns_dir: bool) -> None:
    """Best-effort removal of the engine PNG and its private temp directory."""
    try:
        temp_path.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 - cleanup must not mask the caller's work
        pass
    if owns_dir:
        try:
            shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:  # noqa: BLE001 - cleanup must not make close() raise
            pass


class WindowsOcr:
    """Synchronous wrapper around the WinRT ru-RU OCR engine.

    The WinRT engine is created lazily and cached on the instance.  Each call saves
    the preprocessed crop to a private temp PNG (WinRT's ``StorageFile`` needs a
    path), decodes it and runs ``OcrEngine.recognize_async`` via ``asyncio.run``.

    This class is safe to call from a worker thread (each call creates its own
    event loop); do not call it from inside an already running asyncio loop.
    """

    def __init__(
        self,
        lang: str = DEFAULT_LANG,
        *,
        threshold: int = DEFAULT_THRESHOLD,
        temp_dir: Optional[Union[str, Path]] = None,
    ) -> None:
        self.lang = lang
        self.threshold = threshold
        self._owns_temp_dir = not temp_dir
        self._temp_dir = Path(temp_dir) if temp_dir else Path(tempfile.mkdtemp(prefix="havvframe_ocr_"))
        self._temp_dir.mkdir(parents=True, exist_ok=True)
        self._temp_path = self._temp_dir / f"ocr_{id(self):x}.png"
        self._engine = None
        self._lock = threading.Lock()
        self._counter = 0
        self.last_error: Optional[str] = None

    # ------------------------------------------------------------------ probing
    @staticmethod
    def available_languages() -> list[str]:
        try:
            from winrt.windows.media.ocr import OcrEngine

            return [getattr(l, "language_tag", str(l)) for l in OcrEngine.available_recognizer_languages]
        except Exception:  # noqa: BLE001 - WinRT not installed / not Windows
            return []

    @classmethod
    def is_available(cls, lang: str = DEFAULT_LANG) -> bool:
        langs = cls.available_languages()
        base = lang.split("-")[0].lower()
        return any(t.lower() == lang.lower() or t.lower().split("-")[0] == base for t in langs)

    def _get_engine(self):
        if self._engine is not None:
            return self._engine
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.media.ocr import OcrEngine
        except Exception as exc:  # noqa: BLE001
            raise OcrError(f"WinRT OCR is not available: {type(exc).__name__}: {exc}") from exc
        engine = None
        # Try the exact locale first, then its base language ("ru").
        candidates = [self.lang]
        base = self.lang.split("-")[0]
        if base.lower() != self.lang.lower():
            candidates.append(base)
        for tag in candidates:
            try:
                engine = OcrEngine.try_create_from_language(Language(tag))
            except Exception:  # noqa: BLE001
                engine = None
            if engine is not None:
                break
        if engine is None:
            try:
                engine = OcrEngine.try_create_from_user_profile_languages()
            except Exception:  # noqa: BLE001
                engine = None
        if engine is None:
            raise OcrError(
                f"Windows OCR engine is unavailable for {self.lang!r}; "
                f"installed: {self.available_languages()}"
            )
        self._engine = engine
        return engine

    # ------------------------------------------------------------------ OCR
    def recognize(
        self,
        image: Union[Image.Image, str, Path],
        variant: str = "mask",
        *,
        threshold: Optional[int] = None,
    ) -> OcrResult:
        """Preprocess ``image`` (PIL image or path) and recognize it with WinRT."""
        t0 = time.perf_counter()
        if isinstance(image, (str, Path)):
            img = Image.open(image)
            img.load()
        else:
            img = image
        proc = preprocess_card(
            img,
            variant,
            threshold=self.threshold if threshold is None else int(threshold),
        )
        engine = self._get_engine()
        with self._lock:
            self._counter += 1
            path = self._temp_path
            # Overwrite one private file; WinRT reads it synchronously before returning.
            proc.save(path, format="PNG")
            lines = self._run(engine, path)
        text = join_ocr_lines(lines)
        return OcrResult(
            text=text,
            lines=lines,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            variant=variant,
            language=self.lang,
        )

    def recognize_text(self, image: Union[Image.Image, str, Path], variant: str = "mask") -> str:
        return self.recognize(image, variant).text

    def _run(self, engine, path: Path) -> list[str]:
        async def _go() -> list[str]:
            from winrt.windows.graphics.imaging import BitmapDecoder
            from winrt.windows.storage import FileAccessMode, StorageFile

            file = await StorageFile.get_file_from_path_async(str(path))
            stream = await file.open_async(FileAccessMode.READ)
            decoder = await BitmapDecoder.create_async(stream)
            bitmap = await decoder.get_software_bitmap_async()
            result = await engine.recognize_async(bitmap)
            out: list[str] = []
            for line in result.lines:
                txt = str(getattr(line, "text", "") or "")
                if txt.strip():
                    out.append(txt)
            return out

        try:
            return asyncio.run(_go())
        except OcrError:
            raise
        except BaseException as exc:  # noqa: BLE001 - includes asyncio.CancelledError (BaseException)
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise OcrError(f"Windows OCR failed: {type(exc).__name__}: {exc}") from exc

    def close(self) -> None:
        _cleanup_ocr_temp(self._temp_path, self._temp_dir, self._owns_temp_dir)
        try:
            self._engine = None
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self) -> "WindowsOcr":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


# --------------------------------------------------------------------------- Tesseract fallback
def _tesseract_candidates() -> list[Path]:
    """Where the bundled Tesseract fallback may live (exe dir / _MEIPASS / repo / PATH)."""
    out: list[Path] = []
    env = os.environ.get("HAVVFRAME_TESSERACT")
    if env:
        out.append(Path(env))
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
        roots.append(Path(meipass) / "assets")
    try:
        exe_dir = Path(sys.executable).resolve().parent
        roots.append(exe_dir)
        roots.append(exe_dir / "_internal")
    except Exception:  # noqa: BLE001
        pass
    try:
        roots.append(Path(__file__).resolve().parents[3])  # repo root: src/havvframe/vision/ocr.py
    except Exception:  # noqa: BLE001
        pass
    for root in roots:
        out.append(root / "tesseract" / "tesseract.exe")
        out.append(root / "assets" / "tesseract" / "tesseract.exe")
    # 0.5.0: a Tesseract downloaded back from «Настройки → Система» lives in the user data dir.
    try:
        from ..core import paths as _paths

        out.append(_paths.app_data_dir() / "tesseract" / "tesseract.exe")
    except Exception:  # noqa: BLE001
        pass
    which = shutil.which("tesseract")
    if which:
        out.append(Path(which))
    return out


class TesseractOcr:
    """Fallback OCR: Tesseract 5 with the Russian model (``rus``), bundled with the app.

    Used when the Windows ru-RU OCR language is not installed (modified Windows
    builds, language packs unavailable — selfcheck "Windows OCR (ru-RU)" ✗).
    Same API as :class:`WindowsOcr`: ``recognize(image, variant) -> OcrResult``.
    Verified on the 1080p cards of 2026-12-20: the ``mask`` variant reads
    «Закти Прайм: Приёмник», «Чертёж: Форма», «Чертёж: Бёрстон Прайм» etc.
    """

    LANG = "rus"

    def __init__(
        self,
        *,
        exe: Optional[Union[str, Path]] = None,
        tessdata_dir: Optional[Union[str, Path]] = None,
        threshold: int = DEFAULT_THRESHOLD,
        psm: str = "6",
        timeout: float = 30.0,
        temp_dir: Optional[Union[str, Path]] = None,
    ) -> None:
        self.threshold = threshold
        self.psm = str(psm)
        self.timeout = float(timeout)
        self.lang = self.LANG
        self.last_error: Optional[str] = None
        self._owns_temp_dir = not temp_dir
        self._temp_dir = Path(temp_dir) if temp_dir else Path(tempfile.mkdtemp(prefix="havvframe_tess_"))
        self._temp_dir.mkdir(parents=True, exist_ok=True)
        self._temp_path = self._temp_dir / f"tess_{id(self):x}.png"
        self._lock = threading.Lock()
        self._counter = 0
        if exe is not None:
            self.exe: Optional[Path] = Path(exe)
        else:
            self.exe = self.find_exe()
        if tessdata_dir is not None:
            self.tessdata_dir: Optional[Path] = Path(tessdata_dir)
        elif os.environ.get("HAVVFRAME_TESSDATA"):
            self.tessdata_dir = Path(os.environ["HAVVFRAME_TESSDATA"])
        elif self.exe is not None:
            self.tessdata_dir = self.exe.parent / "tessdata"
        else:
            self.tessdata_dir = None

    @staticmethod
    def find_exe() -> Optional[Path]:
        for cand in _tesseract_candidates():
            try:
                if cand.is_file():
                    return cand
            except OSError:
                continue
        return None

    @classmethod
    def is_available(cls) -> bool:
        # 0.5.0: «Настройки → Система» can switch the Tesseract fallback off.
        if str(os.environ.get("HAVVFRAME_DISABLE_TESSERACT", "")).strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        ):
            return False
        exe = cls.find_exe()
        if exe is None:
            return False
        try:
            td = exe.parent / "tessdata"
            if not (td / "rus.traineddata").is_file():
                td = Path(os.environ.get("HAVVFRAME_TESSDATA", "")) if os.environ.get("HAVVFRAME_TESSDATA") else td
            return (td / "rus.traineddata").is_file()
        except OSError:
            return False

    def recognize(
        self,
        image: Union[Image.Image, str, Path],
        variant: str = "mask",
        *,
        threshold: Optional[int] = None,
    ) -> OcrResult:
        """Preprocess ``image`` and recognize it with the bundled Tesseract."""
        t0 = time.perf_counter()
        if isinstance(image, (str, Path)):
            img = Image.open(image)
            img.load()
        else:
            img = image
        proc = preprocess_card(
            img,
            variant,
            threshold=self.threshold if threshold is None else int(threshold),
        )
        if self.exe is None or self.tessdata_dir is None:
            raise OcrError(
                "Tesseract OCR fallback is not installed (tesseract.exe / tessdata not found)"
            )
        with self._lock:
            self._counter += 1
            proc.save(self._temp_path, format="PNG")
            cmd = [
                str(self.exe), str(self._temp_path), "stdout",
                "--tessdata-dir", str(self.tessdata_dir),
                "-l", self.lang, "--psm", self.psm,
            ]
            flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0
            env = dict(os.environ)
            env["OMP_THREAD_LIMIT"] = "1"
            try:
                res = subprocess.run(
                    cmd, capture_output=True, timeout=self.timeout, creationflags=flags, env=env,
                )
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"
                raise OcrError(f"Tesseract OCR failed: {type(exc).__name__}: {exc}") from exc
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", "replace").strip()[:200]
            self.last_error = f"exit {res.returncode}: {err}"
            raise OcrError(f"Tesseract OCR failed (exit {res.returncode}): {err}")
        text = res.stdout.decode("utf-8", "replace")
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return OcrResult(
            text=join_ocr_lines(lines),
            lines=lines,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            variant=variant,
            language=DEFAULT_LANG,
        )

    def recognize_text(self, image: Union[Image.Image, str, Path], variant: str = "mask") -> str:
        return self.recognize(image, variant).text

    def close(self) -> None:
        _cleanup_ocr_temp(self._temp_path, self._temp_dir, self._owns_temp_dir)

    def __enter__(self) -> "TesseractOcr":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def create_ocr(*, engine: Optional[str] = None) -> Union[WindowsOcr, TesseractOcr]:
    """Pick the OCR engine: Windows ru-RU first, bundled Tesseract as a fallback.

    ``engine`` (or env ``HAVVFRAME_OCR_ENGINE``) may force ``windows`` or
    ``tesseract``; by default the Windows ru-RU recognizer is used when
    installed, otherwise the bundled Tesseract 5 (rus) — so a modified Windows
    without the ru-RU language pack still works.
    """
    mode = (engine or os.environ.get("HAVVFRAME_OCR_ENGINE") or "auto").strip().lower()
    if mode in ("tesseract", "tess"):
        return TesseractOcr()
    if mode in ("windows", "winrt", "win"):
        return WindowsOcr()
    if WindowsOcr.is_available():
        return WindowsOcr()
    if TesseractOcr.is_available():
        return TesseractOcr()
    return WindowsOcr()
