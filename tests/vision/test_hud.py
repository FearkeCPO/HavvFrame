"""HUD unit tests (offscreen): pure display helpers, widget visibility, rendering."""
from __future__ import annotations

import os

# HUD widget tests must never pop a real window on the user's desktop.  Only this
# module forces the offscreen Qt platform and restores the previous value when the
# module-scoped QApplication is shut down (see ``qapp`` below).
_PREV_QT_PLATFORM = os.environ.get("QT_QPA_PLATFORM")
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from dataclasses import replace  # noqa: E402

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PIL import Image  # noqa: E402

from havvframe.core.models import ItemMarks, PriceQuote, RewardCard  # noqa: E402
from havvframe.overlay.hud import (  # noqa: E402
    WS_EX_APPWINDOW,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    HudOverlay,
    card_badge,
    card_ducats,
    card_ducats_text,
    card_heading,
    card_marks_lines,
    card_marks_total,
    exstyle_checks,
    marks_color,
    price_parts,
    render_hud_image,
    save_hud_image,
)
from havvframe.vision.screen import REF_PLATE_HEIGHT, ScreenLayout  # noqa: E402
from _vision_fixtures import FIXTURES_DIR  # noqa: E402

GYRE_ID = "6939aa455d9ebda239125d29"
GYRE_NAME = "Джайра Прайм: Система (Чертеж)"


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    created = QApplication.instance() is None
    app = QApplication.instance() or QApplication(["pytest-hud"])
    yield app
    # Tear the offscreen QApplication down and restore the platform env so a later
    # test module (e.g. UI tests in a full `pytest tests` run) is not affected.
    if created:
        try:
            app.quit()
            app.shutdown()
        except Exception:  # noqa: BLE001
            pass
    if _PREV_QT_PLATFORM is None:
        os.environ.pop("QT_QPA_PLATFORM", None)
    else:
        os.environ["QT_QPA_PLATFORM"] = _PREV_QT_PLATFORM


class _FakeCatalog:
    def __init__(self, ducats=None):
        self._d = {GYRE_ID: 15} if ducats is None else ducats
        self.calls = 0

    def get_item(self, item_id):
        self.calls += 1
        if item_id not in self._d:
            return None
        return {"id": item_id, "ducats": self._d[item_id]}


def _q(**kw) -> PriceQuote:
    base = {"item_id": GYRE_ID, "available": True, "platinum": 42, "per_trade": 1,
            "unit_price": 42.0, "seller_status": "online", "quantity": 3, "fetched_at": 1, "stale": False, "error": None}
    base.update(kw)
    return PriceQuote(**base)


def make_cards() -> list[RewardCard]:
    """Four cards covering: price + 2 marks + local, unavailable, pending, ambiguous."""
    return [
        RewardCard(
            index=0, raw_text="Чертёж: Джайра Прайм: Система", item_id=GYRE_ID,
            slug="gyre_prime_systems_blueprint", ru_name=GYRE_NAME, status="ok",
            score=100.0, margin=100.0, quote=_q(), is_local_player=True,
            marks=ItemMarks(
                owned=True, owned_count=2, owned_label="Уже есть: 2 шт. (чертёж)",
                in_foundry=True, foundry_label="В кузнице",
                summary_lines=["Уже есть: 2 шт. (чертёж)", "В кузнице"],
            ),
            candidates=[{"item_id": GYRE_ID, "ru_name": GYRE_NAME, "ducats": 15}],
        ),
        RewardCard(
            index=1, raw_text="Чертёж: Форма", item_id="__special_forma_blueprint",
            slug=None, ru_name="Чертёж: Форма", status="ok", score=100.0, margin=100.0,
            quote=PriceQuote(item_id="__special_forma_blueprint", available=False, error="no market slug"),
            candidates=[{"item_id": "__special_forma_blueprint", "ru_name": "Чертёж: Форма", "ducats": None}],
        ),
        RewardCard(
            index=2, raw_text="Чертёж: Акбронко Прайм", item_id="54a73e65e779893a797fff22",
            slug="akbronco_prime_blueprint", ru_name="Акбронко Прайм (Чертеж)", status="ok",
            score=97.0, margin=12.0, quote=None,
            candidates=[{"item_id": "54a73e65e779893a797fff22", "ru_name": "Акбронко Прайм (Чертеж)", "ducats": 15}],
        ),
        RewardCard(
            index=3, raw_text="Чертёж: Брэйтон Прйм", item_id="54a73e65e779893a797fff33",
            slug="braton_prime_blueprint", ru_name="Брэйтон Прайм (Чертеж)", status="ambiguous",
            score=84.0, margin=2.1,
            candidates=[{"item_id": "54a73e65e779893a797fff33", "ru_name": "Брэйтон Прайм (Чертеж)", "ducats": 25}],
        ),
    ]


