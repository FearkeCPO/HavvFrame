#!/usr/bin/env python
"""HavvFrame demo stand — reward screenshot → OCR → matcher → prices/marks → HUD.

No game and no proxy are needed: the fixture screenshot is the input and the
overlay is drawn locally.  The live mitmproxy on port 8080 is never touched; only
public Warframe.Market ``/v2/orders/item/{slug}/top`` requests are made (and only
when ``--no-network`` is NOT given).

Examples::

    # full HUD run over the desktop for 15 s, real Market prices (default image)
    .venv\\Scripts\\python.exe tools\\demo_hud.py --seconds 15

    # offline, deterministic, no desktop window: OCR + matching + demo prices, exit
    .venv\\Scripts\\python.exe tools\\demo_hud.py --no-network --no-hud

    # render the HUD composite over the fixture screenshot (docs/acceptance image)
    .venv\\Scripts\\python.exe tools\\demo_hud.py --no-network --seconds 0 \\
        --screenshot docs/dev/hud_demo.png

    # short real-desktop self-test: ex-styles, focus never stolen, click-through,
    # pixels actually painted (passive: no mouse/keyboard input is synthesized)
    .venv\\Scripts\\python.exe tools\\demo_hud.py --no-network --selftest

Offline prices (``--no-network``) are *illustrative* and labelled "демо-цена" on
the plates; use the default (network) mode for real cheapest-online platinum.
"""
from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
import zlib
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _safe_stdio() -> None:
    """Never crash on a cp1251/cp866 console: replace unencodable characters.

    The real encoding of the console is kept (Russian prints fine in cp1251);
    only characters outside the code page are replaced instead of raising
    ``UnicodeEncodeError``.  Called before argparse so ``--help`` is safe too.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:  # noqa: BLE001 - detached / replaced streams
            pass


_safe_stdio()

from PIL import Image  # noqa: E402

from havvframe.core.models import ItemMarks, PriceQuote, RewardCard  # noqa: E402
from havvframe.overlay.hud import (  # noqa: E402
    DEFAULT_CAPTION,
    HudOverlay,
    card_ducats,
    card_ducats_text,
    price_parts,
)
from havvframe.vision.fallback import create_components  # noqa: E402
from havvframe.vision.items import item_get  # noqa: E402
from havvframe.vision.reward_parser import RewardRecognizer  # noqa: E402
from havvframe.vision.screen import ScreenLayout  # noqa: E402

FIXTURES = ROOT / "assets" / "fixtures"
INVENTORY_FIXTURE = FIXTURES / "inventory_real_snapshot.json"
DEFAULT_IMAGE = FIXTURES / "reward_user_0324.png"
FIXTURE_ALIASES = {
    "u": FIXTURES / "reward_user_0324.png",
    "user": FIXTURES / "reward_user_0324.png",
    "r1": FIXTURES / "reward_live_R1.jpg",
    "r2": FIXTURES / "reward_live_R2.jpg",
}
DEMO_CAPTION = "HavvFrame · демо-стенд"


# --------------------------------------------------------------------------- helpers
def _item_for_card(card: RewardCard, comp: Any) -> Optional[dict[str, Any]]:
    if card.item_id:
        get_item = getattr(comp.catalog, "get_item", None)
        if callable(get_item):
            try:
                it = get_item(card.item_id)
            except Exception:  # noqa: BLE001
                it = None
            if it:
                return dict(it) if isinstance(it, dict) else it
    for c in card.candidates or []:
        sub = item_get(c, "item")
        base = sub if sub is not None else c
        cid = item_get(base, "id", "item_id")
        cslug = item_get(base, "slug")
        if (cid and cid == card.item_id) or (cslug and cslug == card.slug):
            return base if isinstance(base, dict) else dict(base)
    return None


def demo_quote(card: RewardCard) -> PriceQuote:
    """Deterministic illustrative platinum quote for offline runs (labelled 'демо-цена')."""
    now = int(time.time())
    item_id = card.item_id or ""
    if not card.slug:
        return PriceQuote(item_id=item_id, available=False, fetched_at=now, error="no market slug")
    seed = zlib.crc32((card.slug or card.ru_name).encode("utf-8"))
    platinum = 8 + seed % 47
    return PriceQuote(
        item_id=item_id, available=True, platinum=platinum, per_trade=1,
        unit_price=float(platinum), seller_status="online", quantity=1 + seed % 5,
        fetched_at=now, stale=False, error="demo",
    )


def demo_marks(card: RewardCard) -> Optional[ItemMarks]:
    """Illustrative inventory marks (only used with ``--marks demo`` or as fallback)."""
    if card.status != "ok":
        return None
    idx = int(card.index)
    base = (card.ru_name or "предмет").replace(" (Чертеж)", "").split(":")[0].strip()
    if idx == 0:
        return ItemMarks(
            owned=True, owned_count=1, owned_label="Уже есть: 1 шт. (чертёж)",
            summary_lines=["Уже есть: 1 шт. (чертёж)"],
        )
    if idx == 1:
        return ItemMarks(
            in_foundry=True, foundry_label="В кузнице",
            summary_lines=["В кузнице"],
        )
    if idx == 2:
        label = f"Не хватает 3 из 4: {base}"
        return ItemMarks(
            set_name=base, set_have=1, set_total=4, set_complete=False,
            set_label=label, summary_lines=[label],
        )
    return ItemMarks(
        mastered=True, mastery_label="Освоено (30/30)",
        summary_lines=["Освоено (30/30)"],
    )


def real_marks(cards: list[RewardCard], comp: Any) -> dict[int, ItemMarks]:
    """Compute marks from the real inventory fixture (normalizer + marks, no PII printed)."""
    from havvframe.inventory.marks import compute_marks
    from havvframe.inventory.normalizer import normalize_payload

    raw = json.loads(INVENTORY_FIXTURE.read_text(encoding="utf-8"))
    snap, _ = normalize_payload(raw, "demo", catalog=comp.catalog)
    out: dict[int, ItemMarks] = {}
    for card in cards:
        item = _item_for_card(card, comp)
        if item is not None and card.status == "ok":
            out[int(card.index)] = compute_marks(item, snap, comp.catalog)
    return out


def compute_marks_for(
    cards: list[RewardCard], comp: Any, mode: str
) -> tuple[dict[int, ItemMarks], str]:
    """Return (marks by card index, description of the marks source)."""
    if mode == "none" or not cards:
        return {}, "none"
    if mode in ("auto", "real") and INVENTORY_FIXTURE.exists():
        try:
            marks = real_marks(cards, comp)
            return marks, "real inventory fixture"
        except Exception as exc:  # noqa: BLE001 - inventory modules may still be in flux
            if mode == "real":
                raise
            note = f"real marks unavailable ({type(exc).__name__}: {exc})"
            return (
                {int(c.index): m for c in cards if (m := demo_marks(c)) is not None},
                f"demo (illustrative); {note}",
            )
    return (
        {int(c.index): m for c in cards if (m := demo_marks(c)) is not None},
        "demo (illustrative)",
    )


def fetch_quotes(cards: list[RewardCard], comp: Any, *, no_network: bool) -> dict[int, PriceQuote]:
    """Fetch/construct quotes synchronously (used by --seconds 0 / --no-hud / selftest)."""
    out: dict[int, PriceQuote] = {}
    if no_network:
        for card in cards:
            if card.status == "ok":
                out[int(card.index)] = demo_quote(card)
        return out
    try:
        from havvframe.market.client import MarketClient
    except Exception as exc:  # noqa: BLE001
        for card in cards:
            if card.status == "ok":
                out[int(card.index)] = PriceQuote(
                    item_id=card.item_id or "", available=False, fetched_at=int(time.time()),
                    error=f"MarketClient unavailable: {type(exc).__name__}",
                )
        return out
    client = MarketClient(
        db=None, catalog=comp.catalog, crossplay=False, ttl=45, rate_limit_rps=3.0,
        timeout=8.0, max_retries=1,
    )
    try:
        for card in cards:
            if card.status != "ok":
                continue
            item = _item_for_card(card, comp)
            if item is None:
                out[int(card.index)] = PriceQuote(
                    item_id=card.item_id or "", available=False, fetched_at=int(time.time()),
                    error="item not in catalog",
                )
                continue
            out[int(card.index)] = client.get_quote(item, force=True)
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    return out


def apply_quotes(cards: list[RewardCard], quotes: dict[int, PriceQuote]) -> list[RewardCard]:
    return [replace(c, quote=quotes[int(c.index)]) if int(c.index) in quotes else c for c in cards]


def apply_marks(cards: list[RewardCard], marks: dict[int, ItemMarks]) -> list[RewardCard]:
    return [replace(c, marks=marks[int(c.index)]) if int(c.index) in marks else c for c in cards]


# --------------------------------------------------------------------------- summary
def card_summary(card: RewardCard, comp: Any) -> dict[str, Any]:
    big, suffix, tail, kind = price_parts(card)
    q = card.quote
    return {
        "index": card.index,
        "raw_text": card.raw_text,
        "status": card.status,
        "item_id": card.item_id,
        "slug": card.slug,
        "ru_name": card.ru_name,
        "score": card.score,
        "margin": card.margin,
        "is_local_player": card.is_local_player,
        "ducats": card_ducats(card, comp.catalog),
        "price": {"kind": kind, "text": " ".join(x for x in (big, suffix, tail) if x)},
        "quote": None if q is None else {
            "available": q.available, "platinum": q.platinum, "per_trade": q.per_trade,
            "per_trade_unit_price": q.unit_price, "seller_status": q.seller_status,
            "quantity": q.quantity, "stale": q.stale, "error": q.error,
        },
        "marks": [] if card.marks is None else list(card.marks.summary_lines),
        "candidates": [c.get("ru_name") for c in card.candidates if c.get("ru_name")][:3],
    }


def print_report(
    cards: list[RewardCard],
    comp: Any,
    *,
    image: Path,
    backend: str,
    notes: list[str],
    recognition_ms: float,
    marks_source: str,
    prices_note: str,
) -> None:
    try:
        from PIL import Image as _Image

        img_w, img_h = _Image.open(image).size
    except Exception:  # noqa: BLE001
        img_w, img_h = 2560, 1440
    layout = ScreenLayout.for_size(int(img_w), int(img_h))
    n_ok = sum(1 for c in cards if c.status == "ok")
    print(f"HavvFrame demo HUD · backend={backend} · {image.name} · {layout.width}x{layout.height}")
    for note in notes:
        print(f"  note: {note}")
    print(f"OCR+match: {n_ok}/{len(cards)} ok in {recognition_ms:.0f} ms · marks: {marks_source} · prices: {prices_note}")
    print(f"{'#':>2}  {'status':<9} {'score':>6} {'margin':>6}  {'price':<26} {'duc':>4}  name / raw OCR")
    for c in cards:
        big, suffix, tail, kind = price_parts(c)
        price_txt = " ".join(x for x in (big, suffix, tail) if x) or "—"
        duc = card_ducats(c, comp.catalog)
        duc_txt = "—" if duc is None else str(duc)
        name = c.ru_name or c.raw_text or "—"
        tag = " [ВЫ]" if c.is_local_player else ""
        print(f"{c.index:>2}  {c.status:<9} {c.score:>6.1f} {c.margin:>6.1f}  {price_txt:<26} {duc_txt:>4}  {name}{tag}")
        marks = [] if c.marks is None else list(c.marks.summary_lines)
        for line in marks:
            print(f"      · {line}")
        if c.status != "ok" and c.raw_text:
            print(f"      raw: {c.raw_text!r} candidates: {[x.get('ru_name') for x in c.candidates[:3]]}")


# --------------------------------------------------------------------------- Qt plumbing
def _make_app() -> Any:
    from PySide6.QtWidgets import QApplication

    from havvframe.overlay.hud import ensure_dpi_awareness

    ensure_dpi_awareness()
    app = QApplication.instance()
    if app is None:
        app = QApplication(["havvframe-demo"])
    return app


def _caption(args: argparse.Namespace) -> str:
    if args.caption:
        return args.caption
    if args.no_prices:
        return f"{DEMO_CAPTION} · цены не запрашивались"
    if args.no_network:
        return f"{DEMO_CAPTION} · офлайн-демо-цены (условные)"
    return f"{DEMO_CAPTION} · цены Warframe.Market · мин. online"


def _ducats_map(cards: list[RewardCard], comp: Any) -> dict[int, Optional[int]]:
    return {int(c.index): card_ducats(c, comp.catalog) for c in cards}


class _UnderlayWindow:
    """Full-screen fixture screenshot behind the HUD (``--underlay``)."""

    def __init__(self, image: Image.Image) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication, QPainter, QPixmap
        from PySide6.QtWidgets import QWidget

        from havvframe.overlay.hud import apply_overlay_exstyle

        outer = self

        class _W(QWidget):
            def __init__(self) -> None:
                super().__init__(None)
                self.setWindowFlags(
                    Qt.WindowType.FramelessWindowHint
                    | Qt.WindowType.WindowStaysOnTopHint
                    | Qt.WindowType.Tool
                    | Qt.WindowType.WindowDoesNotAcceptFocus
                )
                self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
                self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
                self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                scr = QGuiApplication.primaryScreen()
                if scr is not None:
                    self.setGeometry(scr.geometry())
                import io

                buf = io.BytesIO()
                image.convert("RGB").save(buf, format="PNG")
                self._pix = QPixmap()
                self._pix.loadFromData(buf.getvalue(), "PNG")
                self._hwnd = 0

            def showEvent(self, ev: Any) -> None:  # noqa: N802
                super().showEvent(ev)
                self._hwnd = int(self.winId())
                try:
                    apply_overlay_exstyle(self._hwnd)
                except Exception:  # noqa: BLE001
                    pass

            def paintEvent(self, ev: Any) -> None:  # noqa: N802
                p = QPainter(self)
                try:
                    if not self._pix.isNull():
                        scaled = self._pix.scaled(
                            self.width(), self.height(),
                            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                        p.drawPixmap(
                            (self.width() - scaled.width()) // 2,
                            (self.height() - scaled.height()) // 2,
                            scaled,
                        )
                finally:
                    p.end()

            def closeEvent(self, ev: Any) -> None:  # noqa: N802
                outer.window = None
                super().closeEvent(ev)

        self.window = _W()

    def show(self) -> None:
        self.window.show()

    def close(self) -> None:
        if self.window is not None:
            self.window.close()
            self.window = None


def save_composite(path: Path, cards: list[RewardCard], comp: Any, image: Image.Image, caption: str) -> Path:
    """Render the HUD composite over the fixture (creates a QApplication if needed)."""
    from havvframe.overlay.hud import save_hud_image

    _make_app()  # QPixmap / fonts need a QGuiApplication even for off-screen rendering
    return save_hud_image(
        path, image.width, image.height, cards,
        background=image, caption=caption, ducats=_ducats_map(cards, comp),
    )


# --------------------------------------------------------------------------- GUI run
def run_gui(
    args: argparse.Namespace,
    cards: list[RewardCard],
    comp: Any,
    image: Image.Image,
    *,
    marks_mode: str,
    caption: str,
) -> list[RewardCard]:
    from PySide6.QtCore import QTimer

    app = _make_app()
    overlay = HudOverlay(
        catalog=comp.catalog,
        caption=caption,
        foreground_watch=bool(args.foreground_watch),
    )
    current: list[RewardCard] = list(cards)
    overlay.set_cards(current)

    underlay: Optional[_UnderlayWindow] = None
    if args.underlay:
        underlay = _UnderlayWindow(image)
        underlay.show()
        overlay.raise_()

    events: queue.Queue = queue.Queue()
    state = {"done": False, "screenshot_saved": False, "marks_source": "pending"}

    def worker() -> None:
        try:
            if marks_mode != "none":
                marks, source = compute_marks_for(current, comp, marks_mode)
                state["marks_source"] = source
                q = events  # alias
                time.sleep(0.15 if not args.no_network else 0.35)
                for idx, m in marks.items():
                    q.put(("marks", (idx, m)))
            if args.no_prices:
                events.put(("done", None))
                return
            if args.no_network:
                time.sleep(0.45)
                for c in current:
                    if c.status == "ok":
                        events.put(("quote", (int(c.index), demo_quote(c))))
                events.put(("done", None))
                return
            try:
                from havvframe.market.client import MarketClient
            except Exception as exc:  # noqa: BLE001
                for c in current:
                    if c.status == "ok":
                        events.put(("quote", (int(c.index), PriceQuote(
                            item_id=c.item_id or "", available=False, fetched_at=int(time.time()),
                            error=f"MarketClient unavailable: {type(exc).__name__}",
                        ))))
                events.put(("done", None))
                return
            client = MarketClient(
                db=None, catalog=comp.catalog, crossplay=False, ttl=45,
                rate_limit_rps=3.0, timeout=8.0, max_retries=1,
            )
            try:
                for c in current:
                    if c.status != "ok":
                        continue
                    item = _item_for_card(c, comp)
                    if item is None:
                        events.put(("quote", (int(c.index), PriceQuote(
                            item_id=c.item_id or "", available=False, fetched_at=int(time.time()),
                            error="item not in catalog",
                        ))))
                        continue
                    events.put(("quote", (int(c.index), client.get_quote(item, force=True))))
            finally:
                close = getattr(client, "close", None)
                if callable(close):
                    close()
            events.put(("done", None))
        except Exception as exc:  # noqa: BLE001 - surface worker errors instead of hanging
            events.put(("error", f"{type(exc).__name__}: {exc}"))
            events.put(("done", None))

    thread = threading.Thread(target=worker, name="demo-hud-worker", daemon=True)
    thread.start()

    def take_screenshot() -> None:
        if args.screenshot and not state["screenshot_saved"]:
            try:
                p = save_composite(Path(args.screenshot), current, comp, image, caption)
                state["screenshot_saved"] = True
                print(f"screenshot: {p}")
            except Exception as exc:  # noqa: BLE001
                print(f"[demo] screenshot failed: {type(exc).__name__}: {exc}", file=sys.stderr)

    def drain() -> None:
        nonlocal current
        while True:
            try:
                kind, payload = events.get_nowait()
            except queue.Empty:
                break
            if kind == "marks":
                idx, m = payload
                overlay.update_card(idx, marks=m)
                current = [replace(c, marks=m) if int(c.index) == idx else c for c in current]
            elif kind == "quote":
                idx, q = payload
                overlay.update_card(idx, quote=q)
                current = [replace(c, quote=q) if int(c.index) == idx else c for c in current]
            elif kind == "error":
                print(f"[demo] worker error: {payload}", file=sys.stderr)
            elif kind == "done":
                state["done"] = True

    timer = QTimer()
    timer.setInterval(60)
    timer.timeout.connect(drain)
    timer.start()

    shot_timer = QTimer()
    shot_timer.setSingleShot(True)
    shot_timer.timeout.connect(take_screenshot)
    if args.screenshot:
        delay = args.screenshot_delay if args.screenshot_delay is not None else 2.6
        shot_timer.start(int(max(0.05, min(delay, max(0.1, args.seconds - 0.15))) * 1000))

    def finish() -> None:
        drain()
        take_screenshot()
        overlay.hide_overlay()
        overlay.close()
        if underlay is not None:
            underlay.close()
        app.quit()

    QTimer.singleShot(int(max(0.05, args.seconds) * 1000), finish)
    try:
        app.exec()
    finally:
        timer.stop()
        shot_timer.stop()
        thread.join(timeout=1.0)
        try:
            overlay.close()
        except Exception:  # noqa: BLE001
            pass
        if underlay is not None:
            try:
                underlay.close()
            except Exception:  # noqa: BLE001
                pass
    return current


# --------------------------------------------------------------------------- self-test
def run_selftest(
    args: argparse.Namespace,
    cards: list[RewardCard],
    comp: Any,
    image: Image.Image,
    caption: str,
) -> int:
    """Short passive real-desktop check: HUD shown ~1 s, no input synthesized.

    If the foreground window changes to *something else* while the HUD is shown
    (the user/another process switches windows during the measurement), that is
    external interference, not a focus steal: the attempt is repeated a couple of
    times (``--selftest-retries``).  If the overlay itself becomes the foreground
    window, that is a real failure and is never retried away.
    """
    import numpy as np

    from havvframe.overlay.hud import (
        exstyle_checks,
        foreground_info,
        window_exstyle,
        window_from_point,
    )
    from havvframe.vision.screen import capture_screen

    app = _make_app()
    max_attempts = 1 + max(0, int(getattr(args, "selftest_retries", 2)))
    interference: list[dict[str, Any]] = []
    checks: dict[str, Any] = {}
    attempt = 0
    for attempt in range(1, max_attempts + 1):
        fg_before = foreground_info()
        before = capture_screen()
        overlay = HudOverlay(catalog=comp.catalog, caption=caption, foreground_watch=False)
        overlay.set_cards(cards)
        t0 = time.time()
        while time.time() - t0 < 1.0:
            app.processEvents()
            time.sleep(0.02)
        after = capture_screen()
        overlay_hwnd = overlay.hwnd
        checks = {
            "attempt": attempt,
            "fg_before": fg_before,
            "fg_after": foreground_info(),
            "overlay_hwnd": overlay_hwnd,
            "overlay_exstyle": hex(overlay.exstyle),
            "exstyle_checks": exstyle_checks(window_exstyle(overlay_hwnd)),
            "overlay_visible": overlay.is_visible,
            "paint_events": overlay.paint_count,
        }
        layout = ScreenLayout.for_size(overlay.width(), overlay.height())
        px, py = layout.columns[0][0] + 120, layout.plate_top + 60
        hit = window_from_point(px, py)
        checks["click_point"] = [px, py]
        checks["WindowFromPoint_hwnd"] = hit
        checks["click_through"] = bool(hit != overlay_hwnd)
        a = np.asarray(before, dtype=np.int16)
        b = np.asarray(after, dtype=np.int16)
        diff = 0.0
        painted = False
        if a.shape == b.shape:
            x, y, w, h = layout.plate_rect(0)
            roi = (slice(y, min(y + h, b.shape[0])), slice(x, min(x + w, b.shape[1])))
            diff = float(np.abs(b[roi] - a[roi]).mean())
            painted = diff > 8.0
        checks["plate_roi_mean_abs_diff"] = round(diff, 2)
        checks["overlay_painted_on_screen"] = painted
        fg_after = checks["fg_after"]
        checks["focus_stolen_by_overlay"] = bool(fg_after["hwnd"] == overlay_hwnd)
        external_change = bool(
            fg_after["hwnd"] != fg_before["hwnd"] and fg_after["hwnd"] != overlay_hwnd
        )
        checks["external_focus_change"] = external_change

        overlay.hide_overlay()
        for _ in range(10):
            app.processEvents()
            time.sleep(0.02)
        checks["hidden_after_hide_overlay"] = not overlay.is_visible
        checks["fg_after_hide"] = foreground_info()
        overlay.close()
        app.processEvents()

        if external_change and attempt < max_attempts:
            # The user (or another process) switched windows mid-measurement.
            interference.append({
                "attempt": attempt,
                "fg_before": fg_before.get("name"),
                "fg_after": fg_after.get("name"),
            })
            time.sleep(0.35)
            continue
        break

    checks["interference"] = interference
    checks["attempts"] = attempt
    checks["focus_preserved"] = bool(
        checks["fg_after"]["hwnd"] == checks["fg_before"]["hwnd"]
        and checks["fg_before"]["hwnd"] != 0
        and not checks["focus_stolen_by_overlay"]
    )

    # Live screenshot evidence stays out of docs/ (it shows the user's desktop);
    # the docs image is the deterministic composite over the fixture.
    out_img = Path(args.selftest_image)
    out_img.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.asarray(after, dtype=np.uint8)).save(out_img, "PNG")
    checks["screenshot"] = str(out_img)
    app.quit()

    errors: list[str] = []
    ex = checks["exstyle_checks"]
    for key in ("WS_EX_TRANSPARENT", "WS_EX_LAYERED", "WS_EX_NOACTIVATE", "WS_EX_TOOLWINDOW", "WS_EX_TOPMOST", "WS_EX_APPWINDOW_absent"):
        if not ex.get(key):
            errors.append(f"exstyle {key} missing")
    if checks["focus_stolen_by_overlay"]:
        errors.append("the overlay became the foreground window (focus stolen)")
    if not checks["focus_preserved"]:
        errors.append("foreground window changed while the HUD was shown (external focus change)")
    if not checks["click_through"]:
        errors.append("WindowFromPoint hit the overlay (click-through failed)")
    if not checks["overlay_painted_on_screen"]:
        errors.append("overlay pixels were not painted on screen")
    if not checks["hidden_after_hide_overlay"]:
        errors.append("HUD stayed visible after hide_overlay()")
    checks["errors"] = errors
    checks["ok"] = not errors

    out_json = Path(args.selftest_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(checks, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(checks, ensure_ascii=False, indent=1))
    print(f"selftest: {'PASS' if checks['ok'] else 'FAIL'} -> {out_json}")
    return 0 if checks["ok"] else 1


# --------------------------------------------------------------------------- CLI
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="demo_hud.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="HavvFrame demo: reward screenshot -> Windows OCR -> fuzzy matcher -> prices/marks -> PySide6 HUD (no game, no proxy).",
        epilog=(
            "Fixtures: --image u|r1|r2 or a path. Default: assets/fixtures/reward_user_0324.png.\n"
            "Offline (--no-network) platinum values are illustrative and shown as 'демо-цена'.\n"
            "The demo never touches the live proxy on 127.0.0.1:8080 or the game process."
        ),
    )
    p.add_argument("--image", default=str(DEFAULT_IMAGE), help="reward screenshot path or alias u|r1|r2 (default: %(default)s)")
    p.add_argument("--seconds", type=float, default=15.0, help="how long to keep the HUD on screen; 0 = no window, exit after printing (default: 15)")
    p.add_argument("--no-network", action="store_true", help="offline: do not call Warframe.Market; use illustrative demo prices")
    p.add_argument("--no-prices", action="store_true", help="show 'уточняется…' instead of fetching/fabricating prices")
    p.add_argument("--marks", choices=("auto", "real", "demo", "none"), default="auto", help="inventory hints: real fixture snapshot, illustrative demo marks, or none (default: auto)")
    p.add_argument("--backend", choices=("auto", "core", "fallback"), default="auto", help="catalog/matcher implementation (default: auto -> core if importable, else fallback)")
    p.add_argument("--relic-uid", action="append", default=[], metavar="UID", help="restrict matching to the drop pool of this relic uid (repeatable)")
    p.add_argument("--local-reward", default=None, metavar="PATH", help="local player reward path from EE.log, e.g. /Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint")
    p.add_argument("--caption", default=None, help="override the small caption above the plates")
    p.add_argument("--foreground-watch", action="store_true", help="auto-hide the HUD when the foreground window changes (alt-tab safety net)")
    p.add_argument("--underlay", action="store_true", help="show the fixture screenshot full-screen behind the HUD for a realistic look")
    p.add_argument("--no-hud", action="store_true", help="do not create a window or Qt app: print the OCR/matching/quote report only")
    p.add_argument("--screenshot", default=None, metavar="PATH", help="save a HUD composite PNG over the fixture (use --seconds 0 for a deterministic offline render)")
    p.add_argument("--screenshot-delay", type=float, default=None, help="seconds until the composite screenshot is taken in GUI mode (default: 2.6)")
    p.add_argument("--selftest", action="store_true", help="short passive real-desktop check (ex-styles, focus, click-through, painted pixels); no input is synthesized")
    p.add_argument("--selftest-image", default=str(ROOT / "tests" / "_tmp" / "hud_live_selftest.png"), help="where the self-test desktop capture is saved (default: tests/_tmp/)")
    p.add_argument("--selftest-json", default=str(ROOT / "docs" / "dev" / "hud_selftest.json"), help="where the self-test JSON report is saved")
    p.add_argument("--selftest-retries", type=int, default=2, help="retry the self-test if the user switches windows mid-measurement (default: 2)")
    p.add_argument("--json", default=None, metavar="PATH", help="write the full machine-readable summary to PATH")
    return p


def _resolve_image(arg: str) -> Path:
    low = arg.lower()
    if low in FIXTURE_ALIASES:
        return FIXTURE_ALIASES[low]
    p = Path(arg)
    if not p.is_absolute():
        cand = ROOT / arg
        if cand.exists():
            return cand
    return p


def _load_image(path: Path) -> Image.Image:
    if not path.exists():
        raise SystemExit(f"image not found: {path}")
    img = Image.open(path)
    img.load()
    return img.convert("RGB")


def main(argv: Optional[list[str]] = None) -> int:
    _safe_stdio()  # before argparse: --help must not die on cp1251 consoles
    args = build_parser().parse_args(argv)

    image_path = _resolve_image(args.image)
    image = _load_image(image_path)

    comp = create_components(args.backend)
    notes = list(comp.notes)
    ocr = None

    # ---- OCR + matching ----------------------------------------------------
    recognizer = RewardRecognizer(comp.catalog, comp.matcher, ocr=ocr)
    pool = None
    if args.relic_uid:
        try:
            pool = comp.catalog.reward_pool(args.relic_uid)
        except Exception as exc:  # noqa: BLE001
            print(f"[demo] relic pool failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            pool = None
    t0 = time.perf_counter()
    cards = recognizer.recognize(image=image, pool=pool, local_item=args.local_reward)
    recognition_ms = (time.perf_counter() - t0) * 1000.0
    if recognizer.last_run.get("layout_warning"):
        notes.append("layout: " + str(recognizer.last_run["layout_warning"]))
    if recognizer.last_run.get("pool_size") is not None:
        notes.append(f"relic pool: {recognizer.last_run['pool_size']} items")
    if recognizer.last_run.get("local_override"):
        notes.append("local reward overrode OCR on card 0 (mismatch kept in candidates)")
    elif args.local_reward:
        notes.append("local reward matches OCR on card 0")

    marks_mode = args.marks
    if args.no_hud and args.seconds > 0:
        args.seconds = 0.0
    caption = _caption(args)

    def build_summary(final_cards: list[RewardCard], marks_source: str, prices_note: str) -> dict[str, Any]:
        return {
            "image": str(image_path),
            "image_size": [image.width, image.height],
            "backend": comp.backend,
            "notes": notes,
            "recognition_ms": round(recognition_ms, 1),
            "ocr": {
                "elapsed_ms": recognizer.last_run.get("elapsed_ms"),
                "cards": [
                    {
                        "index": c.get("index"), "status": c.get("status"),
                        "chosen_variant": c.get("chosen_variant"), "raw_text": c.get("raw_text"),
                        "score": c.get("score"), "margin": c.get("margin"),
                        "attempts": [
                            {"variant": a.get("variant"), "text": a.get("text"),
                             "score": a.get("score"), "margin": a.get("margin"), "status": a.get("status")}
                            for a in c.get("attempts", [])
                        ],
                    }
                    for c in recognizer.last_run.get("cards", [])
                ],
            },
            "marks_source": marks_source,
            "prices": prices_note,
            "cards": [card_summary(c, comp) for c in final_cards],
        }

    # ---- synchronous mode: no window / seconds 0 ---------------------------
    if args.seconds <= 0 and not args.selftest:
        marks, marks_source = compute_marks_for(cards, comp, marks_mode)
        cards = apply_marks(cards, marks)
        if args.no_prices:
            prices_note = "not requested (--no-prices)"
        elif args.no_network:
            cards = apply_quotes(cards, fetch_quotes(cards, comp, no_network=True))
            prices_note = "offline demo prices (illustrative)"
        else:
            try:
                cards = apply_quotes(cards, fetch_quotes(cards, comp, no_network=False))
                prices_note = "Warframe.Market /v2/orders/item/{slug}/top (cheapest online)"
            except Exception as exc:  # noqa: BLE001
                prices_note = f"network failed: {type(exc).__name__}: {exc}"
                print(f"[demo] prices failed: {prices_note}", file=sys.stderr)
        print_report(cards, comp, image=image_path, backend=comp.backend, notes=notes,
                     recognition_ms=recognition_ms, marks_source=marks_source, prices_note=prices_note)
        if args.screenshot:
            try:
                out = save_composite(Path(args.screenshot), cards, comp, image, caption)
                print(f"screenshot: {out}")
            except Exception as exc:  # noqa: BLE001
                print(f"[demo] screenshot failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                return 2
        if args.json:
            Path(args.json).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json).write_text(
                json.dumps(build_summary(cards, marks_source, prices_note), ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            print(f"json: {args.json}")
        comp.close()
        return 0

    # ---- self-test mode: short passive desktop check ------------------------
    if args.selftest:
        marks, marks_source = compute_marks_for(cards, comp, marks_mode)
        cards = apply_marks(cards, marks)
        if args.no_prices:
            prices_note = "not requested (--no-prices)"
        elif args.no_network:
            cards = apply_quotes(cards, fetch_quotes(cards, comp, no_network=True))
            prices_note = "offline demo prices (illustrative)"
        else:
            try:
                cards = apply_quotes(cards, fetch_quotes(cards, comp, no_network=False))
                prices_note = "Warframe.Market (cheapest online)"
            except Exception as exc:  # noqa: BLE001
                prices_note = f"network failed: {type(exc).__name__}: {exc}"
        print_report(cards, comp, image=image_path, backend=comp.backend, notes=notes,
                     recognition_ms=recognition_ms, marks_source=marks_source, prices_note=prices_note)
        rc = run_selftest(args, cards, comp, image, caption)
        if args.json:
            Path(args.json).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json).write_text(
                json.dumps(build_summary(cards, marks_source, prices_note), ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
        comp.close()
        return rc

    # ---- GUI demo -----------------------------------------------------------
    print_report(cards, comp, image=image_path, backend=comp.backend, notes=notes,
                 recognition_ms=recognition_ms, marks_source="(loading)" if marks_mode != "none" else "none",
                 prices_note="(loading)" if not args.no_prices else "not requested")
    final_cards = run_gui(args, cards, comp, image, marks_mode=marks_mode, caption=caption)
    # One last report with whatever arrived before the timer ended.
    print(f"--- final state after {args.seconds:g}s ---")
    print_report(final_cards, comp, image=image_path, backend=comp.backend, notes=notes,
                 recognition_ms=recognition_ms, marks_source="(see above)" if marks_mode != "none" else "none",
                 prices_note="offline demo prices (illustrative)" if (args.no_network and not args.no_prices)
                 else ("not requested" if args.no_prices else "Warframe.Market (arrived quotes)"))
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(
            json.dumps(build_summary(final_cards, "(see console)", "(see console)"), ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
    comp.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
