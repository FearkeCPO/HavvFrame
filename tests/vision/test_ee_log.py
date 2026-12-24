"""EE.log marker parsing and EELogWatcher robustness (EOF, '!', rotation, batches)."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from havvframe.game.ee_log import (
    EELogEvent,
    EELogWatcher,
    parse_ee_line,
    read_events,
    read_recent_screen_state,
)

# Fixtures live in a uniquely named module (not conftest.py) so that a full
# `pytest tests` run never shadows tests/core or tests/market conftest modules.
from _vision_fixtures import live_events, live_log  # noqa: F401  (pytest fixtures)


def _kinds(events):
    return [e.kind for e in events]


# --------------------------------------------------------------------------- markers
@pytest.mark.parametrize(
    ("line", "kind", "uid"),
    [
        ("10512.330 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI", "open_rmi", ""),
        ("11046.218 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreen - PostMigration: 0", "open", ""),
        ("10512.350 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized", "open", ""),
        ("10512.736 Script [Info]: ProjectionRewardChoice.lua: Got rewards", "ready", ""),
        # Stage 19B: strict InventoryTest.lua open/close markers (live lines).
        ("10500.000 Script [Info]: InventoryTest.lua: InventoryTest - CurrMode: Inventory", "inventory_open", ""),
        ("10500.010 Script [Info]: InventoryTest.lua: DBG: HudVis 1", "inventory_open", ""),
        ("10500.100 Script [Info]: InventoryTest.lua: DBG: HudVis 0", "inventory_close", ""),
        ("!10500.100 Script [Info]: InventoryTest.lua: DBG: HudVis 0", "inventory_close", ""),
        # Stage 20B: strict relic screen (ThemedProjectionManager) open/close.
        ("10520.000 Script [Info]: ThemedProjectionManager.lua: PopulateInventoryGrid", "relic_open", ""),
        ("!10520.000 Script [Info]: ThemedProjectionManager.lua: PopulateInventoryGrid", "relic_open", ""),
        ("10520.100 Script [Info]: Created /Lotus/Interface/TopMenu.swf", "relic_close", ""),
        ("10520.110 Script [Info]: Created /Lotus/Interface/EpisodeStatus.swf", "relic_close", ""),
        # Only the exact PopulateInventoryGrid line opens; other projection lines and
        # other interfaces/Created screens do not.
        ("10520.010 Script [Info]: ThemedProjectionManager.lua: PopulateInventoryGridEnd", None, ""),
        ("10520.020 Script [Info]: ThemedProjectionManager.lua: LoadingComplete", None, ""),
        ("10520.030 Script [Info]: ThemedProjectionManager.lua: LoadingCompleteEnd", None, ""),
        ("10520.040 Script [Info]: ThemedProjectionManager.lua: PopulateInventoryGrid extra", None, ""),
        ("10520.050 Script [Info]: wrapper ThemedProjectionManager.lua: PopulateInventoryGrid", None, ""),
        ("10520.060 Script [Info]: Created /Lotus/Interface/ThemedProjectionManager.swf", None, ""),
        ("10520.070 Script [Info]: Created /Lotus/Interface/InventoryTest.swf", None, ""),
        ("10520.080 Script [Info]: FocusManager.lua: Created /Lotus/Interface/TopMenu.swf", None, ""),
        ("10520.090 Script [Info]: Created /Lotus/Interface/EpisodeStatus.swf extra", None, ""),
        # FocusManager HudVis and the Selecting Enemies mode are NOT inventory markers.
        ("10500.020 Script [Info]: FocusManager.lua: DBG: HudVis 1", None, ""),
        ("10500.020 Script [Info]: FocusManager.lua: DBG: HudVis 0", None, ""),
        ("10500.030 Script [Info]: InventoryTest.lua: InventoryTest - CurrMode: Selecting Enemies", None, ""),
        ("10500.040 Script [Info]: InventoryTest.lua: PopulateGrid()", None, ""),
        ("10500.050 Script [Info]: InventoryTest.lua: PopulateGrid complete", None, ""),
        # A foreign prefix before InventoryTest.lua: must NOT match (anchored to the body line).
        ("10500.060 Script [Info]: something else InventoryTest.lua: DBG: HudVis 1", None, ""),
        ("10500.070 Script [Info]: log wrapper InventoryTest.lua: InventoryTest - CurrMode: Inventory", None, ""),
        ("!10512.736 Script [Info]: ProjectionRewardChoice.lua: Got rewards", "ready", ""),
        ("10527.735 Script [Info]: ProjectionRewardChoice.lua: Relic reward screen shut down", "close", ""),
        ("!11076.665 Script [Info]: ProjectionRewardChoice.lua: Relic reward screen shut down", "close", ""),
        ("11076.682 Sys [Info]: VoidProjections: CloseVoidProjectionRewardScreen", "close", ""),
        ("10527.812 Script [Info]: EndOfMatch.lua: Initialize", "end_of_match", ""),
        ("10544.927 Net [Info]: MatchingService::EndSession", "reset", ""),
        ("11076.665 Script [Info]: ProjectionsCountdown.lua: Countdown timer expired", None, ""),
        ("10512.736 Script [Info]: ProjectionsCountdown.lua: Relic timer closed", None, ""),
        ("10418.720 Sys [Info]: ResourceLoader 0xABC (/Lotus/Interface/ProjectionRewardChoice.swf) Found 6,056 items to load (1ms)", None, ""),
        ("10512.330 Sys [Info]: VoidProjections: GetVoidProjectionRewards", None, ""),
        ("11046.229 Input [Info]: Subscribing for /Lotus/Interface/ProjectionRewardChoice.swf with input filter /EE/Types/Input/MenuInputFilter", None, ""),
        ("10512.737 Script [Info]: ProjectionRewardChoice.lua: Missing icon data!", None, ""),
        ("", None, ""),
        ("garbage without a timestamp", None, ""),
    ],
)
def test_parse_markers(line, kind, uid):
    ev = parse_ee_line(line)
    if kind is None:
        assert ev is None
    else:
        assert ev is not None
        assert ev.kind == kind
        assert ev.uid == uid
        assert ev.text == line.rstrip("\r\n")


def test_parse_local_reward_and_alt_tab():
    ev = parse_ee_line(
        "10512.676 Sys [Info]: VoidProjections: local player gets reward "
        "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"
    )
    assert ev is not None and ev.kind == "local_reward"
    assert ev.uid == "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"
    assert parse_ee_line("!11068.143 Sys [Info]: WM_ACTIVATEAPP 0").kind == "focus_lost"
    assert parse_ee_line("10415.767 Sys [Info]: WM_ACTIVATEAPP 1").kind == "focus_gained"


def test_parse_relic_uid_only_from_resourceloader():
    hit = parse_ee_line(
        "10415.290 Sys [Info]: ResourceLoader 0x212AE99D940 "
        "(/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze) Found 20 items to load (0ms)"
    )
    assert hit is not None and hit.kind == "relic_uid"
    assert hit.uid == "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"
    # Resloader / "Resource load completed" echo the same path; do not emit duplicates.
    echo = (
        "10415.547 Sys [Info]: Resloader 0x212AE99D940 "
        "(/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze) starting"
    )
    assert parse_ee_line(echo) is None
    done = (
        "10415.547 Sys [Info]: Resource load completed 0x212AE99D940 "
        "(/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze) in one pass"
    )
    assert parse_ee_line(done) is None


# --------------------------------------------------------------------------- live log
def test_live_log_marker_counts(live_log, live_events):
    kinds = _kinds(live_events)
    assert kinds.count("ready") == 3, "3 reward screens in the live log"
    assert kinds.count("open") == 4, "real open: 3x Relic rewards initialized + 1 PostMigration"
    assert kinds.count("open_rmi") == 2, "0.3.13: RMI is a separate early kind (2 screens)"
    assert kinds.count("close") == 4, "3 shut down + 1 CloseVoid"
    assert kinds.count("end_of_match") == 3, "EndOfMatch fallback marker is a separate kind"
    assert kinds.count("reset") == 3, "3 EndSession lines"
    assert kinds.count("local_reward") == 3
    # 12 ResourceLoader projections lines (4 + 4 with one duplicate + 4); state machine dedupes.
    relic_uids = [e.uid for e in live_events if e.kind == "relic_uid"]
    assert len(relic_uids) == 12
    assert len(set(relic_uids)) == 10
    # '!' lines from the live log are parsed, not dropped (38 lines start with '!').
    bangs = [e for e in live_events if e.text.startswith("!")]
    assert any(e.kind == "focus_lost" for e in bangs)
    assert any(e.kind == "focus_gained" for e in bangs)

    locals_ = [e.uid for e in live_events if e.kind == "local_reward"]
    assert locals_ == [
        "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint",
        "/Lotus/StoreItems/Types/Recipes/Weapons/WeaponParts/CorinthPrimeReceiver",
        "/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint",
    ]

    # The order of the three screens: open -> ... -> ready -> ... -> close.
    seq = [k for k in kinds if k in ("open", "ready", "close")]
    # Collapse consecutive same-kind duplicates caused by multiple markers per screen.
    collapsed: list[str] = []
    for k in seq:
        if not collapsed or collapsed[-1] != k:
            collapsed.append(k)
    assert collapsed == ["open", "ready", "close", "open", "ready", "close", "open", "ready", "close"]


def test_live_log_ignores_early_countdown_and_swf_preload(live_events):
    texts = [e.text for e in live_events]
    assert not any("Countdown timer expired" in t for t in texts)
    assert not any("Relic timer closed" in t for t in texts)
    assert not any("ProjectionRewardChoice.swf" in t for t in texts)
    # [Info]: the early ResourceLoader ... ProjectionRewardChoice.swf line at 10418.720 is not open.
    assert not any(e.kind == "open" and "10418.720" in e.text for e in live_events)


def test_read_events_matches_watcher(live_log, live_events):
    # read_events and the watcher share parse_ee_line; re-read via a fresh watcher.
    events: list[EELogEvent] = []
    w = EELogWatcher(live_log, events.append, start_at_end=False)
    while True:
        batch = w.poll_once()
        if not batch:
            break
    assert events == live_events


# --------------------------------------------------------------------------- watcher
def _lines(*lines: str) -> bytes:
    return ("\n".join(lines) + "\n").encode("utf-8")


OPEN = "100.000 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"
READY = "100.100 Script [Info]: ProjectionRewardChoice.lua: Got rewards"
CLOSE = "115.000 Script [Info]: ProjectionRewardChoice.lua: Relic reward screen shut down"


def test_start_at_end_skips_existing_and_reads_append(tmp_path):
    log = tmp_path / "EE.log"
    log.write_bytes(_lines(OPEN, READY, CLOSE))
    got: list[EELogEvent] = []
    w = EELogWatcher(log, got.append, start_at_end=True)
    assert w.poll_once() == []
    assert got == []
    with log.open("ab") as fh:
        fh.write(_lines(OPEN, READY))
    batch = w.poll_once()
    assert _kinds(batch) == ["open", "ready"]
    assert got == batch
    assert w.poll_once() == []


def test_start_from_beginning_reads_existing(tmp_path):
    log = tmp_path / "EE.log"
    log.write_bytes(_lines(OPEN, READY, CLOSE))
    w = EELogWatcher(log, lambda e: None, start_at_end=False)
    assert _kinds(w.poll_once()) == ["open", "ready", "close"]


def test_partial_line_is_buffered_until_newline(tmp_path):
    log = tmp_path / "EE.log"
    log.write_bytes(b"")
    w = EELogWatcher(log, lambda e: None, start_at_end=False)
    half = READY[:25].encode("utf-8")
    with log.open("ab") as fh:
        fh.write(half)
    assert w.poll_once() == []
    with log.open("ab") as fh:
        fh.write(READY[25:].encode("utf-8") + b"\n")
    assert _kinds(w.poll_once()) == ["ready"]
    assert w.poll_once() == []


def test_truncate_emits_reset_and_rereads(tmp_path):
    log = tmp_path / "EE.log"
    log.write_bytes(_lines(OPEN, READY, CLOSE))
    got: list[EELogEvent] = []
    w = EELogWatcher(log, got.append, start_at_end=False)
    assert _kinds(w.poll_once()) == ["open", "ready", "close"]
    log.write_bytes(_lines(OPEN))  # shorter => truncated
    batch = w.poll_once()
    assert _kinds(batch) == ["reset", "open"]
    assert batch[0].kind == "reset"
    assert w.poll_once() == []


def test_delete_and_recreate_emits_reset_then_reads(tmp_path):
    log = tmp_path / "EE.log"
    log.write_bytes(_lines(OPEN, READY, CLOSE))
    got: list[EELogEvent] = []
    w = EELogWatcher(log, got.append, start_at_end=False)
    w.poll_once()
    log.unlink()
    assert w.poll_once() == []  # file missing: keep calm
    log.write_bytes(_lines(OPEN, READY))  # new session, smaller than the old offset
    batch = w.poll_once()
    assert _kinds(batch) == ["reset", "open", "ready"]
    assert w.poll_once() == []


def test_missing_file_at_start_then_created_reads_from_zero(tmp_path):
    log = tmp_path / "EE.log"
    w = EELogWatcher(log, lambda e: None, start_at_end=True)
    assert w.poll_once() == []
    log.write_bytes(_lines(OPEN, READY))
    assert _kinds(w.poll_once()) == ["open", "ready"]


def test_midline_eof_at_start_at_end_skips_old_partial_line(tmp_path):
    log = tmp_path / "EE.log"
    # Existing file ends in the middle of an old line; only new lines must be parsed.
    log.write_bytes(b"90.000 Sys [Info]: old line without newline")
    w = EELogWatcher(log, lambda e: None, start_at_end=True)
    assert w.poll_once() == []
    with log.open("ab") as fh:
        fh.write(b" continues\n" + _lines(OPEN))
    assert _kinds(w.poll_once()) == ["open"]


def test_small_chunks_handle_line_boundaries(tmp_path):
    log = tmp_path / "EE.log"
    payload = _lines("1.000 Sys [Info]: filler line " + "x" * 80, OPEN, "2.000 filler", READY, CLOSE)
    log.write_bytes(payload)
    w = EELogWatcher(log, lambda e: None, start_at_end=False, max_chunk_bytes=37)
    got: list[EELogEvent] = []
    for _ in range(200):
        got.extend(w.poll_once())
        if w.offset >= len(payload):
            break
    assert w.offset == len(payload)
    assert w.poll_once() == []
    assert _kinds(got) == ["open", "ready", "close"]


def test_large_batch_in_single_poll(tmp_path):
    log = tmp_path / "EE.log"
    lines = ["1.000 Sys [Info]: noise line"] * 3000 + [OPEN, READY, CLOSE]
    log.write_bytes(_lines(*lines))
    w = EELogWatcher(log, lambda e: None, start_at_end=False)
    assert _kinds(w.poll_once()) == ["open", "ready", "close"]


def test_thread_tail_and_callback_error_does_not_kill_watcher(tmp_path):
    log = tmp_path / "EE.log"
    log.write_bytes(b"")
    seen: list[str] = []
    w = EELogWatcher(log, lambda e: seen.append(e.kind), start_at_end=True, poll_interval=0.02)
    w.start()
    try:
        assert w.is_running
        with log.open("ab") as fh:
            fh.write(_lines(OPEN, READY))
        deadline = time.time() + 3.0
        while time.time() < deadline and len(seen) < 2:
            time.sleep(0.02)
        assert seen == ["open", "ready"]
    finally:
        w.stop()
    assert not w.is_running

    # A raising callback must not kill the polling thread.
    log2 = tmp_path / "EE2.log"
    log2.write_bytes(b"")
    calls: list[str] = []

    def bad(ev: EELogEvent) -> None:
        calls.append(ev.kind)
        raise RuntimeError("boom")

    w2 = EELogWatcher(log2, bad, start_at_end=True, poll_interval=0.02)
    w2.start()
    try:
        with log2.open("ab") as fh:
            fh.write(_lines(OPEN))
        deadline = time.time() + 3.0
        while time.time() < deadline and len(calls) < 1:
            time.sleep(0.02)
        with log2.open("ab") as fh:
            fh.write(_lines(READY))
        deadline = time.time() + 3.0
        while time.time() < deadline and len(calls) < 2:
            time.sleep(0.02)
        assert calls == ["open", "ready"]
        assert w2.is_running
        assert w2.last_error and "boom" in w2.last_error
    finally:
        w2.stop()


def test_watcher_tolerates_utf8_bom_and_crlf(tmp_path):
    log = tmp_path / "EE.log"
    log.write_bytes(b"\xef\xbb\xbf" + _lines(OPEN).replace(b"\n", b"\r\n"))
    w = EELogWatcher(log, lambda e: None, start_at_end=False)
    batch = w.poll_once()
    assert _kinds(batch) == ["open"]
    assert batch[0].text == OPEN


# --------------------------------------------------------------------------- recent screen state
INV_OPEN = "10500.000 Script [Info]: InventoryTest.lua: InventoryTest - CurrMode: Inventory"
INV_CLOSE = "10500.100 Script [Info]: InventoryTest.lua: DBG: HudVis 0"
RELIC_OPEN = "10520.000 Script [Info]: ThemedProjectionManager.lua: PopulateInventoryGrid"
RELIC_CLOSE = "10520.100 Script [Info]: Created /Lotus/Interface/TopMenu.swf"
RESET = "10544.927 Net [Info]: MatchingService::EndSession"


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([INV_OPEN], "stack"),
        ([INV_OPEN, INV_CLOSE], None),
        ([INV_CLOSE], None),
        ([RELIC_OPEN], "relic"),
        ([RELIC_OPEN, RELIC_CLOSE], None),
        # relic_close ends only a relic screen, never the stack inventory.
        ([INV_OPEN, RELIC_CLOSE], "stack"),
        # inventory_close ends whatever monitor session was active.
        ([RELIC_OPEN, INV_CLOSE], None),
        ([RELIC_OPEN, INV_OPEN], "stack"),
        ([INV_OPEN, RELIC_OPEN], "relic"),
        # relic_open replaces the stack session, so closing it leaves nothing.
        ([INV_OPEN, RELIC_OPEN, RELIC_CLOSE], None),
        ([RELIC_OPEN, RELIC_CLOSE, INV_OPEN], "stack"),
        ([INV_OPEN, INV_CLOSE, INV_OPEN], "stack"),
        ([INV_OPEN, RELIC_OPEN, INV_CLOSE, INV_OPEN], "stack"),
        # reset (EE.log truncation / EndSession) ends any screen.
        ([INV_OPEN, RESET], None),
        ([RELIC_OPEN, RESET], None),
        ([INV_OPEN, RESET, RELIC_OPEN], "relic"),
        # Unrelated markers do not change the tracked screen.
        ([INV_OPEN, READY, CLOSE, "10544.000 Sys [Info]: WM_ACTIVATEAPP 0"], "stack"),
        ([INV_OPEN, "10520.100 Script [Info]: Created /Lotus/Interface/EpisodeStatus.swf"], "stack"),
    ],
)
def test_read_recent_screen_state_replays_markers(tmp_path, lines, expected):
    log = tmp_path / "EE.log"
    log.write_bytes(_lines(*lines))
    assert read_recent_screen_state(log) == expected


def test_read_recent_screen_state_missing_empty_and_no_open(tmp_path):
    log = tmp_path / "EE.log"
    assert read_recent_screen_state(log) is None
    log.write_bytes(b"")
    assert read_recent_screen_state(log) is None
    log.write_bytes(_lines(
        READY, CLOSE, RESET,
        "10500.020 Script [Info]: FocusManager.lua: DBG: HudVis 1",
        "10500.030 Script [Info]: InventoryTest.lua: InventoryTest - CurrMode: Selecting Enemies",
    ))
    assert read_recent_screen_state(log) is None


def test_read_recent_screen_state_mtime_freshness(tmp_path):
    log = tmp_path / "EE.log"
    log.write_bytes(_lines(INV_OPEN))
    mtime = 1_700_000_000.0
    os.utime(log, (mtime, mtime))
    assert read_recent_screen_state(log, now=mtime, max_age_s=600) == "stack"
    assert read_recent_screen_state(log, now=mtime + 600, max_age_s=600) == "stack"
    assert read_recent_screen_state(log, now=mtime + 600.001, max_age_s=600) is None
    assert read_recent_screen_state(log, now=mtime + 601) is None


def test_read_recent_screen_state_bom_crlf_and_bang_prefix(tmp_path):
    log = tmp_path / "EE.log"
    payload = b"\xef\xbb\xbf" + ("!" + INV_OPEN + "\r\n").encode("utf-8")
    log.write_bytes(payload)
    assert read_recent_screen_state(log) == "stack"
    log.write_bytes(payload + ("!" + INV_CLOSE + "\r\n").encode("utf-8"))
    assert read_recent_screen_state(log) is None


def test_read_recent_screen_state_ignores_partial_first_and_last_lines(tmp_path):
    log = tmp_path / "EE.log"
    # The tail starts inside a non-marker line; its suffix alone would look like
    # an inventory_open, so the partial first line must be discarded.
    first = "9.000 Script [Info]: noise InventoryTest.lua: DBG: HudVis 1"
    tail_start = first.index("InventoryTest.lua:")
    payload = _lines(first, RELIC_CLOSE)
    log.write_bytes(payload)
    max_bytes = len(payload) - tail_start
    assert read_recent_screen_state(log, max_bytes=max_bytes) is None
    # The last line counts only after its terminating newline arrives.
    log.write_bytes((INV_OPEN + "\n" + INV_CLOSE).encode("utf-8"))
    assert read_recent_screen_state(log) == "stack"
    log.write_bytes(INV_OPEN.encode("utf-8"))
    assert read_recent_screen_state(log) is None
    # A bounded tail that starts exactly at a line boundary keeps that line.
    prefix = _lines("1.000 Sys [Info]: filler " + "x" * 100)
    log.write_bytes(prefix + _lines(INV_OPEN))
    assert read_recent_screen_state(log, max_bytes=len(_lines(INV_OPEN))) == "stack"


def test_read_recent_screen_state_reads_only_a_bounded_tail(tmp_path):
    log = tmp_path / "EE.log"
    noise = "\n".join("1.000 Sys [Info]: filler " + "x" * 200 for _ in range(20))
    log.write_bytes(_lines(INV_OPEN) + noise.encode("utf-8") + b"\n")
    assert read_recent_screen_state(log) == "stack"
    assert read_recent_screen_state(log, max_bytes=512) is None
    assert read_recent_screen_state(log, max_bytes=0) is None
    assert read_recent_screen_state(log, max_bytes=-1) is None


def test_read_recent_screen_state_honours_end_offset(tmp_path):
    log = tmp_path / "EE.log"
    snapshot = _lines(INV_OPEN)
    log.write_bytes(snapshot + _lines(INV_CLOSE))
    assert read_recent_screen_state(log) is None
    assert read_recent_screen_state(log, end_offset=len(snapshot)) == "stack"
    # A boundary inside a line leaves that line incomplete, so it is ignored.
    assert read_recent_screen_state(log, end_offset=len(snapshot) - 1) is None
    assert read_recent_screen_state(log, end_offset=0) is None
    assert read_recent_screen_state(log, end_offset=-1) is None
    assert read_recent_screen_state(log, end_offset=log.stat().st_size + 1) is None


def test_watcher_start_offset_is_the_initial_eof_boundary(tmp_path):
    log = tmp_path / "EE.log"
    payload = _lines(OPEN)
    log.write_bytes(payload)
    w = EELogWatcher(log, lambda e: None, start_at_end=True)
    assert w.start_offset is None
    w.start()
    try:
        boundary = len(payload)
        assert w.start_offset == boundary
        with log.open("ab") as fh:
            fh.write(_lines(READY))
        deadline = time.time() + 3.0
        while time.time() < deadline and w.offset <= boundary:
            time.sleep(0.02)
        assert w.offset > boundary
        assert w.start_offset == boundary  # never advances with the tail
    finally:
        w.stop()
