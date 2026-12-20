"""Reward screen state machine: live log -> 3 screens, pools, deadlines, alt-tab."""
from __future__ import annotations

import pytest

from havvframe.game.ee_log import EELogEvent, parse_ee_line
from havvframe.game.state_machine import IDLE, OPEN, READY, RewardStateMachine
from _vision_fixtures import live_events, live_screens  # noqa: F401  (pytest fixtures)

UID_STYANAX_B = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"
UID_STYANAX_D = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeDBronze"
UID_KULLERVO_C = "/Lotus/Types/Game/Projections/T2VoidProjectionKullervoPrimeCPlatinum"
UID_CITRINE_D = "/Lotus/Types/Game/Projections/T2VoidProjectionCitrinePrimeDBronze"
UID_OCTAVIA_A = "/Lotus/Types/Game/Projections/T2VoidProjectionOctaviaPrimeABronze"
UID_GYRE_A = "/Lotus/Types/Game/Projections/T2VoidProjectionGyrePrimeABronze"
UID_GYRE_E = "/Lotus/Types/Game/Projections/T2VoidProjectionGyrePrimeEBronze"
UID_BOLTOR_A = "/Lotus/Types/Game/Projections/T2VoidProjectionBoltorPrimeAPlatinum"
UID_CITRINE_C = "/Lotus/Types/Game/Projections/T2VoidProjectionCitrinePrimeCBronze"
UID_KULLERVO_C_B = "/Lotus/Types/Game/Projections/T2VoidProjectionKullervoPrimeCBronze"


def _recorder():
    calls = {"ready": [], "show": 0, "hide": 0, "close": 0}

    def on_ready(pool, local):
        calls["ready"].append((list(pool), local))

    sm = RewardStateMachine(
        on_ready=on_ready,
        on_show=lambda: calls.__setitem__("show", calls["show"] + 1),
        on_hide=lambda: calls.__setitem__("hide", calls["hide"] + 1),
        on_close=lambda: calls.__setitem__("close", calls["close"] + 1),
    )
    return sm, calls


# --------------------------------------------------------------------------- live session
def test_live_log_three_screens(live_events, live_screens):
    assert live_screens["final_state"] == IDLE
    pools = live_screens["pools"]
    locals_ = live_screens["locals"]
    assert len(pools) == 3
    assert pools[0] == [UID_STYANAX_B, UID_STYANAX_D, UID_KULLERVO_C, UID_CITRINE_D]
    # Screen 2 had GyrePrimeA loaded twice; the pool is deduplicated.
    assert pools[1] == [UID_OCTAVIA_A, UID_GYRE_A, UID_GYRE_E]
    assert pools[2] == [UID_STYANAX_B, UID_BOLTOR_A, UID_CITRINE_C, UID_KULLERVO_C_B]
    assert locals_ == [
        "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint",
        "/Lotus/StoreItems/Types/Recipes/Weapons/WeaponParts/CorinthPrimeReceiver",
        "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint",
    ]
    assert live_screens["closes"] == 3, "exactly one close callback per screen (markers deduped)"
    # Alt-tab in the live log: screen 1 loses/regains focus twice, screen 3 twice.
    assert live_screens["shows"] == live_screens["hides"] == 6
    assert live_screens["shows"] >= 4, "HUD restored after focus returns while the screen is still open"