# --------------------------------------------------------------------------- pure helpers
def test_price_parts_all_states():
    ok = RewardCard(index=0, status="ok", quote=_q())
    assert price_parts(ok) == ("42", "плат.", "типичная online", "price")

    multi = RewardCard(index=0, status="ok", quote=_q(platinum=30, per_trade=3, unit_price=10.0))
    assert price_parts(multi) == ("30", "плат. / 3 шт.", "типичная online", "price")

    stale = RewardCard(index=0, status="ok", quote=_q(stale=True))
    assert price_parts(stale)[2] == "типичная online · кэш"

    demo = RewardCard(index=0, status="ok", quote=_q(error="demo"))
    assert price_parts(demo) == ("42", "плат.", "демо-цена", "price")

    no_online = RewardCard(index=0, status="ok", quote=_q(available=False, platinum=None, error=None))
    assert price_parts(no_online) == ("нет online", "", "", "unavailable")

    no_slug = RewardCard(index=0, status="ok", quote=_q(available=False, platinum=None, error="no market slug"))
    assert price_parts(no_slug) == ("не продаётся", "", "", "unavailable")

    err = RewardCard(index=0, status="ok", quote=_q(available=False, platinum=None, error="timeout"))
    assert price_parts(err) == ("?", "timeout", "", "error")

    pending_quote = RewardCard(index=0, status="ok", quote=None)
    assert price_parts(pending_quote) == ("уточняется…", "", "", "pending")
    pending_card = RewardCard(index=0, status="pending")
    assert price_parts(pending_card) == ("уточняется…", "", "", "pending")

    for status in ("ambiguous", "unknown"):
        assert price_parts(RewardCard(index=0, status=status, quote=_q())) == ("?", "", "", "unknown")


def test_heading_and_badge():
    assert card_heading(make_cards()[0]) == GYRE_NAME
    assert card_heading(RewardCard(index=0, status="ok", ru_name="X")) == "X"
    assert card_heading(RewardCard(index=0, status="unknown", raw_text="Чертёж: ???")) == "Чертёж: ???"
    # 0.3.9: an ambiguous match is only a guess -> marked with ≈
    assert card_heading(RewardCard(index=0, status="ambiguous", ru_name="Парис Прайм (Чертеж)")) == "≈ Парис Прайм (Чертеж)"
    assert card_heading(RewardCard(index=0, status="ambiguous")) == "—"
    assert card_heading(RewardCard(index=0, status="unknown")) == "—"

    cards = make_cards()
    assert card_badge(cards[0]) == "ВЫ"        # local player wins over everything
    assert card_badge(cards[1]) == ""
    assert card_badge(cards[2]) == ""          # ok, no quote yet -> pending price, no badge
    assert card_badge(cards[3]) == "?"         # ambiguous
    assert card_badge(RewardCard(index=0, status="unknown")) == "?"
    assert card_badge(RewardCard(index=0, status="ok", is_local_player=True)) == "ВЫ"


