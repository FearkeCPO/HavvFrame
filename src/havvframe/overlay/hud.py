"""Click-through, topmost, no-activate PySide6 HUD for relic rewards.

The overlay is a transparent full-screen Qt tool window that draws one cold
graphite translucent plate under each reward column (1–4 cards; reference
geometry: x 637–1914, y 730–862 at 2560×1440, see
:mod:`havvframe.vision.screen`).  Since 0.8.1 the plates follow the 0.8.0
"Warframe UI" design system: square corners (radius 0), a 1 px muted-gold
hairline frame, one 2 px GOLD bar on the left, no gradients/glow/gold fills;
Fira Sans for names/prices/marks and Exo 2 for short CAPS labels (badges,
the price tail), all from :mod:`havvframe.ui.theme`.  Plates follow the actual
number of columns (``len(cards)``, or an explicit ``ScreenLayout``) and scale with the screen
resolution and the Warframe UI scale (``Flash.FlashDrawScale`` from EE.cfg).
``offset_x``/``offset_y`` (reference px at 2560×1440, scaled by the layout)
shift plates and caption together — see ``set_offset``.

Per plate (top to bottom):
  * item name (elided), with a "ВЫ" badge for the local player and a "?" badge for
    low-confidence recognition;
  * big platinum price (cheapest online sell order), or "уточняется…" / "?" /
    "нет online";
  * ducats (a painted 5 px diamond + "15 дукатов"; no Unicode glyph — the '◆' used to
    fall back to a tofu box depending on the font fallback);
  * up to two inventory mark lines from ``ItemMarks.summary_lines``
    ("Уже есть: 2 шт.", "В кузнице", "Не хватает 2 из 4: …", "Освоено").

Window behaviour (verified by the PoC in ``research/vision/hud_poc.py``):
Qt flags ``FramelessWindowHint | WindowStaysOnTopHint | Tool |
WindowTransparentForInput | WindowDoesNotAcceptFocus`` plus the Win32 extended
styles ``WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW |
WS_EX_TOPMOST`` applied in ``showEvent`` through ctypes.  Showing the HUD never
activates it and never steals the foreground window; clicks pass through to the
game.

Public API::

    overlay = HudOverlay(catalog=catalog, foreground_watch=True)
    overlay.set_cards(cards)       # show + repaint; call again as quotes/marks arrive
    overlay.update_card(0, quote=q, marks=m)
    overlay.set_offset(offset_x=12, offset_y=-20)   # live shift, no recreate
    overlay.hide_overlay()
    overlay.is_visible

``set_focus(False/True)`` hides/restores the HUD for alt-tab.  With
``foreground_watch=True`` a QTimer polls ``GetForegroundWindow`` and hides the HUD
when the user switches away from the window that was foreground when it appeared,
restoring it when the user returns (an extra safety net on top of the EE.log
``WM_ACTIVATEAPP`` events consumed by :class:`havvframe.game.state_machine`).
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence, Union

from PIL import Image
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import QWidget

from havvframe.core.models import ItemMarks, PriceQuote, RewardCard
from havvframe.vision.items import item_get
from havvframe.vision.screen import REF_PLATE_HEIGHT, ScreenLayout

__all__ = [
    "HudOverlay",
    "paint_hud",
    "render_hud_image",
    "save_hud_image",
    "ensure_dpi_awareness",
    "card_heading",
    "card_badge",
    "price_parts",
    "card_ducats",
    "card_ducats_text",
    "card_marks_lines",
    "card_marks_total",
    "marks_color",
    "foreground_hwnd",
    "foreground_info",
    "window_rect",
    "window_exstyle",
    "exstyle_checks",
    "window_from_point",
    "WS_EX_TRANSPARENT",
    "WS_EX_LAYERED",
    "WS_EX_NOACTIVATE",
    "WS_EX_TOOLWINDOW",
    "WS_EX_TOPMOST",
    "WS_EX_APPWINDOW",
]

IS_WINDOWS = sys.platform == "win32"

# ---- Win32 constants -------------------------------------------------------
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_APPWINDOW = 0x00040000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
HWND_TOPMOST = -1
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def ensure_dpi_awareness() -> None:
    """Make the process per-monitor DPI aware (call before creating QApplication).

    Safe to call multiple times and on non-Windows platforms.  The HUD geometry is
    in physical pixels (2560×1440 @ UI 100%), so the process must not be DPI
    virtualised.  Importing this module already calls it once, which is early
    enough for the usual ``from havvframe.overlay.hud import HudOverlay`` pattern.
    """
    if not IS_WINDOWS:
        return
    try:
        # PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:  # noqa: BLE001
            pass


if IS_WINDOWS:
    try:
        ensure_dpi_awareness()
    except Exception:  # noqa: BLE001
        pass

    _user32 = ctypes.windll.user32
    _user32.GetWindowLongPtrW.restype = ctypes.c_longlong
    _user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.SetWindowLongPtrW.restype = ctypes.c_longlong
    _user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_longlong]
    _user32.SetWindowPos.argtypes = [
        wintypes.HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint,
    ]
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.WindowFromPoint.restype = wintypes.HWND
    _user32.WindowFromPoint.argtypes = [wintypes.POINT]
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _kernel32 = ctypes.windll.kernel32
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def window_exstyle(hwnd: int) -> int:
    """Win32 ``GWL_EXSTYLE`` of a window (0 on other platforms)."""
    if not IS_WINDOWS or not hwnd:
        return 0
    return int(_user32.GetWindowLongPtrW(wintypes.HWND(int(hwnd)), GWL_EXSTYLE))


def exstyle_checks(style: int) -> dict[str, bool]:
    """Decode the flags the HUD relies on (for the demo self-test/report)."""
    return {
        "WS_EX_TRANSPARENT": bool(style & WS_EX_TRANSPARENT),
        "WS_EX_LAYERED": bool(style & WS_EX_LAYERED),
        "WS_EX_NOACTIVATE": bool(style & WS_EX_NOACTIVATE),
        "WS_EX_TOOLWINDOW": bool(style & WS_EX_TOOLWINDOW),
        "WS_EX_TOPMOST": bool(style & WS_EX_TOPMOST),
        "WS_EX_APPWINDOW_absent": not bool(style & WS_EX_APPWINDOW),
    }


def apply_overlay_exstyle(hwnd: int) -> int:
    """Apply click-through / no-activate / tool-window / topmost ex-styles."""
    if not IS_WINDOWS or not hwnd:
        return 0
    st = window_exstyle(hwnd)
    st |= WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
    st &= ~WS_EX_APPWINDOW
    _user32.SetWindowLongPtrW(wintypes.HWND(int(hwnd)), GWL_EXSTYLE, st)
    _user32.SetWindowPos(
        wintypes.HWND(int(hwnd)), ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW,
    )
    return st


def foreground_hwnd() -> int:
    if not IS_WINDOWS:
        return 0
    try:
        return int(_user32.GetForegroundWindow() or 0)
    except Exception:  # noqa: BLE001
        return 0


def foreground_info() -> dict[str, Any]:
    """Foreground window hwnd / pid / process image name ('' when unknown)."""
    hwnd = foreground_hwnd()
    info: dict[str, Any] = {"hwnd": hwnd, "pid": 0, "name": ""}
    if not IS_WINDOWS or not hwnd:
        return info
    try:
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        info["pid"] = int(pid.value)
        h = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid.value))
        if h:
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    info["name"] = Path(buf.value).name
            finally:
                _kernel32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        pass
    return info


def window_rect(hwnd: int) -> Optional[tuple[int, int, int, int]]:
    """Physical-pixel ``(left, top, right, bottom)`` rect of *hwnd*, or ``None``."""
    if not IS_WINDOWS or not hwnd:
        return None
    try:
        rect = wintypes.RECT()
        if not _user32.GetWindowRect(wintypes.HWND(int(hwnd)), ctypes.byref(rect)):
            return None
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:  # noqa: BLE001 - unknown window geometry is not fatal
        return None


def window_from_point(x: int, y: int) -> int:
    """``WindowFromPoint`` — used by the demo self-test to prove click-through."""
    if not IS_WINDOWS:
        return 0
    try:
        return int(_user32.WindowFromPoint(_POINT(int(x), int(y))) or 0)
    except Exception:  # noqa: BLE001
        return 0


# ---- palette & pure display helpers ---------------------------------------
# 0.8.0 "Warframe UI": cold graphite surfaces + restrained gold, 1 px hairlines,
# square shapes.  Values mirror the design tokens in ``havvframe.ui.theme``
# (BG #0a0e14 / BG_PANEL #11161e / BG_CARD #151b24, BORDER_GOLD #69624c,
# GOLD_DIM #8e7e55, GOLD #c9b57e, GOLD_BRIGHT #f2e2b0, TEXT #ecebe7,
# TEXT_DIM #a9a89f, TEXT_MUTED #8b8a82; GREEN/RED/AMBER/CYAN/BLUE).  The HUD
# sits over the game instead of the app's own dark background, so the gold
# hairline uses GOLD_DIM (a little lighter than BORDER_GOLD) to stay legible.
# Alpha keeps the plates translucent enough to feel like the game's reward
# panels while text stays readable on bright scenes.
PALETTE = {
    # surfaces
    "plate_bg": (10, 14, 20, 238),          # BG #0a0e14, cold graphite
    "plate_shadow": (0, 0, 0, 82),          # 2 px hard drop strip (no blur/glow)
    "divider": (42, 52, 65, 235),           # BORDER #2a3441 — hairline above marks
    # lines / accents
    "border": (142, 126, 85, 235),          # GOLD_DIM #8e7e55 — 1 px frame
    "accent": (201, 181, 126, 247),         # GOLD #c9b57e — 2 px left bar
    # text / gold
    "text": (236, 235, 231, 250),           # TEXT #ecebe7 — item name
    "text_dim": (169, 168, 159, 245),       # TEXT_DIM #a9a89f — secondary
    "text_muted": (139, 138, 130, 240),     # TEXT_MUTED #8b8a82 — captions/tails
    "gold": (201, 181, 126, 255),           # GOLD #c9b57e
    "gold_bright": (242, 226, 176, 255),    # GOLD_BRIGHT #f2e2b0 — price
    "gold_dim": (142, 126, 85, 240),        # GOLD_DIM #8e7e55
    "caption": (169, 168, 159, 242),        # TEXT_DIM
    "caption_mark": (201, 181, 126, 240),   # GOLD — 4 px section marker
    "caption_shadow": (0, 0, 0, 175),       # 1 px text shadow, caption over game
    # semantic status
    "green": (143, 195, 156, 250),          # GREEN #8fc39c — already owned / mastered
    "amber": (217, 184, 119, 250),          # AMBER #d9b877 — foundry / unsure
    "blue": (143, 179, 217, 250),           # BLUE #8fb3d9 — set progress
    "teal": (127, 184, 195, 250),           # CYAN #7fb8c3
    "ducat": (143, 179, 217, 248),          # BLUE #8fb3d9 — ducats (currency/info)
    "unknown": (217, 184, 119, 252),        # AMBER — uncertain price
    "error": (222, 146, 130, 252),          # RED #de9282 — price error
    # badges (square, dark fill + 1 px border; no gold fills)
    "badge_bg": (21, 27, 36, 245),          # BG_CARD #151b24
    "badge_border": (201, 181, 126, 215),   # GOLD #c9b57e hairline
    "badge_text": (242, 226, 176, 255),     # GOLD_BRIGHT
    "badge_q_bg": (24, 24, 22, 232),        # cold near-black
    "badge_q_border": (217, 184, 119, 170), # AMBER hairline
    "badge_q_text": (217, 184, 119, 255),   # AMBER
    # loading dots (square, not circles)
    "dot_on": (242, 226, 176, 255),
    "dot_off": (142, 126, 85, 105),
}

#: Small status plate shown right after the reward screen opens, while OCR is still running.
LOADING_TEXT = "HavvFrame · идёт подсчёт"

DEFAULT_CAPTION = "HavvFrame · цены Warframe.Market · типичная online"


def _rgba(key: str, alpha: Optional[int] = None) -> "QColor":
    from PySide6.QtGui import QColor

    r, g, b, a = PALETTE[key]
    return QColor(r, g, b, a if alpha is None else alpha)


def _c(rgba: tuple[int, int, int, int]) -> "QColor":
    from PySide6.QtGui import QColor

    return QColor(*rgba)


def card_heading(card: RewardCard) -> str:
    """Name shown on the plate: matched RU name, else the raw OCR text, else '—'.

    0.3.9: an *ambiguous* match is only a guess — prefix it with "≈" so a wrong
    lookalike is not read as the answer (live 22:10: «≈ Парис Прайм (Чертеж)»
    was actually «Чертёж: Бронко Прайм»).
    """
    if card.status == "ok" and card.ru_name:
        return card.ru_name
    if card.status == "ambiguous" and card.ru_name:
        return "≈ " + card.ru_name
    raw = (card.raw_text or "").strip()
    return raw if raw else "—"


def card_badge(card: RewardCard) -> str:
    """Short badge at the top-right of a plate: 'ВЫ' for the local player, '?' if unsure."""
    if card.is_local_player:
        return "ВЫ"
    if card.status in ("ambiguous", "unknown"):
        return "?"
    return ""


def price_parts(card: RewardCard) -> tuple[str, str, str, str]:
    """Return ``(big, suffix, tail, kind)`` for the price row.

    ``kind`` ∈ ``price | pending | unknown | unavailable | error``.
    """
    status = (card.status or "pending").lower()
    if status == "pending":
        return ("уточняется…", "", "", "pending")
    if status in ("unknown", "ambiguous"):
        return ("?", "", "", "unknown")
    q: Optional[PriceQuote] = card.quote
    if q is None:
        return ("уточняется…", "", "", "pending")
    if (q.error or "").lower() == "demo":
        if q.platinum is None:
            return ("?", "", "", "error")
        return (str(int(q.platinum)), "плат.", "демо-цена", "price")
    if q.platinum is None:
        if q.error in ("no market slug", "no_market", "not_on_market"):
            return ("не продаётся", "", "", "unavailable")
        if q.error:
            return ("?", q.error if len(str(q.error)) <= 24 else "", "", "error")
        if not q.available:
            return ("нет online", "", "", "unavailable")
        return ("?", "", "", "unknown")
    if not q.available:
        return ("нет online", "", "", "unavailable")
    suffix = "плат."
    if q.per_trade and q.per_trade > 1:
        suffix = f"плат. / {q.per_trade} шт."
    tail = "типичная online" + (" · кэш" if q.stale else "")
    return (str(int(q.platinum)), suffix, tail, "price")


def card_ducats(card: RewardCard, catalog: Any = None) -> Optional[int]:
    """Ducats of the matched item: catalog lookup first, then candidates."""
    if card.status != "ok":
        return None
    if catalog is not None and card.item_id:
        get_item = getattr(catalog, "get_item", None)
        if callable(get_item):
            try:
                it = get_item(card.item_id)
                d = item_get(it, "ducats")
                if d is not None:
                    return int(d)
            except Exception:  # noqa: BLE001
                pass
    for c in card.candidates or []:
        sub = item_get(c, "item")
        base = sub if sub is not None else c
        cid = item_get(base, "id", "item_id")
        cslug = item_get(base, "slug")
        if (cid and cid == card.item_id) or (cslug and cslug == card.slug):
            d = item_get(base, "ducats")
            if d is not None:
                try:
                    return int(d)
                except (TypeError, ValueError):
                    return None
    return None


def card_ducats_text(card: RewardCard, ducats: Optional[int] = None) -> str:
    """'15 дукатов' / 'без дукатов' / '' when the card is not confidently matched.

    The ducat marker is *drawn* (a 5 px diamond in ``paint_hud``), not a glyph, so
    the string carries no ``◆`` prefix — that symbol rendered as a tofu box under
    the wrong font fallback (probe screenshots 0.8.1 design round 3).
    """
    if card.status != "ok":
        return ""
    if ducats is None:
        return "дукаты: —"
    if ducats > 0:
        return f"{int(ducats)} дукатов"
    return "без дукатов"


def _shorten_mark_line(line: str) -> str:
    """Shorten verbose core marks to what fits a HUD plate (details stay in ItemMarks)."""
    import re

    m = re.match(r"^Не хватает для сета\s*\((\d+)\s*из\s*(\d+)\).*$", line)
    if m:
        return f"Не хватает для сета: {m.group(1)} из {m.group(2)}"
    if line.startswith("В кузнице:"):
        return "В кузнице"
    if line.startswith("Сет почти собран; в кузнице:"):
        return "Сет почти собран"
    return line


def card_marks_lines(card: RewardCard, limit: int = 2) -> list[str]:
    """Ready-to-render inventory mark lines (up to ``limit``).

    Long core labels (missing set parts, foundry lists) are shortened for the plate;
    the full detail remains available on ``ItemMarks.set_label`` / ``summary_lines``.
    """
    m: Optional[ItemMarks] = card.marks
    if m is None:
        return []
    lines = [_shorten_mark_line(str(x).strip()) for x in (m.summary_lines or []) if str(x).strip()]
    if not lines:
        for attr in ("owned_label", "foundry_label", "set_label", "mastery_label"):
            v = str(getattr(m, attr, "") or "").strip()
            if v:
                lines.append(_shorten_mark_line(v))
    return lines[:limit]


def card_marks_total(card: RewardCard) -> int:
    m = card.marks
    if m is None:
        return 0
    lines = [str(x).strip() for x in (m.summary_lines or []) if str(x).strip()]
    if lines:
        return len(lines)
    return sum(
        1 for attr in ("owned_label", "foundry_label", "set_label", "mastery_label")
        if str(getattr(m, attr, "") or "").strip()
    )


def marks_color(line: str) -> tuple[int, int, int, int]:
    """Semantic colour for an inventory mark line."""
    s = line.lower()
    if s.startswith("уже есть") or s.startswith("освоено"):
        return PALETTE["green"]
    if "кузниц" in s:
        return PALETTE["amber"]
    if "не хватает" in s or s.startswith("сет"):
        return PALETTE["blue"]
    return PALETTE["text_dim"]


# ---- painting --------------------------------------------------------------
def _font(
    px: float,
    weight: str = "normal",
    *,
    caps: bool = False,
    tracking: float = 0.0,
    tabular: bool = False,
):
    """HUD font: Fira Sans for names/prices/marks, Exo 2 for short CAPS labels.

    0.8.0 "Warframe UI": body/numbers are Fira Sans (OFL), short CAPS badges and
    micro-labels are Exo 2; both are registered through ``theme.load_fonts()``
    (falls back to Segoe UI if the theme/fonts are unavailable).  ``tracking``
    is absolute letter spacing in px — only for CAPS labels; ``tabular`` turns
    on tabular digits (``tnum``) for prices.
    """
    from PySide6.QtGui import QFont

    body, caps_family = "Segoe UI", "Segoe UI"
    try:
        from havvframe.ui import theme

        theme.load_fonts()
        body = theme.FONT_BODY
        caps_family = getattr(theme, "FONT_CAPS", body)
    except Exception:  # noqa: BLE001 — theme unavailable: keep Segoe UI fallback
        pass
    f = QFont(caps_family if caps else body)
    f.setPixelSize(max(8, int(round(px))))
    f.setWeight(
        {
            "bold": QFont.Weight.Bold,
            "demibold": QFont.Weight.DemiBold,
            "medium": QFont.Weight.Medium,
        }.get(weight, QFont.Weight.Normal)
    )
    if tracking:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, float(tracking))
    if tabular:
        try:
            f.setFeature(QFont.Tag("tnum"), 1)
        except Exception:  # noqa: BLE001 — PySide6 < 6.7
            pass
    return f


def _baseline(fm: Any, top: float, height: float) -> float:
    return top + (height - fm.height()) / 2.0 + fm.ascent()


def _draw_text(p: Any, x: float, baseline: float, text: str, font: Any, color: Any) -> float:
    from PySide6.QtCore import QPointF

    p.setFont(font)
    p.setPen(color)
    p.drawText(QPointF(x, baseline), text)
    return p.fontMetrics().horizontalAdvance(text)


def paint_hud(
    p: Any,
    width: int,
    height: int,
    cards: Sequence[RewardCard],
    *,
    caption: str = "",
    ducats: Optional[dict[int, Optional[int]]] = None,
    show_caption: bool = True,
    plate_height: int = REF_PLATE_HEIGHT,
    offset_x: float = 0,
    offset_y: float = 0,
    layout: Optional[ScreenLayout] = None,
    ui_scale: Optional[float] = None,
) -> None:
    """Draw the HUD plates onto an existing QPainter (widget or QImage).

    0.8.0 "Warframe UI": cold graphite translucent plates (BG #0a0e14), square
    corners (radius 0), a 1 px muted-gold hairline (GOLD_DIM) and one 2 px GOLD
    bar on the left; no gradients, no gold fills, no glow.  Names/prices/marks
    are Fira Sans; short CAPS badges and the price tail are Exo 2.

    ``offset_x``/``offset_y`` are in reference pixels (2560×1440, UI 100%) and
    are multiplied by the layout scale, so they shift the same physical
    distance on 1080p/4K/UI 125% screens.  ``layout`` overrides the geometry
    (e.g. the recognizer's auto-detected ``last_layout``); by default the
    layout is derived from ``width``/``height``, ``len(cards)`` and the resolved
    UI scale.  Plates are drawn for at most 4 cards.
    """
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QFontMetricsF, QPen, QPolygonF

    if not cards:
        return
    cards = list(cards)[:4]
    if layout is None or len(layout.columns) < len(cards):
        layout = ScreenLayout.for_size(
            width, height, ui_scale=ui_scale, plate_height=plate_height,
            card_count=max(1, len(cards)),
        )
    sx, sy = layout.scale_x, layout.scale_y
    s = min(sx, sy)
    dx = float(offset_x) * s
    dy = float(offset_y) * s
    # Hairlines stay 1 physical px at 1080p / 1440p / UI 125%; 2 px on 4K.
    line = float(max(1, int(round(s))))
    bar_w = max(2.0, 2.0 * sx)

    # --- caption above the leftmost plate: 4 px gold square + Fira 11.5 ------
    if show_caption and caption:
        x_first = layout.columns[0][0] + int(round(5 * sx)) + dx
        x_last = layout.columns[-1][2] - int(round(5 * sx)) + dx
        mark = 4.0 * s
        gap = 8.0 * s
        # 11.5 px at 1440p; never below 11 px (informative text stays readable at 1080p).
        cap_font = _font(max(11.0, 11.5 * s), "medium")
        fm_cap = QFontMetricsF(cap_font)
        base_y = layout.plate_top - 9.0 * sy + dy
        cap_x = x_first + mark + gap
        avail = max(10.0, x_last - cap_x)
        cap = fm_cap.elidedText(caption, Qt.TextElideMode.ElideRight, int(avail))
        # gold section marker on the cap-height centre of the line
        p.fillRect(QRectF(x_first, base_y - 8.0 * s, mark, mark), _rgba("caption_mark"))
        p.setFont(cap_font)
        p.setPen(_rgba("caption_shadow"))
        p.drawText(QPointF(cap_x + 1.0, base_y + 1.0), cap)
        p.setPen(_rgba("caption"))
        p.drawText(QPointF(cap_x, base_y), cap)

    for idx, card in enumerate(cards):
        x, y, w, h = layout.plate_rect(idx, plate_height=layout.plate_height)
        x += dx
        y += dy
        r = QRectF(x, y, w, h)

        # cold graphite body + 2 px hard shadow strip (readability on bright
        # scenes; no blur/glow/gradient) + 1 px muted-gold hairline + gold left bar
        p.fillRect(r.translated(0, 2.0 * sy), _rgba("plate_shadow"))
        p.fillRect(r, _rgba("plate_bg"))
        p.setPen(QPen(_rgba("border"), line))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(r.adjusted(line / 2.0, line / 2.0, -line / 2.0, -line / 2.0))
        p.fillRect(QRectF(x + line, y + line, bar_w, h - 2.0 * line), _rgba("accent"))

        cx = x + line + bar_w + 12.0 * sx
        cw = w - (cx - x) - 13.0 * sx

        # ---------------- name row + square badge ---------------------------
        name_top = y + 8.0 * sy
        name_h = 20.0 * sy
        badge = card_badge(card)
        badge_w = 0.0
        if badge:
            bfont = _font(9.5 * s, "bold", caps=True, tracking=0.9 * s)
            bfm = QFontMetricsF(bfont)
            bpad = 6.0 * sx
            bw = bfm.horizontalAdvance(badge) + 2.0 * bpad
            bh = 17.0 * sy
            bx = x + w - 12.0 * sx - bw
            by = name_top + 1.0 * sy
            br = QRectF(bx, by, bw, bh)
            if badge == "ВЫ":
                # dark fill + thin gold frame + gold text (no yellow chip)
                p.fillRect(br, _rgba("badge_bg"))
                p.setPen(QPen(_rgba("badge_border"), line))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(br.adjusted(line / 2.0, line / 2.0, -line / 2.0, -line / 2.0))
                p.setPen(_rgba("badge_text"))
            else:
                # "?" (low confidence): amber hairline + amber glyph, same square box
                p.fillRect(br, _rgba("badge_q_bg"))
                p.setPen(QPen(_rgba("badge_q_border"), line))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(br.adjusted(line / 2.0, line / 2.0, -line / 2.0, -line / 2.0))
                p.setPen(_rgba("badge_q_text"))
            p.setFont(bfont)
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, badge)
            badge_w = bw + 5.0 * sx

        heading = card_heading(card)
        if card.status == "ambiguous":
            name_color = _rgba("amber")
        elif card.status == "unknown":
            name_color = _rgba("text_dim")
        else:
            name_color = _rgba("text")
        nfont = _font(15.0 * s, "demibold")
        nfm = QFontMetricsF(nfont)
        max_name = max(20.0, cw - badge_w)
        name_txt = nfm.elidedText(heading, Qt.TextElideMode.ElideRight, int(max_name))
        _draw_text(p, cx, _baseline(nfm, name_top, name_h), name_txt, nfont, name_color)

        # ---------------- price row -----------------------------------------
        price_top = y + 28.0 * sy
        price_h = 32.0 * sy
        big, suffix, tail, kind = price_parts(card)
        if kind == "price":
            num_font = _font(26.0 * s, "bold", tabular=True)
            suf_font = _font(12.0 * s, "demibold")
            tail_font = _font(10.0 * s, "demibold", caps=True, tracking=0.7 * s)
            nfm = QFontMetricsF(num_font)
            sfm = QFontMetricsF(suf_font)
            tfm = QFontMetricsF(tail_font)
            base_y = _baseline(nfm, price_top, price_h)
            wnum = _draw_text(p, cx, base_y, big, num_font, _rgba("gold_bright"))
            xs = cx + wnum + 4.0 * sx
            wsuf = _draw_text(p, xs, base_y, suffix, suf_font, _rgba("gold"))
            xt = xs + wsuf + 8.0 * sx
            tail_txt = tail.upper() if tail else ""
            if tail_txt and xt + tfm.horizontalAdvance(tail_txt) <= cx + cw + 1.0 * sx:
                _draw_text(p, xt, base_y, tail_txt, tail_font, _rgba("text_muted"))
        else:
            if kind == "pending":
                tfont = _font(16.0 * s, "demibold")
                col = _rgba("gold")  # price is on its way — the only "live" state
            elif kind == "unknown":
                tfont = _font(25.0 * s, "bold")
                col = _rgba("unknown")
            elif kind == "unavailable":
                tfont = _font(16.0 * s, "demibold")
                col = _rgba("text_dim")
            else:  # error
                tfont = _font(23.0 * s, "bold")
                col = _rgba("error")
            tfm = QFontMetricsF(tfont)
            base_y = _baseline(tfm, price_top, price_h)
            wtxt = _draw_text(p, cx, base_y, big, tfont, col)
            if suffix:
                sfont = _font(10.5 * s, "medium")
                _draw_text(p, cx + wtxt + 7.0 * sx, base_y, suffix, sfont, _rgba("text_dim"))

        # ---------------- ducats row ----------------------------------------
        d_top = y + 61.0 * sy
        d_h = 18.0 * sy
        dval = None if ducats is None else ducats.get(idx)
        if ducats is not None and idx not in ducats:
            dval = card_ducats(card)
        dtext = card_ducats_text(card, dval)
        if dtext:
            dfont = _font(12.5 * s, "demibold")
            dfm = QFontMetricsF(dfont)
            # Drawn 5 px diamond instead of the "◆" glyph: the glyph came from a
            # fallback font and turned into a tofu box in some render paths.
            rx, ry = 2.5 * s, 2.8 * s
            d_mid = d_top + d_h / 2.0
            diamond = QPolygonF([
                QPointF(cx + rx, d_mid - ry),
                QPointF(cx + 2.0 * rx, d_mid),
                QPointF(cx + rx, d_mid + ry),
                QPointF(cx, d_mid),
            ])
            p.save()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_rgba("ducat"))
            p.drawPolygon(diamond)
            p.restore()
            tx = cx + 2.0 * rx + 8.0 * s
            _draw_text(p, tx, _baseline(dfm, d_top, d_h), dtext, dfont, _rgba("ducat"))

        # ---------------- inventory marks (up to 2 lines) -------------------
        mlines = card_marks_lines(card, limit=2)
        if mlines:
            # hairline divider + a 4 px semantic square per line (no bullets/fills)
            p.fillRect(QRectF(cx, y + 81.0 * sy, cw, line), _rgba("divider"))
            total = card_marks_total(card)
            mfont = _font(11.5 * s, "demibold")
            mfm = QFontMetricsF(mfont)
            m_top = y + 86.0 * sy
            line_h = 16.0 * sy
            sq = 3.5 * s
            for j, mark_text in enumerate(mlines):
                txt = mark_text
                if j == len(mlines) - 1 and total > len(mlines):
                    txt = f"{txt}  +{total - len(mlines)}"
                dot_col = _c(marks_color(mark_text))
                row_top = m_top + j * line_h
                p.fillRect(QRectF(cx, row_top + (line_h - sq) / 2.0, sq, sq), dot_col)
                maxw = cw - 10.0 * sx
                elided = mfm.elidedText(txt, Qt.TextElideMode.ElideRight, int(maxw))
                base_y = _baseline(mfm, row_top, line_h)
                p.setFont(mfont)
                p.setPen(dot_col)
                p.drawText(int(cx + 10.0 * sx), int(base_y), elided)


def paint_loading(
    p: Any,
    width: int,
    height: int,
    *,
    text: str = LOADING_TEXT,
    dots: int = 3,
    ui_scale: Optional[float] = None,
    offset_x: float = 0,
    offset_y: float = 0,
) -> None:
    """Small rectangular status plate shown while OCR is running.

    0.8.0 style: cold graphite rectangle (radius 0), 1 px muted-gold frame,
    2 px GOLD bar on the left, Fira 13 text and three square gold dots (no
    pill, no circles, no glow).  Sits where the plates will appear (same
    ``plate_top`` reference, centred) so the player sees the app is working;
    ``dots`` (0..3) animates the ellipsis without changing the width.
    """
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QFontMetricsF, QPen

    layout = ScreenLayout.for_size(width, height, ui_scale=ui_scale, card_count=1)
    sx, sy = layout.scale_x, layout.scale_y
    s = min(sx, sy)
    if s <= 0:
        return
    line = float(max(1, int(round(s))))
    bar_w = max(2.0, 2.0 * sx)
    font = _font(max(11.0, 13.0 * s), "demibold")  # never below 11 px at 1080p
    fm = QFontMetricsF(font)
    text_w = fm.horizontalAdvance(text)
    mark = 5.0 * s
    mark_gap = 9.0 * s
    dot = 4.0 * s
    dot_gap = 5.0 * s
    dots_w = 3.0 * dot + 2.0 * dot_gap
    pad_x = 18.0 * s
    w = pad_x * 2.0 + mark + mark_gap + text_w + 12.0 * s + dots_w
    h = 38.0 * s
    x = (width - w) / 2.0 + float(offset_x) * s
    y = layout.plate_top + 6.0 * sy + float(offset_y) * s
    r = QRectF(x, y, w, h)
    p.fillRect(r.translated(0, 2.0 * sy), _rgba("plate_shadow"))
    p.fillRect(r, _rgba("plate_bg"))
    p.setPen(QPen(_rgba("border"), line))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRect(r.adjusted(line / 2.0, line / 2.0, -line / 2.0, -line / 2.0))
    p.fillRect(QRectF(x + line, y + line, bar_w, h - 2.0 * line), _rgba("accent"))
    tx = x + pad_x + mark + mark_gap
    # 5 px gold square marker + Fira text
    p.fillRect(QRectF(x + pad_x, y + (h - mark) / 2.0, mark, mark), _rgba("gold"))
    p.setFont(font)
    p.setPen(_rgba("gold_bright"))
    p.drawText(
        QRectF(tx, y, text_w + 2.0 * s, h),
        Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
        text,
    )
    cy = y + h / 2.0
    dx0 = tx + text_w + 12.0 * s
    shown = max(0, min(3, int(dots)))
    for i in range(3):
        cx = dx0 + i * (dot + dot_gap)
        col = _rgba("dot_on") if i < shown else _rgba("dot_off")
        p.fillRect(QRectF(cx, cy - dot / 2.0, dot, dot), col)


def render_hud_image(
    width: int,
    height: int,
    cards: Sequence[RewardCard],
    *,
    background: Optional[Union[str, Path, Image.Image]] = None,
    caption: str = "",
    ducats: Optional[dict[int, Optional[int]]] = None,
    show_caption: bool = True,
    plate_height: int = REF_PLATE_HEIGHT,
    offset_x: float = 0,
    offset_y: float = 0,
    layout: Optional[ScreenLayout] = None,
    ui_scale: Optional[float] = None,
) -> "QImage":
    """Render the HUD (optionally over a screenshot) into a transparent QImage.

    This is the offline acceptance stand: it produces the same pixels as the live
    overlay without touching the desktop or the game.
    """
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter, QPixmap

    img = QImage(int(width), int(height), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    try:
        if background is not None:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            pix = QPixmap()
            if isinstance(background, (str, Path)):
                pix = QPixmap(str(background))
            elif isinstance(background, Image.Image):
                import io

                buf = io.BytesIO()
                background.convert("RGB").save(buf, format="PNG")
                pix.loadFromData(buf.getvalue(), "PNG")
            if not pix.isNull():
                scaled = pix.scaled(
                    int(width), int(height),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                p.drawPixmap(
                    (int(width) - scaled.width()) // 2,
                    (int(height) - scaled.height()) // 2,
                    scaled,
                )
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        paint_hud(
            p, int(width), int(height), cards,
            caption=caption, ducats=ducats, show_caption=show_caption,
            plate_height=plate_height, offset_x=offset_x, offset_y=offset_y,
            layout=layout, ui_scale=ui_scale,
        )
    finally:
        p.end()
    return img


def save_hud_image(
    path: Union[str, Path],
    width: int,
    height: int,
    cards: Sequence[RewardCard],
    **kwargs: Any,
) -> Path:
    """Render and save the HUD composite as PNG; returns the written path."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img = render_hud_image(width, height, cards, **kwargs)
    if not img.save(str(out), "PNG"):
        raise OSError(f"could not save HUD image to {out}")
    return out


# ---- the widget ------------------------------------------------------------
def _overlay_window_flags():
    from PySide6.QtCore import Qt

    return (
        Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.WindowStaysOnTopHint
        | Qt.WindowType.Tool
        | Qt.WindowType.WindowTransparentForInput
        | Qt.WindowType.WindowDoesNotAcceptFocus
    )


_UNSET = object()


class HudOverlay(QWidget):
    """Transparent click-through reward HUD (see module docstring)."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        catalog: Any = None,
        caption: str = DEFAULT_CAPTION,
        plate_height: int = REF_PLATE_HEIGHT,
        foreground_watch: bool = False,
        foreground_poll_ms: int = 250,
        auto_show: bool = True,
        show_caption: bool = True,
        offset_x: int = 0,
        offset_y: int = 0,
        ui_scale: Optional[float] = None,
        layout: Optional[ScreenLayout] = None,
    ) -> None:
        super().__init__(parent)
        self._cards: list[RewardCard] = []
        self._active = False
        self._focus_ok = True
        self._auto_show = bool(auto_show)
        self._catalog = catalog
        self._ducats: dict[int, Optional[int]] = {}
        self._caption = caption
        self._plate_height = int(plate_height)
        self._show_caption = bool(show_caption)
        self._fg_watch = bool(foreground_watch)
        self._fg_poll_ms = max(50, int(foreground_poll_ms))
        self._game_hwnd: Optional[int] = None
        self._hwnd = 0
        self._exstyle = 0
        self._paint_count = 0
        self._offset_x = int(offset_x)
        self._offset_y = int(offset_y)
        self._ui_scale = ui_scale
        self._layout: Optional[ScreenLayout] = layout
        self._loading = False
        self._loading_tick = 0
        self._loading_text = LOADING_TEXT

        self.setWindowFlags(_overlay_window_flags())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._fg_timer = QTimer(self)
        self._fg_timer.setInterval(self._fg_poll_ms)
        self._fg_timer.timeout.connect(self._poll_foreground)

        # Animated ellipsis of the "идёт подсчёт…" pill (does not change its width).
        self._loading_timer = QTimer(self)
        self._loading_timer.setInterval(350)
        self._loading_timer.timeout.connect(self._on_loading_tick)

        self._place_on_screen()
        # If the user changes the display resolution / moves the primary screen
        # while HavvFrame is running (e.g. 2560x1440 -> 1920x1080), the overlay
        # must follow it: otherwise it stays a 1440p window on a 1080p screen and
        # the plates are drawn at 1440p coordinates (wrong place / clipped).
        try:
            app = QGuiApplication.instance()
            scr = QGuiApplication.primaryScreen() if app is not None else None
            if scr is not None:
                scr.geometryChanged.connect(self._on_screen_geometry_changed)
            if app is not None and hasattr(app, "primaryScreenChanged"):
                app.primaryScreenChanged.connect(self._on_screen_geometry_changed)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ props
    @property
    def cards(self) -> list[RewardCard]:
        return list(self._cards)

    @property
    def is_visible(self) -> bool:
        return bool(self.isVisible())

    @property
    def hwnd(self) -> int:
        return self._hwnd

    @property
    def exstyle(self) -> int:
        return self._exstyle

    @property
    def paint_count(self) -> int:
        return self._paint_count

    @property
    def active(self) -> bool:
        return self._active

    @property
    def focus_ok(self) -> bool:
        return self._focus_ok

    @property
    def offset_x(self) -> int:
        """Horizontal HUD offset in reference px (2560×1440, UI 100%)."""
        return self._offset_x

    @offset_x.setter
    def offset_x(self, value: int) -> None:
        self.set_offset(offset_x=int(value))

    @property
    def offset_y(self) -> int:
        """Vertical HUD offset in reference px (2560×1440, UI 100%)."""
        return self._offset_y

    @offset_y.setter
    def offset_y(self, value: int) -> None:
        self.set_offset(offset_y=int(value))

    @property
    def offsets(self) -> tuple[int, int]:
        return (self._offset_x, self._offset_y)

    @property
    def layout(self) -> Optional[ScreenLayout]:
        """Explicit layout override (``None`` = derive from cards + screen + UI scale)."""
        return self._layout

    @property
    def ui_scale(self) -> Optional[float]:
        return self._ui_scale

    # ------------------------------------------------------------------ offset / layout
    def set_offset(self, offset_x: Optional[int] = None, offset_y: Optional[int] = None) -> None:
        """Move the HUD live (reference px, 2560×1440; scaled to the screen).

        ``None`` keeps the current value of that axis.  No overlay recreation is
        needed: the new offset is applied on the next paint (and a repaint is
        requested immediately when the HUD is visible).
        """
        nx = self._offset_x if offset_x is None else int(offset_x)
        ny = self._offset_y if offset_y is None else int(offset_y)
        if nx == self._offset_x and ny == self._offset_y:
            return
        self._offset_x = nx
        self._offset_y = ny
        if self.isVisible():
            self.update()

    def set_layout(self, layout: Optional[ScreenLayout]) -> None:
        """Use an explicit layout (e.g. ``recognizer.last_layout``); ``None`` = auto."""
        self._layout = layout
        if self.isVisible():
            self.update()

    def set_ui_scale(self, ui_scale: Optional[float]) -> None:
        """Override the UI scale used for the auto layout (``None`` = EE.cfg)."""
        self._ui_scale = ui_scale
        if self.isVisible():
            self.update()

    # ------------------------------------------------------------------ screen
    def _place_on_screen(self) -> None:
        try:
            app = QGuiApplication.instance()
            scr = QGuiApplication.primaryScreen() if app is not None else None
            if scr is not None:
                geo = scr.geometry()
                if geo.width() > 0 and geo.height() > 0 and self.geometry() != geo:
                    self.setGeometry(geo)
        except Exception:  # noqa: BLE001
            pass

    def _on_screen_geometry_changed(self, *args: Any) -> None:
        """Primary screen geometry changed (resolution switch, primary change)."""
        self._place_on_screen()
        if self.isVisible():
            self.update()

    # ------------------------------------------------------------------ public API
    def set_cards(
        self,
        cards: Iterable[RewardCard],
        *,
        layout: Optional[ScreenLayout] = _UNSET,  # type: ignore[assignment]
    ) -> None:
        """Replace the displayed cards; shows/repaints the overlay (if ``auto_show``).

        Call again as quotes / inventory marks arrive — the plates update in place.
        An empty list hides the overlay.

        ``layout`` (keyword, optional): the recognizer's ``last_layout`` for
        exact columns (e.g. an auto-detected UI scale).  Omitted = keep an
        explicit layout only while its column count matches; ``None`` = auto.
        """
        new_cards = sorted(list(cards), key=lambda c: int(c.index))[:4]
        self._loading = False
        self._loading_timer.stop()
        if layout is not _UNSET:
            self._layout = layout  # type: ignore[assignment]
        elif self._layout is not None and len(self._layout.columns) != len(new_cards):
            self._layout = None
        was_active = self._active
        self._cards = new_cards
        if new_cards:
            if self._auto_show:
                self._active = True
                if not was_active:
                    self._game_hwnd = None
            self._recompute_ducats()
            self._sync_visibility()
        else:
            self._active = False
            self._ducats = {}
            self._sync_visibility()

    def update_card(self, index: int, **changes: Any) -> bool:
        """Update fields of one card (``quote=``, ``marks=``, ``status=``, ``ru_name=`` …)."""
        for pos, card in enumerate(self._cards):
            if int(card.index) == int(index):
                valid = {k: v for k, v in changes.items() if k in RewardCard.__dataclass_fields__}
                if not valid:
                    return False
                new_card = replace(card, **valid)
                self._cards[pos] = new_card
                self._recompute_ducats()
                if self.isVisible():
                    self.update()
                return True
        return False

    def set_caption(self, caption: str) -> None:
        self._caption = caption
        if self.isVisible():
            self.update()

    def show_overlay(self) -> None:
        """Show the HUD for the current cards (state machine ``on_show``)."""
        # The state machine says "the game is focused / the screen is shown":
        # clear a stale focus flag left by an alt-tab during an EARLIER screen.
        # This must happen even when no cards are loaded yet (on_show fires right
        # after ``ready``, before OCR finishes) — otherwise ``_focus_ok=False``
        # stayed stuck and every later HUD stayed hidden (live 15:33: alt-tab at
        # 15:31 -> the 125% UI screen showed no HUD at all).
        self._focus_ok = True
        self._game_hwnd = None
        if not self._cards and not self._loading:
            return
        self._active = True
        self._sync_visibility()

    def _on_loading_tick(self) -> None:
        self._loading_tick += 1
        if self._loading and not self._cards and self.isVisible():
            self.update()

    def show_loading(self, text: Optional[str] = None) -> None:
        """Show the small "HavvFrame · идёт подсчёт…" pill while OCR is running.

        Called from ``on_ready`` (the reward screen is open, cards are not read
        yet).  ``set_cards``/``clear`` replace or remove the pill.  Note: it is
        independent of ``_cards`` — ``show_overlay()`` on focus return keeps it.
        """
        if text:
            self._loading_text = text
        self._focus_ok = True
        self._game_hwnd = None
        self._loading = True
        self._active = True
        if not self._loading_timer.isActive():
            self._loading_timer.start()
        self._sync_visibility()

    def hide_overlay(self) -> None:
        """Hide the HUD and stop auto-showing until the next :meth:`set_cards`."""
        self._active = False
        self._game_hwnd = None
        self._sync_visibility()

    def clear(self) -> None:
        """Forget cards and hide the overlay."""
        self._cards = []
        self._ducats = {}
        self._active = False
        self._game_hwnd = None
        self._loading = False
        self._loading_timer.stop()
        self._sync_visibility()

    def set_focus(self, focused: bool) -> None:
        """Hide while the game is unfocused; restore on return (alt-tab)."""
        self._focus_ok = bool(focused)
        self._sync_visibility()

    # ------------------------------------------------------------------ internals
    def _recompute_ducats(self) -> None:
        self._ducats = {
            idx: card_ducats(card, self._catalog) for idx, card in enumerate(self._cards)
        }

    def _sync_visibility(self) -> None:
        want = bool(self._active and self._focus_ok and (self._cards or self._loading))
        if want:
            if not self.isVisible():
                self._place_on_screen()
                self.show()
            self.update()
            if self._fg_watch and not self._fg_timer.isActive():
                self._fg_timer.start(self._fg_poll_ms)
        else:
            if self.isVisible():
                self.hide()
            if not self._active:
                self._fg_timer.stop()
                self._game_hwnd = None

    def _poll_foreground(self) -> None:
        if not IS_WINDOWS or not self._active or not self._fg_watch:
            return
        fg = foreground_hwnd()
        if not fg:
            return
        me = self._hwnd or 0
        if fg == me:
            return
        if self._game_hwnd is None:
            if not self._focus_ok:
                return
            self._game_hwnd = fg
        if fg == self._game_hwnd:
            if not self._focus_ok:
                self.set_focus(True)
        elif self._focus_ok:
            self.set_focus(False)

    # ------------------------------------------------------------------ Qt events
    def showEvent(self, ev: Any) -> None:  # noqa: N802
        self._place_on_screen()
        super().showEvent(ev)
        try:
            self._hwnd = int(self.winId())
            if IS_WINDOWS and self._hwnd:
                self._exstyle = apply_overlay_exstyle(self._hwnd)
        except Exception:  # noqa: BLE001
            pass
        self.update()

    def paintEvent(self, ev: Any) -> None:  # noqa: N802
        self._paint_count += 1
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            if self._loading and not self._cards:
                paint_loading(
                    p, self.width(), self.height(),
                    text=self._loading_text,
                    dots=self._loading_tick % 4,
                    ui_scale=self._ui_scale,
                    offset_x=self._offset_x,
                    offset_y=self._offset_y,
                )
                return
            layout = self._layout
            if layout is not None and (
                len(layout.columns) < len(self._cards)
                or layout.width != self.width()
                or layout.height != self.height()
            ):
                layout = None
            paint_hud(
                p, self.width(), self.height(), self._cards,
                caption=self._caption,
                ducats=self._ducats,
                show_caption=self._show_caption,
                plate_height=self._plate_height,
                offset_x=self._offset_x,
                offset_y=self._offset_y,
                layout=layout,
                ui_scale=self._ui_scale,
            )
        finally:
            p.end()

    def closeEvent(self, ev: Any) -> None:  # noqa: N802
        self._fg_timer.stop()
        self._loading_timer.stop()
        self._active = False
        super().closeEvent(ev)
