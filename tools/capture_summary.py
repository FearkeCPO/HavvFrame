"""Summarise a HAVVFRAME_CAPTURE_DIR: one line per captured reward screen.

Usage (from the repo root)::

    .venv\\Scripts\\python.exe tools\\capture_summary.py live\\captures_011
    .venv\\Scripts\\python.exe tools\\capture_summary.py --json

The capture folders are written by ``RewardRecognizer`` when the env var
``HAVVFRAME_CAPTURE_DIR`` is set (see docs/PUBLISHING.md and docs/dev/compat_011.md).
This helper only reads ``info.json`` / ``cards.json`` — it does not run OCR.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional


def _load(path: Path) -> Optional[dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _latest_dir(root: Path) -> Optional[Path]:
    """Latest capture folder: latest.txt -> newest ready_* by name."""
    try:
        name = (root / "latest.txt").read_text(encoding="utf-8").strip()
        if name and (root / name).is_dir():
            return root / name
    except OSError:
        pass
    dirs = sorted(p for p in root.glob("ready_*") if p.is_dir())
    return dirs[-1] if dirs else None


def summarize_capture(folder: Path) -> dict[str, Any]:
    info = _load(folder / "info.json") or {}
    cards_doc = _load(folder / "cards.json") or {}
    cards = cards_doc.get("cards") or []
    layout = info.get("layout") or {}
    det = info.get("detection") or {}
    size = info.get("image_size")
    if not size and layout:
        size = [layout.get("width"), layout.get("height")]
    if isinstance(size, tuple):
        size = list(size)
    ok = sum(1 for c in cards if c.get("status") == "ok")
    names = [c.get("ru_name") or c.get("raw_text") or "?" for c in cards]
    flags: list[str] = []
    if not info:
        flags.append("no info.json")
    if not cards:
        flags.append("no cards.json")
    if info and not det.get("ok"):
        flags.append("detect !ok")
    if layout and not layout.get("supported", True):
        flags.append("layout unsupported")
    if cards and ok < len(cards):
        flags.append(f"OCR {ok}/{len(cards)}")
    if cards and info and len(cards) != int(layout.get("card_count") or len(cards)):
        flags.append("card_count mismatch")
    if info.get("ui_scale_source") in ("default", "invalid") and float(info.get("ui_scale", 1.0)) != 1.0:
        flags.append("ui_scale?")
    return {
        "folder": folder.name,
        "size": list(size) if size and size[0] else None,
        "ui_scale": info.get("ui_scale"),
        "ui_scale_source": info.get("ui_scale_source"),
        "card_count": len(cards) or layout.get("card_count"),
        "detected": det.get("card_count"),
        "detect_ok": det.get("ok"),
        "confidence": det.get("confidence"),
        "recall": det.get("recall"),
        "ocr_ok": ok,
        "names": names,
        "flags": flags,
        "captured_at": info.get("captured_at") or folder.name,
        "aspect": info.get("aspect"),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Summarise HavvFrame capture folders")
    parser.add_argument("directory", nargs="?", default=os.environ.get("HAVVFRAME_CAPTURE_DIR") or "live/captures_011")
    parser.add_argument("--last", action="store_true", help="only the latest capture")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    root = Path(args.directory)
    if not root.is_dir():
        print(f"capture dir not found: {root}", file=sys.stderr)
        return 2
    folders = [p for p in sorted(root.glob("ready_*")) if p.is_dir()]
    if args.last:
        last = _latest_dir(root)
        folders = [last] if last else []
    if not folders:
        print(f"no ready_* captures in {root}")
        return 0

    rows = [summarize_capture(f) for f in folders]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    print(f"capture dir: {root}   ({len(rows)} capture(s))")
    print(f"{'folder':<24} {'size':<10} {'ui':<10} {'detect':<18} {'OCR':<7} names / flags")
    print("-" * 110)
    for r in rows:
        size = f"{r['size'][0]}x{r['size'][1]}" if r["size"] else "?"
        ui = f"{r['ui_scale']:.2f}" if isinstance(r["ui_scale"], (int, float)) else "?"
        src = (r["ui_scale_source"] or "")[:4]
        conf = r["confidence"]
        detect = f"{'ok' if r['detect_ok'] else 'FAIL'} n={r['detected']}"
        if isinstance(conf, (int, float)):
            detect += f" c={conf:.2f}"
        ocr = f"{r['ocr_ok']}/{r['card_count']}"
        names = "; ".join(str(n) for n in r["names"])
        flags = ("  [" + ", ".join(r["flags"]) + "]") if r["flags"] else ""
        print(f"{r['folder']:<24} {size:<10} {ui + ' ' + src:<10} {detect:<18} {ocr:<7} {names}{flags}")
    issues = [r for r in rows if r["flags"]]
    print("-" * 110)
    if issues:
        print(f"needs attention: {len(issues)}/{len(rows)}")
        for r in issues:
            print(f"  - {r['folder']}: {', '.join(r['flags'])}")
    else:
        print("all captures: detection ok, all cards recognised, layout supported")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