def test_marks_helpers():
    m = ItemMarks(summary_lines=["Уже есть: 2 шт.", "В кузнице", "Освоено"])
    card = RewardCard(index=0, status="ok", marks=m)
    assert card_marks_lines(card, limit=2) == ["Уже есть: 2 шт.", "В кузнице"]
    assert card_marks_lines(card, limit=5) == ["Уже есть: 2 шт.", "В кузнице", "Освоено"]
    assert card_marks_total(card) == 3
    assert card_marks_lines(RewardCard(index=0, marks=None)) == []
    assert card_marks_total(RewardCard(index=0)) == 0

    fallback = ItemMarks(owned_label="Уже есть: 1 шт.", foundry_label="В кузнице", mastered=True, mastery_label="Освоено")
    c2 = RewardCard(index=0, marks=fallback)
    assert card_marks_lines(c2, limit=2) == ["Уже есть: 1 шт.", "В кузнице"]
    assert card_marks_total(c2) == 3

    # 0.8.0 "Warframe UI" semantics: GREEN #8fc39c / AMBER #d9b877 / BLUE #8fb3d9.
    assert marks_color("Уже есть: 2 шт. (чертёж)") == (143, 195, 156, 250)
    assert marks_color("В кузнице") == (217, 184, 119, 250)
    assert marks_color("Не хватает 2 из 4: X") == (143, 179, 217, 250)
    assert marks_color("Сет собран") == (143, 179, 217, 250)
    assert marks_color("Освоено (30/30)") == (143, 195, 156, 250)


def test_marks_lines_are_shortened_for_plate():
    long_marks = ItemMarks(
        summary_lines=[
            "Уже есть: 2 шт. (чертёж)",
            "Не хватает для сета (2 из 4): Джайра Прайм (Чертеж), Джайра Прайм: Каркас (Чертеж)",
            "В кузнице: Джайра Прайм (Чертеж)",
        ]
    )
    c3 = RewardCard(index=0, marks=long_marks)
    assert card_marks_lines(c3, limit=2) == ["Уже есть: 2 шт. (чертёж)", "Не хватает для сета: 2 из 4"]
    assert card_marks_total(c3) == 3
    foundry_line = ItemMarks(summary_lines=["В кузнице: Джайра Прайм (Чертеж)"])
    assert card_marks_lines(RewardCard(index=0, marks=foundry_line)) == ["В кузнице"]
    almost = ItemMarks(summary_lines=["Сет почти собран; в кузнице: X"])
    assert card_marks_lines(RewardCard(index=0, marks=almost)) == ["Сет почти собран"]


def test_ducats_lookup_and_text():
    card = make_cards()[0]
    assert card_ducats(card, _FakeCatalog()) == 15
    # No catalog: candidates supply the ducats.
    assert card_ducats(card) == 15
    # Ambiguous cards must not show a price/ducats row.
    assert card_ducats(make_cards()[3], _FakeCatalog()) is None
    assert card_ducats(RewardCard(index=0, status="ok", item_id="missing"), _FakeCatalog()) is None

    # 0.8.1: no "◆" glyph in the string — paint_hud draws the diamond itself.
    assert card_ducats_text(card, 15) == "15 дукатов"
    assert card_ducats_text(card, 0) == "без дукатов"
    assert card_ducats_text(card, None) == "дукаты: —"
    assert card_ducats_text(make_cards()[3], 15) == ""
    assert card_ducats_text(make_cards()[2], 15) == "15 дукатов"
    for text in ("15 дукатов", "без дукатов", "дукаты: —"):
        assert "◆" not in text


def test_exstyle_checks():
    style = WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
    checks = exstyle_checks(style)
    assert checks == {
        "WS_EX_TRANSPARENT": True, "WS_EX_LAYERED": True, "WS_EX_NOACTIVATE": True,
        "WS_EX_TOOLWINDOW": True, "WS_EX_TOPMOST": True, "WS_EX_APPWINDOW_absent": True,
    }
    assert style == 0x080800A8  # the value observed for the PoC overlay
    bare = exstyle_checks(WS_EX_APPWINDOW)
    assert not any(bare.values())