def test_live_screen3_premature_countdown_does_not_close():
    """The early 'Countdown timer expired' at 11051.220 (before Got rewards) is ignored."""
    sm, calls = _recorder()
    sm.handle_event(parse_ee_line("11046.218 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreen - PostMigration: 0"), now=11046.218)
    sm.handle_event(parse_ee_line("11046.429 Sys [Info]: VoidProjections: local player gets reward /Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"), now=11046.429)
    sm.handle_event(parse_ee_line("11051.220 Script [Info]: ProjectionsCountdown.lua: Countdown timer expired"), now=11051.220)
    sm.handle_event(parse_ee_line("11051.220 Script [Info]: ProjectionsCountdown.lua: Relic timer closed"), now=11051.220)
    assert sm.state == OPEN
    assert calls["ready"] == [] and calls["close"] == 0 and calls["hide"] == 0
    sm.handle_event(parse_ee_line("11061.659 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=11061.659)
    assert sm.state == READY
    assert len(calls["ready"]) == 1
    assert calls["show"] == 1
    assert sm.relic_uids == []


def test_live_sequence_alt_tab_show_hide_counts():
    """Synthetic walk through screen 1 timing: show -> focus lost -> show -> close."""
    sm, calls = _recorder()
    sm.handle_event(parse_ee_line("0.000 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI"), now=0.0)
    sm.handle_event(parse_ee_line("0.020 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"), now=0.020)
    assert sm.state == OPEN
    sm.handle_event(parse_ee_line("0.406 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=0.406)
    assert sm.state == READY and sm.visible and calls["show"] == 1
    sm.handle_event(parse_ee_line("4.233 Sys [Info]: WM_ACTIVATEAPP 0"), now=4.233)
    assert sm.state == READY and not sm.visible and calls["hide"] == 1
    sm.handle_event(parse_ee_line("8.370 Sys [Info]: WM_ACTIVATEAPP 1"), now=8.370)
    assert sm.state == READY and sm.visible and calls["show"] == 2
    sm.handle_event(parse_ee_line("15.405 Script [Info]: ProjectionRewardChoice.lua: Relic reward screen shut down"), now=15.405)
    assert sm.state == IDLE and not sm.visible
    assert calls["hide"] == 2 and calls["close"] == 1
    # Later duplicates / EndSession / focus events in IDLE must not trigger callbacks.
    sm.handle_event(parse_ee_line("15.450 Script [Info]: EndOfMatch.lua: Initialize"), now=15.450)
    sm.handle_event(parse_ee_line("32.000 Net [Info]: MatchingService::EndSession"), now=32.0)
    sm.handle_event(parse_ee_line("50.000 Sys [Info]: WM_ACTIVATEAPP 1"), now=50.0)
    assert calls["close"] == 1 and calls["hide"] == 2 and calls["show"] == 2


# --------------------------------------------------------------------------- timeouts
def test_open_without_ready_times_out():
    sm, calls = _recorder()
    sm.handle_event(parse_ee_line("0.000 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI"), now=0.0)
    sm.handle_event(parse_ee_line("0.020 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"), now=0.02)
    assert sm.state == OPEN
    assert sm.tick(now=19.9) == OPEN
    assert sm.tick(now=20.1) == IDLE
    assert calls["ready"] == [] and calls["close"] == 0 and calls["hide"] == 0


def test_spurious_end_of_match_while_open_keeps_pool():
    """Live 2026-12-20: endless/Requiem fissures spam EndOfMatch mid-mission.

    While OPEN (reward screen initialising) it must neither close nor clear the
    relic pool; a later ready then still uses the full pool.
    """
    sm, calls = _recorder()
    uid = "/Lotus/Types/Game/Projections/T3VoidProjectionXakuPrimeDBronze"
    sm.handle_event(EELogEvent("relic_uid", "", uid), now=1.0)
    sm.handle_event(parse_ee_line("2.000 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreen - PostMigration: 0"), now=2.0)
    sm.handle_event(parse_ee_line("2.010 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"), now=2.01)
    assert sm.state == OPEN
    sm.handle_event(parse_ee_line("15.000 Script [Info]: EndOfMatch.lua: Initialize"), now=15.0)
    assert sm.state == OPEN and sm.relic_uids == [uid]
    assert calls["close"] == 0 and calls["hide"] == 0
    sm.handle_event(parse_ee_line("16.000 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=16.0)
    assert sm.state == READY
    assert calls["ready"] == [([uid], None)]
    assert calls["show"] == 1 and calls["close"] == 0


def test_end_of_match_does_not_close_ready_screen():
    """EndOfMatch is spammed mid-mission in endless/Requiem fissures (live 2026-12-20).

    It must not hide a READY HUD; the dedicated close marker / 15.8 s deadline do that.
    """
    sm, calls = _recorder()
    sm.handle_event(parse_ee_line("0.000 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI"), now=0.0)
    sm.handle_event(parse_ee_line("1.000 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=1.0)
    assert sm.state == READY and sm.visible
    sm.handle_event(parse_ee_line("16.020 Script [Info]: EndOfMatch.lua: Initialize"), now=16.02)
    assert sm.state == READY and sm.visible
    assert calls["close"] == 0 and calls["hide"] == 0
    sm.handle_event(parse_ee_line("16.030 Script [Info]: ProjectionRewardChoice.lua: Relic reward screen shut down"), now=16.03)
    assert sm.state == IDLE and not sm.visible
    assert calls["close"] == 1 and calls["hide"] == 1
    assert sm.relic_uids == []


def test_ready_deadline_is_15_8_seconds():
    sm, calls = _recorder()
    sm.handle_event(parse_ee_line("0.000 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI"), now=0.0)
    sm.handle_event(parse_ee_line("1.000 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=1.0)
    assert sm.state == READY and sm.deadline == pytest.approx(16.8)
    assert sm.tick(now=16.7) == READY and sm.visible
    assert sm.tick(now=16.9) == IDLE
    assert not sm.visible
    assert calls["close"] == 1 and calls["hide"] == 1
    assert sm.relic_uids == [] and sm.local_reward is None
    # No further close on later events.
    sm.handle_event(parse_ee_line("20.000 Script [Info]: EndOfMatch.lua: Initialize"), now=20.0)
    assert calls["close"] == 1


def test_ready_deadline_not_hit_before_15000ms_timer_expiry():
    """A normal 15.0 s screen closes by marker, not by the safety deadline."""
    sm, calls = _recorder()
    sm.handle_event(parse_ee_line("10512.350 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"), now=10512.350)
    sm.handle_event(parse_ee_line("10512.736 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=10512.736)
    sm.handle_event(parse_ee_line("10527.735 Script [Info]: ProjectionRewardChoice.lua: Relic reward screen shut down"), now=10527.735)
    assert sm.state == IDLE
    assert calls["close"] == 1 and calls["hide"] == 1
    assert sm.tick(now=10540.0) == IDLE
    assert calls["close"] == 1


def test_ready_without_open_is_tolerated():
    sm, calls = _recorder()
    sm.handle_event(parse_ee_line("5.000 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=5.0)
    assert sm.state == READY and len(calls["ready"]) == 1 and calls["show"] == 1


# --------------------------------------------------------------------------- duplicates / reset
def test_duplicate_ready_and_close_are_debounced():
    sm, calls = _recorder()
    sm.handle_event(parse_ee_line("0.000 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI"), now=0.0)
    sm.handle_event(parse_ee_line("1.000 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=1.0)
    sm.handle_event(parse_ee_line("1.200 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=1.2)
    assert len(calls["ready"]) == 1 and calls["show"] == 1
    sm.handle_event(parse_ee_line("2.000 Script [Info]: ProjectionRewardChoice.lua: Relic reward screen shut down"), now=2.0)
    sm.handle_event(parse_ee_line("2.010 Sys [Info]: VoidProjections: CloseVoidProjectionRewardScreen"), now=2.010)
    sm.handle_event(parse_ee_line("2.020 Script [Info]: EndOfMatch.lua: Initialize"), now=2.020)
    assert sm.state == IDLE and calls["close"] == 1 and calls["hide"] == 1
    # A stray "Got rewards" right after close (within debounce) must not reopen a screen.
    sm.handle_event(parse_ee_line("2.100 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=2.100)
    assert sm.state == IDLE and len(calls["ready"]) == 1
    # After the debounce window a genuinely new ready is accepted.
    sm.handle_event(parse_ee_line("3.300 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=3.300)
    assert sm.state == READY and len(calls["ready"]) == 2


def test_open_while_ready_is_ignored():
    sm, calls = _recorder()
    sm.handle_event(parse_ee_line("0.000 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI"), now=0.0)
    sm.handle_event(parse_ee_line("1.000 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=1.0)
    t_ready = sm.t_ready
    sm.handle_event(parse_ee_line("1.050 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"), now=1.050)
    assert sm.state == READY and sm.t_ready == t_ready
    assert len(calls["ready"]) == 1 and calls["show"] == 1


def test_reset_event_closes_ready_screen():
    sm, calls = _recorder()
    sm.handle_event(EELogEvent("relic_uid", "", UID_STYANAX_B), now=0.0)
    sm.handle_event(EELogEvent("relic_uid", "", UID_CITRINE_D), now=0.1)
    sm.handle_event(EELogEvent("local_reward", "", "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"), now=0.2)
    sm.handle_event(EELogEvent("open", ""), now=0.3)
    sm.handle_event(EELogEvent("ready", ""), now=1.0)
    assert len(calls["ready"]) == 1
    pool, local = calls["ready"][0]
    assert pool == [UID_STYANAX_B, UID_CITRINE_D]
    assert local == "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"
    sm.handle_event(EELogEvent("reset", "MatchingService::EndSession"), now=2.0)
    assert sm.state == IDLE and calls["close"] == 1 and calls["hide"] == 1
    assert sm.relic_uids == [] and sm.local_reward is None
    # A reset during SCREEN_OPEN only clears the pool, no close callback.
    sm.handle_event(EELogEvent("open", ""), now=3.0)
    sm.handle_event(EELogEvent("relic_uid", "", UID_STYANAX_B), now=3.1)
    sm.handle_event(EELogEvent("reset", ""), now=3.2)
    assert sm.state == IDLE and sm.relic_uids == [] and calls["close"] == 1


# --------------------------------------------------------------------------- focus / alt-tab
def test_focus_lost_hides_and_focus_gained_restores():
    sm, calls = _recorder()
    sm.handle_event(EELogEvent("open", ""), now=0.0)
    sm.handle_event(EELogEvent("ready", ""), now=1.0)
    assert sm.visible and calls["show"] == 1
    sm.handle_event(EELogEvent("focus_lost", ""), now=2.0)
    assert sm.state == READY and not sm.visible and calls["hide"] == 1
    # Duplicate focus_lost must not hide twice.
    sm.handle_event(EELogEvent("focus_lost", ""), now=2.1)
    assert calls["hide"] == 1
    sm.handle_event(EELogEvent("focus_gained", ""), now=3.0)
    assert sm.state == READY and sm.visible and calls["show"] == 2
    # focus_gained while already visible does not re-show.
    sm.handle_event(EELogEvent("focus_gained", ""), now=3.1)
    assert calls["show"] == 2
    # Closing while unfocused: on_close fires, on_hide does not (HUD is already hidden).
    sm.handle_event(EELogEvent("focus_lost", ""), now=4.0)
    sm.handle_event(EELogEvent("close", ""), now=5.0)
    assert sm.state == IDLE and calls["close"] == 1 and calls["hide"] == 2


def test_ready_while_unfocused_does_not_show_until_focus_returns():
    sm, calls = _recorder()
    sm.handle_event(EELogEvent("open", ""), now=0.0)
    sm.handle_event(EELogEvent("focus_lost", ""), now=0.5)
    sm.handle_event(EELogEvent("ready", ""), now=1.0)
    assert sm.state == READY
    assert len(calls["ready"]) == 1, "OCR still runs while unfocused"
    assert calls["show"] == 0 and not sm.visible
    sm.handle_event(EELogEvent("focus_gained", ""), now=2.0)
    assert calls["show"] == 1 and sm.visible
    # focus_gained in IDLE never shows anything.
    sm.handle_event(EELogEvent("close", ""), now=3.0)
    sm.handle_event(EELogEvent("focus_gained", ""), now=4.0)
    assert calls["show"] == 1


def test_focus_gained_after_deadline_does_not_show():
    sm, calls = _recorder()
    sm.handle_event(EELogEvent("ready", ""), now=10.0)
    sm.handle_event(EELogEvent("focus_lost", ""), now=11.0)
    assert calls["hide"] == 1
    sm.handle_event(EELogEvent("focus_gained", ""), now=26.0)  # deadline 25.8
    assert sm.state == IDLE and not sm.visible
    assert calls["close"] == 1 and calls["show"] == 1


# --------------------------------------------------------------------------- pool
def test_relic_uid_pool_dedupes_caps_at_8_and_clears_on_close():
    sm, calls = _recorder()
    uids = [f"/Lotus/Types/Game/Projections/T2VoidProjectionTest{i}" for i in range(10)]
    for i, uid in enumerate(uids):
        sm.handle_event(EELogEvent("relic_uid", "", uid), now=float(i))
    assert sm.relic_uids == uids[-8:]
    # Duplicate uid moves nothing and does not duplicate.
    sm.handle_event(EELogEvent("relic_uid", "", uids[-1]), now=10.0)
    assert len(sm.relic_uids) == 8
    sm.handle_event(EELogEvent("open", ""), now=11.0)
    sm.handle_event(EELogEvent("ready", ""), now=12.0)
    assert calls["ready"][0][0] == uids[-8:]
    sm.handle_event(EELogEvent("close", ""), now=13.0)
    assert sm.relic_uids == []


def test_local_reward_last_value_wins_and_clears_on_close():
    sm, calls = _recorder()
    sm.handle_event(EELogEvent("local_reward", "", "/Lotus/StoreItems/Types/Recipes/Weapons/WeaponParts/CorinthPrimeReceiver"), now=1.0)
    sm.handle_event(EELogEvent("local_reward", "", "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"), now=2.0)
    sm.handle_event(EELogEvent("ready", ""), now=3.0)
    assert calls["ready"][0][1] == "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"
    sm.handle_event(EELogEvent("close", ""), now=4.0)
    assert sm.local_reward is None
    sm.handle_event(EELogEvent("ready", ""), now=6.0)
    assert calls["ready"][1][1] is None


def test_raw_string_event_is_accepted():
    sm = RewardStateMachine()
    sm.handle_event("100.000 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI", now=100.0)
    sm.handle_event("100.100 Script [Info]: ProjectionRewardChoice.lua: Got rewards", now=100.1)
    assert sm.state == READY and sm.visible
    sm.handle_event("not a marker", now=100.2)
    assert sm.state == READY
    sm.handle_event("115.000 Script [Info]: ProjectionRewardChoice.lua: Relic reward screen shut down", now=115.0)
    assert sm.state == IDLE


def test_snapshot_reflects_state():
    sm, calls = _recorder()
    sm.handle_event(EELogEvent("relic_uid", "", UID_GYRE_A), now=1.0)
    sm.handle_event(EELogEvent("open", ""), now=2.0)
    sm.handle_event(EELogEvent("ready", ""), now=3.0)
    snap = sm.snapshot()
    assert snap.state == READY and snap.focused and snap.visible
    assert snap.relic_uids == [UID_GYRE_A]
    assert snap.t_ready == 3.0 and snap.deadline == pytest.approx(18.8)
    sm.handle_event(EELogEvent("close", ""), now=4.0)
    snap2 = sm.snapshot()
    assert snap2.state == IDLE and not snap2.visible and snap2.relic_uids == []


def test_refresh_ready_extends_deadline_and_is_noop_when_idle():
    """0.3.13: a late real `Got rewards` restarts the 15.8 s READY deadline."""
    sm = RewardStateMachine(ready_timeout=15.8, clock=lambda: 100.0)
    assert sm.refresh_ready(now=100.0) is False  # IDLE -> no-op
    sm.handle_event(parse_ee_line("100.000 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"), now=100.0)
    sm.handle_event(parse_ee_line("100.400 Script [Info]: ProjectionRewardChoice.lua: Got rewards"), now=100.4)
    assert sm.state == READY and sm.deadline == 116.2
    assert sm.refresh_ready(now=110.0) is True
    assert sm.deadline == 125.8 and sm.t_ready == 110.0
    # the old deadline (116.2) no longer expires the screen
    sm.tick(now=117.0)
    assert sm.state == READY
    sm.tick(now=126.0)
    assert sm.state == IDLE


def test_rmi_does_not_start_the_open_timeout():
    """Review R2: the 20 s OPEN budget starts at the real `open`, not at the RMI."""
    sm = RewardStateMachine(open_timeout=20.0, clock=lambda: 0.0)
    sm.handle_event(parse_ee_line("0.000 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI"), now=0.0)
    assert sm.state == OPEN and sm.t_open == 0.0
    sm.handle_event(parse_ee_line("10.000 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"), now=10.0)
    assert sm.state == OPEN and sm.t_open == 10.0
    sm.tick(now=25.0)
    assert sm.state == OPEN, "15 s after the real open — no expiry yet"
    sm.tick(now=30.5)
    assert sm.state == IDLE
