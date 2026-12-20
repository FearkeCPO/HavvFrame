"""DBWIN (OutputDebugString) listener: zero-delay source of the same EE.log markers."""
from __future__ import annotations

import ctypes
import sys
import time

import pytest

from havvframe.game.debug_output import DebugOutputWatcher, event_timestamp


def test_event_timestamp():
    assert event_timestamp("1848.276 Script [Info]: ProjectionRewardChoice.lua: Got rewards") == pytest.approx(1848.276)
    assert event_timestamp("!11076.665 Script [Info]: x") == pytest.approx(11076.665)
    assert event_timestamp("no timestamp") is None
    assert event_timestamp(None) is None


@pytest.mark.skipif(sys.platform != "win32", reason="DBWIN is Windows-only")
def test_dbwin_listener_receives_output_debug_string():
    got = []
    watcher = DebugOutputWatcher(got.append, pid_filter=False, poll_ms=50)
    if not watcher.start():
        pytest.skip(f"DBWIN unavailable: {watcher.last_error}")
    try:
        time.sleep(0.05)
        line = "1234.500 Script [Info]: ProjectionRewardChoice.lua: Got rewards"
        # DBWIN is a single-consumer queue: if HavvFrame.exe (or another debug
        # listener) is running, it may consume individual messages.  Repeat until
        # this listener gets one (fairly shared between listeners).
        deadline = time.time() + 3.0
        while time.time() < deadline and not got:
            ctypes.windll.kernel32.OutputDebugStringW(line)
            time.sleep(0.03)
        assert got, "DBWIN listener did not receive OutputDebugString"
        assert any(e.kind == "ready" and e.text == line for e in got)
    finally:
        watcher.stop()