# --------------------------------------------------------------------------- widget lifecycle
def test_widget_set_cards_show_hide_focus(qapp):
    overlay = HudOverlay(catalog=_FakeCatalog(), auto_show=True, foreground_watch=False)
    cards = make_cards()
    try:
        assert not overlay.is_visible
        overlay.set_cards(cards)
        qapp.processEvents()
        assert overlay.is_visible
        assert len(overlay.cards) == 4 and overlay.cards[0].ru_name == GYRE_NAME
        assert overlay.paint_count >= 1
        assert overlay._ducats[0] == 15

        overlay.hide_overlay()
        qapp.processEvents()
        assert not overlay.is_visible

        # auto_show: a fresh set_cards brings the HUD back.
        overlay.set_cards(cards)
        qapp.processEvents()
        assert overlay.is_visible

        # alt-tab: focus loss hides; focus return restores while the screen is active.
        overlay.set_focus(False)
        qapp.processEvents()
        assert not overlay.is_visible
        overlay.set_focus(True)
        qapp.processEvents()
        assert overlay.is_visible

        # A card update while unfocused must not pop the HUD over another window.
        overlay.set_focus(False)
        overlay.set_cards(make_cards())
        qapp.processEvents()
        assert not overlay.is_visible
        overlay.set_focus(True)
        qapp.processEvents()
        assert overlay.is_visible

        # Empty cards hide and show_overlay cannot resurrect an empty HUD.
        overlay.set_cards([])
        qapp.processEvents()
        assert not overlay.is_visible
        overlay.show_overlay()
        qapp.processEvents()
        assert not overlay.is_visible and overlay.cards == []
        assert not overlay.active
    finally:
        overlay.close()


def test_widget_auto_show_false_for_state_machine_integration(qapp):
    overlay = HudOverlay(catalog=_FakeCatalog(), auto_show=False, foreground_watch=False)
    cards = make_cards()
    try:
        overlay.set_cards(cards)
        qapp.processEvents()
        assert not overlay.is_visible, "auto_show=False: cards alone must not show the HUD"
        assert overlay.cards == cards

        overlay.show_overlay()  # state machine on_show
        qapp.processEvents()
        assert overlay.is_visible

        overlay.update_card(0, quote=_q(platinum=7), status="ok")
        qapp.processEvents()
        assert overlay.is_visible and overlay.cards[0].quote.platinum == 7

        overlay.hide_overlay()  # state machine on_hide / close
        qapp.processEvents()
        assert not overlay.is_visible

        overlay.set_cards(cards)  # update while hidden: stays hidden until show_overlay()
        qapp.processEvents()
        assert not overlay.is_visible
        overlay.show_overlay()
        qapp.processEvents()
        assert overlay.is_visible
    finally:
        overlay.close()


def test_update_card_marks_and_validation(qapp):
    overlay = HudOverlay(catalog=_FakeCatalog(), foreground_watch=False)
    pending = [replace(c, quote=None, marks=None, status="ok") for c in make_cards()]
    try:
        overlay.set_cards(pending)
        qapp.processEvents()
        before = overlay.paint_count
        marks = ItemMarks(owned=True, owned_count=1, summary_lines=["Уже есть: 1 шт."])
        assert overlay.update_card(0, marks=marks) is True
        assert overlay.update_card(99, marks=marks) is False
        assert overlay.update_card(0, nonexistent_field=1) is False
        qapp.processEvents()
        assert overlay.paint_count > before
        assert overlay.cards[0].marks is marks
        # Original input card object is not mutated (replace semantics).
        assert pending[0].marks is None

        overlay.set_caption("новый заголовок")
        qapp.processEvents()
        assert overlay._caption == "новый заголовок"
        overlay.clear()
        qapp.processEvents()
        assert overlay.cards == [] and not overlay.is_visible
    finally:
        overlay.close()


# --------------------------------------------------------------------------- rendering
def _to_pil(qimage, tmp_path, name="hud.png") -> Image.Image:
    out = tmp_path / name
    assert qimage.save(str(out), "PNG")
    return Image.open(out).convert("RGBA")


