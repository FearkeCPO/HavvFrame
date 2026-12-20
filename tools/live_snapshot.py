#!/usr/bin/env python
"""Dev helper for the live acceptance run: full-screen snapshots around reward screens.

Watches EE.log (the same safe source HavvFrame uses) from EOF and saves a JPEG:
  * ~1.7 s after "Got rewards" (HUD should be on screen with prices),
  * ~1.5 s after the reward screen closes (HUD should be gone).
Nothing is sent anywhere; images stay in the output folder.

Usage:
    .venv\\Scripts\\python.exe tools\\live_snapshot.py --out live --seconds 900
"""
from __future__ import annotations

import argparse
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in __import__("sys").path:
    __import__("sys").path.insert(0, str(ROOT / "src"))

from havvframe.core import paths  # noqa: E402
from havvframe.game.ee_log import EELogEvent, EELogWatcher  # noqa: E402
from havvframe.game.debug_output import DebugOutputWatcher  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "live"))
    ap.add_argument("--seconds", type=float, default=900.0)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    log_file = out / "snapshots.log"
    lock = threading.Lock()

    def log(msg: str) -> None:
        line = f"{datetime.now().strftime('%H:%M:%S')} {msg}"
        with lock:
            print(line, flush=True)
            with log_file.open("a", encoding="utf-8") as f:
                f.write(line + "\n")

    def grab(tag: str) -> None:
        try:
            from PIL import ImageGrab

            img = ImageGrab.grab(all_screens=False)
            name = f"{tag}_{datetime.now().strftime('%H%M%S')}.jpg"
            path = out / name
            img.save(path, "JPEG", quality=88)
            log(f"snapshot {name} ({img.width}x{img.height})")
        except Exception as exc:  # noqa: BLE001
            log(f"snapshot failed ({tag}): {type(exc).__name__}: {exc}")

    def on_event(ev: EELogEvent) -> None:
        if ev.kind == "open":
            log("EE: screen open")
        elif ev.kind == "ready":
            log("EE: Got rewards")
            threading.Timer(1.7, grab, args=("ready",)).start()
            threading.Timer(3.2, grab, args=("ready_late",)).start()
        elif ev.kind == "close":
            log("EE: screen close")
            threading.Timer(1.0, grab, args=("after_close",)).start()
        elif ev.kind == "relic_uid":
            log(f"EE: relic_uid {ev.uid}")

    dbwin = DebugOutputWatcher(on_event)
    file_watcher = None
    if dbwin.start():
        log(f"DBWIN listener active (zero-delay); snapshots -> {out}")
    else:
        log(f"DBWIN unavailable ({dbwin.last_error}); falling back to EE.log file watcher")
        file_watcher = EELogWatcher(paths.ee_log_path(), on_event, start_at_end=True)
        file_watcher.start()
        log(f"watching EE.log from EOF; snapshots -> {out}")
    deadline = time.time() + args.seconds
    try:
        while time.time() < deadline:
            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    if file_watcher is not None:
        file_watcher.stop()
    dbwin.stop()
    log("snapshot watcher stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
