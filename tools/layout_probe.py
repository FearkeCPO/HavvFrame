#!/usr/bin/env python
"""layout_probe — inspect a reward screenshot: size, layout, card count, OCR text.

Calibration helper for HavvFrame v0.1.1 (1080p / 4K / 16:10 / 21:9 / UI scale /
1–4 cards).  It never touches the game, the network or the live HUD.

Examples::

    .venv\\Scripts\\python.exe tools\\layout_probe.py assets\\fixtures\\reward_live_R2.jpg
    .venv\\Scripts\\python.exe tools\\layout_probe.py --capture-dir D:\\caps --last
    .venv\\Scripts\\python.exe tools\\layout_probe.py D:\\caps\\ready_123456_789\\full.png --no-ocr
    .venv\\Scripts\\python.exe tools\\layout_probe.py shot.png --ui-scale 1.25 --match --json

Without ``--capture-dir`` the env ``HAVVFRAME_CAPTURE_DIR`` is used when no
images are given.  Capture folders are ``ready_*/full.png|full.jpg`` created by
HavvFrame's debug capture (``RewardRecognizer.recognize``).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from PIL import Image  # noqa: E402

from havvframe.vision.capture import ENV_CAPTURE_DIR  # noqa: E402
from havvframe.vision.layout_detect import detect_cards  # noqa: E402
from havvframe.vision.screen import ScreenLayout  # noqa: E402
from havvframe.vision.ui_scale import read_ui_scale, resolve_ui_scale  # noqa: E402

FULL_NAMES = ("full.png", "full.jpg", "full.jpeg")


def _reconfigure_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass


def _latest_capture(root: Path) -> Optional[Path]:
    latest_txt = root / "latest.txt"
    if latest_txt.is_file():
        try:
            name = latest_txt.read_text(encoding="utf-8", errors="ignore").strip().splitlines()[0].strip()
        except (OSError, IndexError):
            name = ""
        if name:
            for cand in (root / name, root / name / "full.png", root / name / "full.jpg"):
                if cand.is_file():
                    return cand
    folders = sorted(root.glob("ready_*"), key=lambda p: p.name)
    for folder in reversed(folders):
        if folder.is_dir():
            for full in FULL_NAMES:
                if (folder / full).is_file():
                    return folder / full
    return None


def discover_images(
    paths: Sequence[str],
    *,
    capture_dir: Optional[str] = None,
    latest: bool = False,
    list_captures: bool = False,
) -> list[Path]:
    """Resolve CLI arguments → list of image paths (files, dirs, capture roots)."""
    out: list[Path] = []
    if list_captures:
        root = Path(capture_dir or os.environ.get(ENV_CAPTURE_DIR) or "").expanduser()
        if str(root) and root.is_dir():
            for folder in sorted(root.glob("ready_*")):
                if folder.is_dir():
                    info = folder / "info.json"
                    detail = ""
                    if info.is_file():
                        try:
                            doc = json.loads(info.read_text(encoding="utf-8"))
                            detail = (
                                f"  {doc.get('image_size')} ui={doc.get('ui_scale')} "
                                f"cards={(doc.get('layout') or {}).get('card_count')}"
                            )
                        except (OSError, ValueError):
                            detail = ""
                    print(f"{folder.name}{detail}")
        else:
            print(f"capture dir not found: {root}")
        return []

    for raw in paths:
        p = Path(raw).expanduser()
        if p.is_dir():
            full = next((p / n for n in FULL_NAMES if (p / n).is_file()), None)
            if full is not None:
                out.append(full)
                continue
            cand = _latest_capture(p) if latest else None
            if cand is not None:
                out.append(cand)
                continue
            for folder in sorted(p.glob("ready_*")):
                if folder.is_dir():
                    for n in FULL_NAMES:
                        if (folder / n).is_file():
                            out.append(folder / n)
                            break
        elif p.is_file():
            out.append(p)
        else:
            print(f"warning: not found: {p}", file=sys.stderr)

    if not out:
        root_raw = capture_dir or os.environ.get(ENV_CAPTURE_DIR)
        if root_raw:
            root = Path(root_raw).expanduser()
            if root.is_dir():
                if latest:
                    cand = _latest_capture(root)
                    if cand is not None:
                        out.append(cand)
                else:
                    for folder in sorted(root.glob("ready_*")):
                        if folder.is_dir():
                            for n in FULL_NAMES:
                                if (folder / n).is_file():
                                    out.append(folder / n)
                                    break
    return out


def probe_image(
    path: Any,
    *,
    ui_scale: Optional[float] = None,
    card_count: Optional[int] = None,
    detect: bool = True,
    ocr: bool = True,
    match: bool = False,
    ocr_engine: Any = None,
    matcher: Any = None,
) -> dict[str, Any]:
    """Analyze one image; returns a JSON-friendly dict (used by the CLI/tests)."""
    img = Image.open(path)
    img.load()
    img = img.convert("RGB")
    w, h = img.size
    # When probing a debug capture, its info.json carries the UI scale the app
    # saw on that machine — use it as the primary hint (we may be probing on a
    # different PC whose EE.cfg says something else).
    ui_scale_hint: Optional[float] = None
    if ui_scale is None:
        try:
            info_path = Path(path).parent / "info.json"
            if info_path.is_file():
                doc = json.loads(info_path.read_text(encoding="utf-8"))
                raw_hint = doc.get("ui_scale")
                if isinstance(raw_hint, (int, float)) and not isinstance(raw_hint, bool):
                    ui_scale_hint = float(raw_hint)
        except (OSError, ValueError, TypeError):
            ui_scale_hint = None
    effective_ui = ui_scale if ui_scale is not None else ui_scale_hint
    info = resolve_ui_scale(effective_ui) if effective_ui is not None else read_ui_scale()
    base = ScreenLayout.for_size(w, h, ui_scale_info=info)
    layout = base
    detection = None
    forced = None if card_count is None else int(card_count)
    if detect and base.aspect != "other":
        detection = detect_cards(img, ui_scale=info.scale, card_count=forced)
        if detection.ok and detection.layout is not None:
            layout = detection.layout
            if abs(layout.ui_scale - info.scale) < 1e-9:
                # Keep the config/env source label when detection agrees with it.
                layout = replace(layout, ui_scale_source=info.source)
                detection = replace(detection, layout=layout)
        elif forced is not None and base.supported:
            layout = ScreenLayout.for_size(w, h, ui_scale_info=info, card_count=forced)
    elif forced is not None and base.supported:
        layout = ScreenLayout.for_size(w, h, ui_scale_info=info, card_count=forced)

    result: dict[str, Any] = {
        "image": str(path),
        "size": [w, h],
        "aspect": layout.aspect,
        "ui_scale": layout.ui_scale,
        "ui_scale_source": layout.ui_scale_source,
        "ui_scale_hint": ui_scale_hint,
        "ui_scale_env": os.environ.get("HAVVFRAME_UI_SCALE", ""),
        "ui_scale_info": info.as_dict(),
        "supported": layout.supported,
        "warning": layout.warning,
        "card_count": len(layout.columns) if layout.supported else 0,
        "columns": [list(c) for c in layout.columns],
        "plates": [list(layout.plate_rect(i)) for i in range(len(layout.columns))],
        "plate_top": layout.plate_top,
        "scale": round(layout.scale, 5),
        "layout": layout.as_dict(),
        "detection": detection.as_dict() if detection is not None else None,
        "cards": [],
    }

    if ocr and layout.supported:
        own_engine = ocr_engine is None
        if own_engine:
            from havvframe.vision.ocr import WindowsOcr

            ocr_engine = WindowsOcr()
        own_comp = None
        if match and matcher is None:
            try:
                from havvframe.vision.fallback import create_components

                own_comp = create_components("auto")
                matcher = own_comp.matcher
            except Exception as exc:  # noqa: BLE001
                result["match_error"] = f"{type(exc).__name__}: {exc}"
        try:
            for i in range(len(layout.columns)):
                crop = img.crop(layout.crop_box(i))
                card: dict[str, Any] = {"index": i, "crop": list(layout.crop_box(i))}
                try:
                    res = ocr_engine.recognize(crop, "mask")
                    text = res.text
                    lines = list(res.lines)
                    if not text.strip():
                        res = ocr_engine.recognize(crop, "mask3")
                        text, lines = res.text, list(res.lines)
                    card.update(text=text, lines=lines, elapsed_ms=round(res.elapsed_ms, 1))
                except Exception as exc:  # noqa: BLE001
                    card["error"] = f"{type(exc).__name__}: {exc}"
                if match and matcher is not None and card.get("text"):
                    try:
                        mres = matcher.match(card["text"])
                        item = getattr(mres, "item", None) or {}
                        card["match"] = {
                            "status": getattr(mres, "status", ""),
                            "score": round(float(getattr(mres, "score", 0.0) or 0.0), 2),
                            "margin": round(float(getattr(mres, "margin", 0.0) or 0.0), 2),
                            "ru_name": item.get("ru_name", "") if isinstance(item, dict) else "",
                            "item_id": item.get("id", "") if isinstance(item, dict) else "",
                        }
                    except Exception as exc:  # noqa: BLE001
                        card["match_error"] = f"{type(exc).__name__}: {exc}"
                result["cards"].append(card)
        finally:
            if own_engine:
                try:
                    ocr_engine.close()
                except Exception:  # noqa: BLE001
                    pass
            if own_comp is not None:
                try:
                    own_comp.close()
                except Exception:  # noqa: BLE001
                    pass
    return result


def _fmt_columns(cols: Iterable[Sequence[int]]) -> str:
    return " ".join(f"({c[0]},{c[1]},{c[2]},{c[3]})" for c in cols)


def print_report(r: dict[str, Any]) -> None:
    print(f"== {r['image']}")
    print(
        f"size: {r['size'][0]}x{r['size'][1]}  aspect: {r['aspect']}  "
        f"ui_scale: {r['ui_scale']:.2f} ({r['ui_scale_source']})  "
        f"supported: {'yes' if r['supported'] else 'NO'}"
    )
    if r["warning"]:
        print(f"warning: {r['warning']}")
    det = r.get("detection") or {}
    if det:
        state = "ok" if det.get("ok") else "not detected"
        print(
            f"detection: {state}; cards={det.get('card_count')} ui={det.get('ui_scale')} "
            f"confidence={det.get('confidence')} recall={det.get('recall')} "
            f"max_dev={det.get('max_deviation')} masses={det.get('slot_masses')}"
        )
        print(f"  reason: {det.get('reason')}")
    print(f"cards: {r['card_count']}  columns: {_fmt_columns(r['columns'])}")
    print(f"plates: {_fmt_columns(r['plates'])}  plate_top={r['plate_top']}")
    for c in r.get("cards", []):
        line = f"  [{c['index']}] text={c.get('text', '')!r}"
        if c.get("error"):
            line += f"  ERROR: {c['error']}"
        m = c.get("match")
        if m:
            line += f"  -> {m.get('status')} {m.get('ru_name')!r} score={m.get('score')} margin={m.get('margin')}"
        print(line)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="layout_probe.py",
        description=(
            "Inspect reward screenshots: size, UI scale, layout/card count, OCR text. "
            "HavvFrame v0.1.1 calibration helper (no game/HUD/network access)."
        ),
    )
    p.add_argument("images", nargs="*", help="screenshot files or capture folders (ready_* / capture root)")
    p.add_argument("--capture-dir", default=None, help="capture root (default: env HAVVFRAME_CAPTURE_DIR)")
    p.add_argument("--last", action="store_true", help="only the latest capture (latest.txt / last ready_*)")
    p.add_argument("--list", action="store_true", help="list captures in the capture dir and exit")
    p.add_argument("--ui-scale", type=float, default=None, help="override UI scale (e.g. 1.25); default: env/EE.cfg")
    p.add_argument("--card-count", type=int, default=None, choices=[1, 2, 3, 4], help="force a card count")
    p.add_argument("--no-detect", action="store_true", help="disable auto-detection (use the model 4-card layout)")
    p.add_argument("--no-ocr", action="store_true", help="skip Windows OCR (layout only)")
    p.add_argument("--match", action="store_true", help="also fuzzy-match OCR text against the bundled catalog")
    p.add_argument("--json", action="store_true", help="print JSON instead of a text report")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    _reconfigure_stdout()
    args = build_parser().parse_args(argv)
    images = discover_images(
        args.images, capture_dir=args.capture_dir, latest=args.last, list_captures=args.list,
    )
    if args.list:
        return 0
    if not images:
        print(
            "no images: pass a screenshot path or set HAVVFRAME_CAPTURE_DIR / --capture-dir "
            "(use --list to see captures)",
            file=sys.stderr,
        )
        return 2
    results = []
    rc = 0
    for path in images:
        try:
            r = probe_image(
                path,
                ui_scale=args.ui_scale,
                card_count=args.card_count,
                detect=not args.no_detect,
                ocr=not args.no_ocr,
                match=args.match,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"error: {path}: {type(exc).__name__}: {exc}", file=sys.stderr)
            rc = 1
            continue
        results.append(r)
        if not args.json:
            print_report(r)
    if args.json:
        print(json.dumps(results if len(results) != 1 else results[0], ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