def test_palette_is_cold_graphite_with_restrained_gold():
    """0.8.0 "Warframe UI": the HUD palette follows the theme tokens (cold base, muted gold)."""
    from havvframe.overlay.hud import PALETTE
    from havvframe.ui import theme

    def rgb(hex_value: str) -> tuple[int, int, int]:
        return tuple(int(hex_value[i:i + 2], 16) for i in (1, 3, 5))

    # Cold graphite base: BG #0a0e14 -> blue-dominant, still translucent-ish.
    r, g, b, a = PALETTE["plate_bg"]
    assert (r, g, b) == rgb(theme.BG) == (10, 14, 20)
    assert b > g > r and 200 <= a <= 245
    assert PALETTE["border"][:3] == rgb(theme.GOLD_DIM)  # lighter than BORDER_GOLD for the game backdrop
    assert PALETTE["divider"][:3] == rgb(theme.BORDER)
    assert PALETTE["accent"][:3] == rgb(theme.GOLD)
    assert PALETTE["gold_bright"][:3] == rgb(theme.GOLD_BRIGHT)
    assert PALETTE["text"][:3] == rgb(theme.TEXT)
    assert PALETTE["text_dim"][:3] == rgb(theme.TEXT_DIM)
    assert PALETTE["text_muted"][:3] == rgb(theme.TEXT_MUTED)
    for key, token in (("green", theme.GREEN), ("amber", theme.AMBER), ("blue", theme.BLUE),
                       ("error", theme.RED), ("teal", theme.CYAN)):
        assert PALETTE[key][:3] == rgb(token), f"{key} must use the {token} theme token"
    # No warm "Orokin" cream / saturated yellow left in the old roles.
    assert PALETTE["gold"] != (255, 208, 116, 255)
    assert PALETTE["text"] != (246, 238, 220, 250)


