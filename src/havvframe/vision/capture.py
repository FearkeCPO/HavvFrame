"""Optional debug capture of reward frames for calibration (v0.1.1).

When the env var ``HAVVFRAME_CAPTURE_DIR`` is set, :meth:`RewardRecognizer.recognize`
saves everything needed to calibrate a layout / UI scale / card count that we
cannot reproduce locally::

    <HAVVFRAME_CAPTURE_DIR>/
        ready_<HHMMSS>_<pid>/
            full.png              full frame (lossless; JPEG if HAVVFRAME_CAPTURE_FORMAT=jpg)
            crop_0.png ...        raw OCR ROI crop per card (name band)
            crop_0_mask.png ...   the preprocessed image actually fed to OCR
            info.json             screen size, layout, ui scale, card count, detector
            diag.json             last_run diagnostics (raw_text, score, margin, attempts …)
            cards.json            short per-card summary (index/status/ru_name/…)
        latest.txt                name of the most recent ready_* folder
        latest.json               {folder, path, captured_at}

Without the env var nothing is created and the only cost is one
``os.environ.get`` — recognition code paths are identical.

PII: the files contain no player nicknames or account data from HavvFrame;
the screenshot itself is the user's screen (it does contain Warframe's player
names on the reward screen — tell users to blur them before sharing publicly).
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Union

from PIL import Image

__all__ = [
    "ENV_CAPTURE_DIR",
    "ENV_CAPTURE_FORMAT",
    "CAPTURE_SCHEMA",
    "CaptureResult",
    "capture_dir_from_env",
    "save_debug_capture",
]

ENV_CAPTURE_DIR = "HAVVFRAME_CAPTURE_DIR"
ENV_CAPTURE_FORMAT = "HAVVFRAME_CAPTURE_FORMAT"
CAPTURE_SCHEMA = 1


@dataclass
class CaptureResult:
    ok: bool = False
    folder: Optional[Path] = None
    files: list[str] = field(default_factory=list)
    error: str = ""
    skipped: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "folder": str(self.folder) if self.folder else "",
            "files": list(self.files),
            "error": self.error,
            "skipped": self.skipped,
        }


def capture_dir_from_env() -> Optional[Path]:
    """``HAVVFRAME_CAPTURE_DIR`` as a Path, or ``None`` when unset/empty."""
    raw = os.environ.get(ENV_CAPTURE_DIR)
    if raw is None:
        return None
    raw = raw.strip().strip('"').strip("'")
    if not raw:
        return None
    return Path(raw).expanduser()


def _capture_format() -> str:
    raw = (os.environ.get(ENV_CAPTURE_FORMAT) or "png").strip().lower()
    return "jpg" if raw in ("jpg", "jpeg") else "png"


def _iso(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return ""


def _write_json(path: Path, payload: Any) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    path.write_text(text, encoding="utf-8")


def save_debug_capture(
    capture_root: Union[str, Path],
    image: Image.Image,
    *,
    layout: Any = None,
    diag: Optional[Mapping[str, Any]] = None,
    crops: Sequence[Optional[Image.Image]] = (),
    ocr_crops: Sequence[Optional[Image.Image]] = (),
    detections: Any = None,
    info: Optional[Mapping[str, Any]] = None,
    now: Optional[float] = None,
    pid: Optional[int] = None,
) -> CaptureResult:
    """Save one debug capture under ``capture_root``; never raises.

    Returns :class:`CaptureResult` (``ok=False`` + ``error`` on failure).  The
    caller keeps the recognition result regardless.
    """
    result = CaptureResult()
    try:
        root = Path(capture_root).expanduser()
        root.mkdir(parents=True, exist_ok=True)
        ts = time.time() if now is None else float(now)
        pid = os.getpid() if pid is None else int(pid)
        stamp = datetime.fromtimestamp(ts).strftime("%H%M%S")
        base = f"ready_{stamp}_{pid}"
        folder = root / base
        n = 2
        while True:
            try:
                folder.mkdir(parents=False, exist_ok=False)
                break
            except FileExistsError:
                folder = root / f"{base}_{n}"
                n += 1
                if n > 99:
                    raise OSError("too many capture folders in the same second") from None
        result.folder = folder
        files: list[str] = []

        # ---- full frame -----------------------------------------------------
        fmt = _capture_format()
        if fmt == "jpg":
            full_name = "full.jpg"
            image.convert("RGB").save(folder / full_name, format="JPEG", quality=95, subsampling=0)
        else:
            full_name = "full.png"
            image.save(folder / full_name, format="PNG")
        files.append(full_name)

        # ---- per-card crops (raw ROI + the preprocessed image fed to OCR) ---
        for i, crop in enumerate(crops):
            if crop is None:
                continue
            name = f"crop_{i}.png"
            crop.save(folder / name, format="PNG")
            files.append(name)
            if i < len(ocr_crops) and ocr_crops[i] is not None:
                ocr_img = ocr_crops[i]
                mode = ocr_img.mode
                ocr_name = f"crop_{i}_ocr_{mode.lower()}.png"
                ocr_img.save(folder / ocr_name, format="PNG")
                files.append(ocr_name)

        # ---- screen / layout info -------------------------------------------
        width, height = image.size
        info_doc: dict[str, Any] = {
            "schema": CAPTURE_SCHEMA,
            "captured_at": _iso(ts),
            "captured_at_unix": round(ts, 3),
            "pid": pid,
            "image_size": [int(width), int(height)],
            "ui_scale": getattr(layout, "ui_scale", None),
            "ui_scale_source": getattr(layout, "ui_scale_source", None),
            "layout": layout.as_dict() if layout is not None and hasattr(layout, "as_dict") else None,
            "detection": (
                detections.as_dict()
                if detections is not None and hasattr(detections, "as_dict")
                else detections
            ),
        }
        if info:
            for k, v in info.items():
                if k not in info_doc:
                    info_doc[k] = v
        _write_json(folder / "info.json", info_doc)
        files.append("info.json")

        diag_doc: dict[str, Any] = {
            "schema": CAPTURE_SCHEMA,
            "captured_at": info_doc["captured_at"],
            "ocr": dict(diag) if diag is not None else {},
        }
        _write_json(folder / "diag.json", diag_doc)
        files.append("diag.json")

        cards: list[dict[str, Any]] = []
        for c in (diag or {}).get("cards", []) or []:
            try:
                cards.append({
                    "index": c.get("index"),
                    "status": c.get("status"),
                    "raw_text": c.get("raw_text", ""),
                    "ru_name": c.get("ru_name", ""),
                    "item_id": c.get("item_id"),
                    "score": c.get("score"),
                    "margin": c.get("margin"),
                    "chosen_variant": c.get("chosen_variant"),
                    "crop": c.get("crop"),
                    "attempts": [
                        {
                            "variant": a.get("variant"),
                            "text": a.get("text", ""),
                            "score": a.get("score"),
                            "margin": a.get("margin"),
                            "status": a.get("status"),
                        }
                        for a in (c.get("attempts") or [])
                    ],
                })
            except Exception:  # noqa: BLE001 - summary is best-effort
                continue
        _write_json(folder / "cards.json", {"schema": CAPTURE_SCHEMA, "cards": cards})
        files.append("cards.json")

        # ---- latest pointer --------------------------------------------------
        (root / "latest.txt").write_text(folder.name + "\n", encoding="utf-8")
        _write_json(root / "latest.json", {
            "folder": folder.name,
            "path": str(folder),
            "captured_at": info_doc["captured_at"],
            "captured_at_unix": info_doc["captured_at_unix"],
            "image_size": info_doc["image_size"],
        })
        result.ok = True
        result.files = files
        return result
    except Exception as exc:  # noqa: BLE001 - capture must never break recognition
        result.ok = False
        result.error = f"{type(exc).__name__}: {exc}"
        return result