def test_transparent_render_has_dark_plates_gold_border_and_text(qapp, tmp_path):
    cards = make_cards()
    qimg = render_hud_image(2560, 1440, cards, caption="HavvFrame · тест", ducats={0: 15, 1: None, 2: 15})
    img = _to_pil(qimg, tmp_path)
    arr = np.asarray(img)
    assert arr.shape == (1440, 2560, 4)
    layout = ScreenLayout.for_size(2560, 1440)
    x, y, w, h = layout.plate_rect(0)
    # Plate interior: dark and mostly opaque; outside the plates: fully transparent.
    interior = arr[y + 40:y + 55, x + 40:x + 260]
    assert interior[..., 3].mean() > 180
    assert interior[..., :3].mean() < 80
    assert arr[50, 50, 3] == 0
    assert arr[1400, 2500, 3] == 0
    # 0.8.0 "Warframe UI": square corners (radius 0) -> the frame reaches the exact
    # plate corner; the old 10 px rounded plates left the corner pixel transparent.
    assert arr[y, x, 3] > 120 and arr[y, x + w - 1, 3] > 120, "plates must have square corners"
    assert arr[y + h - 1, x, 3] > 120 and arr[y + h - 1, x + w - 1, 3] > 120
    # 1 px muted-gold hairline frame (GOLD_DIM, not the old saturated #ccac68 / 1.6 px).
    top_border = arr[y, x + w // 2].astype(int)
    assert top_border[3] > 150
    assert 100 <= top_border[0] <= 190 and top_border[0] - top_border[2] >= 25
    # 2 px GOLD accent bar inside the left frame; cold graphite body right after it.
    for dx in (1, 2):
        bar_px = arr[y + 60, x + dx].astype(int)
        assert bar_px[0] > 160 and bar_px[1] > 140 and bar_px[0] - bar_px[2] > 40, "2 px GOLD left bar expected"
    body_px = arr[y + 60, x + 6].astype(int)
    assert body_px[2] > body_px[0] and body_px[3] > 180, "cold graphite body (blue > red) expected"
    # Muted warm gold accents (bar/price/badge) and off-white name text exist in the plate band.
    band = arr[y:y + h, x:x + w]
    rgb16 = band[..., :3].astype(np.int16)
    gold = (rgb16[..., 0] > 140) & (rgb16[..., 1] > 120) & (rgb16[..., 0] - rgb16[..., 2] > 30) & (band[..., 3] > 160)
    bright = (rgb16.min(axis=2) > 190) & (band[..., 3] > 180)
    assert int(gold.sum()) > 500, "gold border/price pixels expected"
    assert int(bright.sum()) > 300, "light text pixels expected"
    # "ВЫ" badge: dark square box with a thin gold hairline + gold text — no gold fill chip.
    # Card 0 has the local-player badge at the top-right (right inset 12 px, top y+9).
    badge_inner = arr[y + 11, x + w - 22]
    badge_top = arr[y + 9, x + w - 22].astype(int)
    assert int(badge_inner[:3].max()) < 80, "ВЫ badge must be dark, not a gold-yellow fill"
    assert badge_top[0] > 150 and badge_top[0] - badge_top[2] > 30, "thin gold badge hairline expected"
    # All four plates exist (dark interior in each column).
    for i in range(4):
        px, py, pw, ph = layout.plate_rect(i)
        assert arr[py + 44:py + 54, px + 50:px + 250, 3].mean() > 150, f"plate {i} not painted"


def test_render_pending_vs_priced_and_marks_differ(qapp, tmp_path):
    cards = make_cards()
    priced = _to_pil(render_hud_image(2560, 1440, cards, caption="c"), tmp_path, "priced.png")
    pending_cards = [replace(c, quote=None, marks=None) for c in cards]
    pending = _to_pil(render_hud_image(2560, 1440, pending_cards, caption="c"), tmp_path, "pending.png")
    layout = ScreenLayout.for_size(2560, 1440)
    x, y, w, h = layout.plate_rect(0)
    roi_p = np.asarray(priced, dtype=np.int16)[y:y + h, x:x + w]
    roi_q = np.asarray(pending, dtype=np.int16)[y:y + h, x:x + w]
    diff = np.abs(roi_p - roi_q).mean()
    assert diff > 4.0, "price + marks must visibly change the plate"

    # Marks-only change: only the marks strip should differ when only marks are added.
    no_marks = [replace(c, marks=None) for c in cards]
    nm = _to_pil(render_hud_image(2560, 1440, no_marks, caption="c"), tmp_path, "nomarks.png")
    roi_m = np.asarray(nm, dtype=np.int16)[y:y + h, x:x + w]
    assert np.abs(roi_p - roi_m).mean() > 1.0
    # Price row region (top ~75 px) must be identical for same quotes.
    assert np.abs(roi_p[:74] - roi_m[:74]).max() == 0
    # Marks strip (below the ducats line) differs.
    assert np.abs(roi_p[82:] - roi_m[82:]).mean() > 2.0


def test_render_over_fixture_background_composite(qapp, tmp_path):
    bg = Image.open(FIXTURES_DIR / "reward_user_0324.png").convert("RGB")
    cards = make_cards()
    out = tmp_path / "composite.png"
    written = save_hud_image(
        out, 2560, 1440, cards, background=bg, caption="HavvFrame · composite",
        ducats={0: 15, 1: None, 2: 15},
    )
    assert written == out and out.exists()
    comp = np.asarray(Image.open(out).convert("RGB"), dtype=np.int16)
    base = np.asarray(bg, dtype=np.int16)
    assert comp.shape == base.shape == (1440, 2560, 3)
    # Far from the plates the screenshot is untouched.
    assert np.abs(comp[:400, :400] - base[:400, :400]).max() <= 2
    layout = ScreenLayout.for_size(2560, 1440)
    for i in range(4):
        x, y, w, h = layout.plate_rect(i)
        roi_diff = np.abs(comp[y + 20:y + h - 10, x + 30:x + w - 30] - base[y + 20:y + h - 10, x + 30:x + w - 30]).mean()
        assert roi_diff > 2.0, f"plate {i} was not composited over the fixture"
    # The fixture screenshot is also accepted as a path.
    out2 = tmp_path / "composite_path.png"
    save_hud_image(out2, 2560, 1440, cards, background=FIXTURES_DIR / "reward_user_0324.png")
    assert out2.exists()


def test_render_scaled_resolution(qapp, tmp_path):
    """A 1920x1080 render scales the plates with the screen (16:9 supported)."""
    cards = make_cards()
    img = _to_pil(render_hud_image(1920, 1080, cards, caption="c"), tmp_path, "hd.png")
    assert img.size == (1920, 1080)
    arr = np.asarray(img)
    layout = ScreenLayout.for_size(1920, 1080)
    x, y, w, h = layout.plate_rect(0)
    assert arr[y + 25:y + 45, x + 30:x + 200, 3].mean() > 150
    assert arr[700, 100, 3] == 0


def test_render_ducat_marker_is_a_drawn_diamond(qapp, tmp_path):
    """0.8.1: the ducat marker is a painted 5 px diamond, not the '◆' glyph (tofu risk)."""
    img = _to_pil(
        render_hud_image(2560, 1440, make_cards(), show_caption=False, ducats={0: 15, 1: None, 2: 15}),
        tmp_path, "ducats.png",
    )
    arr = np.asarray(img).astype(np.int16)
    x, y, _w, _h = ScreenLayout.for_size(2560, 1440).plate_rect(0)
    cx, mid = x + 15, y + 70  # content x (frame 1 + bar 2 + 12); ducats row centre (61 + 18 / 2)
    centre = arr[mid, cx + 2]
    assert centre[3] > 200 and centre[2] > centre[0] + 30, f"BLUE diamond centre expected, got {centre}"
    # A diamond is not a square (nor a tofu box): the corner of its 5x5 box stays plate-dark.
    corner = arr[mid - 2, cx]
    assert corner[2] < 120 and abs(int(corner[0]) - 10) < 30, "ducat marker must be a diamond, not a box"
    # The "15 дукатов" text is painted right of the marker in the same BLUE.
    row = arr[mid - 8:mid + 8, cx + 10:cx + 90]
    blue = (row[..., 2] > 150) & (row[..., 2] > row[..., 0] + 20) & (row[..., 3] > 150)
    assert int(blue.sum()) > 30, "ducat text pixels expected after the drawn diamond"
    # The helper string carries no '◆' any more — only the painted marker remains.
    assert "◆" not in card_ducats_text(make_cards()[0], 15)


def test_foreground_helpers_are_safe(qapp):
    from havvframe.overlay.hud import IS_WINDOWS, foreground_hwnd, foreground_info, window_exstyle, window_from_point

    info = foreground_info()
    assert set(info) >= {"hwnd", "pid", "name"}
    assert isinstance(info["hwnd"], int) and isinstance(info["pid"], int)
    if not IS_WINDOWS:
        assert foreground_hwnd() == 0 and window_exstyle(0) == 0 and window_from_point(0, 0) == 0
    else:
        assert isinstance(window_exstyle(0), int)
        assert isinstance(window_from_point(0, 0), int)


def test_window_rect_returns_none_without_a_window(qapp):
    import havvframe.overlay.hud as hud

    assert hud.window_rect(0) is None
    if not hud.IS_WINDOWS:
        assert hud.window_rect(4242) is None


def test_window_rect_reads_physical_rect_and_handles_errors(monkeypatch):
    import ctypes
    from ctypes import wintypes

    import havvframe.overlay.hud as hud

    calls: list[int] = []

    class _FakeUser32:
        result = 1

        def GetWindowRect(self, hwnd, rect_ptr):
            calls.append(int(hwnd.value))
            rect = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = -1920, 10, 0, 1090
            return self.result

    fake = _FakeUser32()
    monkeypatch.setattr(hud, "IS_WINDOWS", True)
    monkeypatch.setattr(hud, "_user32", fake, raising=False)
    assert hud.window_rect(4242) == (-1920, 10, 0, 1090)
    assert calls == [4242]
    assert hud.window_rect(1) == (-1920, 10, 0, 1090)
    assert calls == [4242, 1]

    fake.result = 0  # GetWindowRect failed
    assert hud.window_rect(4242) is None

    def _boom(*_args):
        raise OSError("GetWindowRect failed")

    monkeypatch.setattr(fake, "GetWindowRect", _boom)
    assert hud.window_rect(4242) is None
    assert hud.window_rect(0) is None
    assert len(calls) == 3  # hwnd=0 never reaches Win32


def test_ref_plate_geometry_constant():
    assert REF_PLATE_HEIGHT == 132
    lay = ScreenLayout.for_size(2560, 1440)
    assert lay.plate_top == 730 and lay.plate_top + REF_PLATE_HEIGHT == 862


def test_show_overlay_before_cards_resets_stale_focus_flag(qapp):
    """Alt-tab during screen A must not hide screen B's HUD forever.

    Live 15:33: alt-tab at 15:31 left ``_focus_ok=False``; the next reward screen
    fired ``on_show`` (``show_overlay()``) BEFORE OCR produced cards — it returned
    early without resetting the flag, ``set_cards`` then saw ``want=False`` and
    the HUD never appeared (and the foreground timer never started).  The error
    state must be cleared on ``show_overlay`` even with empty cards.
    """
    overlay = HudOverlay(catalog=_FakeCatalog(), auto_show=True, foreground_watch=False)
    cards = make_cards()
    try:
        overlay.set_cards(cards)
        qapp.processEvents()
        assert overlay.is_visible

        overlay.set_focus(False)  # alt-tab during screen A
        qapp.processEvents()
        assert not overlay.is_visible

        overlay.clear()  # screen A closes
        qapp.processEvents()
        overlay.show_overlay()  # screen B: state machine on_show (cards not ready yet)
        qapp.processEvents()
        assert not overlay.is_visible and overlay.cards == []

        overlay.set_cards(cards)  # OCR finished
        qapp.processEvents()
        assert overlay.is_visible, "HUD must appear on the next screen after an alt-tab"
    finally:
        overlay.close()


def test_loading_pill_shown_until_cards_arrive(qapp):
    """A small "HavvFrame · идёт подсчёт…" pill while OCR runs (before plates)."""
    overlay = HudOverlay(catalog=_FakeCatalog(), auto_show=True, foreground_watch=False)
    cards = make_cards()
    try:
        overlay.show_loading()
        qapp.processEvents()
        assert overlay.is_visible and overlay.cards == []
        assert overlay._loading is True

        overlay.set_cards(cards)  # OCR done -> plates replace the pill
        qapp.processEvents()
        assert overlay.is_visible and len(overlay.cards) == len(cards)
        assert overlay._loading is False

        overlay.clear()
        qapp.processEvents()
        assert not overlay.is_visible and overlay._loading is False
    finally:
        overlay.close()


def test_loading_pill_is_kept_after_focus_loss_and_show_overlay(qapp):
    overlay = HudOverlay(catalog=_FakeCatalog(), auto_show=True, foreground_watch=False)
    try:
        overlay.show_loading()
        qapp.processEvents()
        assert overlay.is_visible
        overlay.set_focus(False)  # alt-tab while OCR runs
        qapp.processEvents()
        assert not overlay.is_visible
        overlay.show_overlay()  # focus returned: no cards yet, but the pill stays
        qapp.processEvents()
        assert overlay.is_visible
    finally:
        overlay.close()


def test_paint_loading_draws_a_pill(qapp):
    import numpy as np
    from PySide6.QtGui import QImage, QPainter

    from havvframe.overlay.hud import paint_loading

    img = QImage(1920, 1080, QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    try:
        paint_loading(p, 1920, 1080, dots=2)
    finally:
        p.end()
    arr = np.frombuffer(bytes(img.constBits()), dtype=np.uint8).reshape(1080, 1920, 4)
    alpha = arr[:, :, 3]
    # the pill sits in the plate area, centred horizontally around x=960, y~547+
    band = alpha[530:640, 700:1220]
    assert band.max() > 0, "loading pill was not painted"
    assert band[:10, :10].max() == 0, "nothing must be drawn in the corner of the band"
    # 0.8.1: rectangular status plate (radius 0), not the old rounded pill.
    ys, xs = np.where(band > 0)
    top, left = int(ys.min()) + 530, int(xs.min()) + 700
    assert alpha[top, left] > 0 and alpha[top, left + 6] > 0, "loading plate must have square corners"
    assert alpha[top + 4, left] > 0, "loading plate must have a square left edge"
    # thin muted-gold hairline at the top edge + cold graphite body inside
    edge = img.pixelColor(left + 20, top)
    body = img.pixelColor(left + 40, top + 5)
    assert edge.red() > edge.blue() + 20, "loading plate needs a gold hairline frame"
    assert body.blue() > body.red() and body.blue() < 90, "loading plate body must be cold graphite"
