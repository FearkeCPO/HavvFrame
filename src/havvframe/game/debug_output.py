"""DBWIN (``OutputDebugString``) listener — a zero-flush-delay source of EE.log lines.

Warframe writes its normal ``EE.log`` lines through ``OutputDebugString`` as well.
The file on disk is flushed in batches (observed delay 0.3 s .. 15 s), which can
make a 15-second reward-selection screen invisible to a file tailer.  WFInfo uses
the classic DBWIN shared-memory protocol for exactly this reason.

This module listens to ``DBWIN_BUFFER`` (read-only, passive): it receives the
game's debug-output lines immediately, parses the same markers as the EE.log
tailer (:func:`havvframe.game.ee_log.parse_ee_line`) and hands them to the app.
It never writes to the game, never injects anything and touches no game memory.

The app runs both sources: DBWIN (fast path) and the EE.log file watcher (fallback,
and for events emitted before DBWIN started); duplicates are filtered by the
timestamp prefix (see ``app.HavvFrameApp._handle_ee_event``).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import re
import sys
import threading
from typing import Callable, Optional

from .ee_log import EELogEvent, parse_ee_line

log = logging.getLogger("havvframe.game.debug_output")

__all__ = ["DebugOutputWatcher", "event_timestamp"]

_TS_RE = re.compile(r"^!?(\d+(?:\.\d+)?)\s")
_IS_WINDOWS = sys.platform == "win32"


def event_timestamp(text: Optional[str]) -> Optional[float]:
    """Timestamp prefix of an EE.log line (e.g. ``1848.276 ...`` -> 1848.276)."""
    if not text:
        return None
    m = _TS_RE.match(str(text))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


class DebugOutputWatcher:
    """Read Warframe's ``OutputDebugString`` lines from the DBWIN shared buffer.

    Usage::

        w = DebugOutputWatcher(on_event)     # on_event(EELogEvent)
        if w.start():                        # False if DBWIN isn't available
            ...
        w.stop()

    ``pid_filter=True`` (default) only accepts lines from a process whose image
    name contains "warframe" (best effort via ``QueryFullProcessImageNameW``;
    if the name cannot be queried the line is accepted).  Tests may pass
    ``pid_filter=False`` to listen to all processes.
    """

    def __init__(
        self,
        on_event: Callable[[EELogEvent], None],
        *,
        pid_filter: bool = True,
        poll_ms: int = 100,
    ) -> None:
        self.on_event = on_event
        self.pid_filter = bool(pid_filter)
        self.poll_ms = max(10, int(poll_ms))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ready = False
        self._last_error: Optional[str] = None
        self._events = 0
        self._pid_cache: dict[int, bool] = {}
        self._k32 = None
        self._h_ready = None
        self._h_data = None
        self._h_map = None
        self._addr = None

    # ------------------------------------------------------------------ state
    @property
    def is_running(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive())

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    @property
    def events(self) -> int:
        return self._events

    def status(self) -> dict:
        return {"running": self.is_running, "events": self._events, "error": self._last_error}

    # ------------------------------------------------------------------ setup
    def _open(self) -> bool:
        if not _IS_WINDOWS:
            self._last_error = "not windows"
            return False
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateEventW.restype = wt.HANDLE
            k32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
            k32.OpenFileMappingW.restype = wt.HANDLE
            k32.OpenFileMappingW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
            k32.CreateFileMappingW.restype = wt.HANDLE
            k32.CreateFileMappingW.argtypes = [
                wt.HANDLE, ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.DWORD, wt.LPCWSTR,
            ]
            k32.MapViewOfFile.restype = ctypes.c_void_p
            k32.MapViewOfFile.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t]
            k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.argtypes = [wt.HANDLE]
            k32.SetEvent.argtypes = [wt.HANDLE]
            k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
            k32.WaitForSingleObject.restype = wt.DWORD
            k32.OpenProcess.restype = wt.HANDLE
            k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
            k32.QueryFullProcessImageNameW.restype = wt.BOOL
            k32.QueryFullProcessImageNameW.argtypes = [
                wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD),
            ]

            h_ready = k32.CreateEventW(None, False, False, "DBWIN_BUFFER_READY")
            h_data = k32.CreateEventW(None, False, False, "DBWIN_DATA_READY")
            if not h_ready or not h_data:
                self._last_error = f"CreateEvent failed ({ctypes.get_last_error()})"
                return False
            h_map = k32.OpenFileMappingW(0x0004, False, "DBWIN_BUFFER")  # FILE_MAP_READ
            if not h_map:
                h_map = k32.CreateFileMappingW(
                    ctypes.c_void_p(-1).value, None, 0x04, 0, 4096, "DBWIN_BUFFER"
                )
            if not h_map:
                self._last_error = f"mapping failed ({ctypes.get_last_error()})"
                return False
            addr = k32.MapViewOfFile(h_map, 0x0004, 0, 0, 4096)
            if not addr:
                self._last_error = f"MapViewOfFile failed ({ctypes.get_last_error()})"
                return False
            self._k32, self._h_ready, self._h_data, self._h_map, self._addr = (
                k32, h_ready, h_data, h_map, addr,
            )
            return True
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"
            return False

    def _is_warframe(self, pid: int) -> bool:
        if not self.pid_filter:
            return True
        cached = self._pid_cache.get(pid)
        if cached is not None:
            return cached
        ok = True  # if we cannot tell, accept (the marker parser is the filter)
        try:
            k32 = self._k32
            h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                try:
                    buf = ctypes.create_unicode_buffer(1024)
                    size = wt.DWORD(len(buf))
                    if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                        ok = "warframe" in buf.value.lower()
                finally:
                    k32.CloseHandle(h)
        except Exception:  # noqa: BLE001
            ok = True
        self._pid_cache[pid] = ok
        if len(self._pid_cache) > 64:
            self._pid_cache.clear()
        return ok

    # ------------------------------------------------------------------ thread
    def _run(self) -> None:
        k32 = self._k32
        addr = self._addr
        try:
            while not self._stop.is_set():
                if not k32.SetEvent(self._h_ready):
                    time_sleep(0.02)
                    continue
                r = k32.WaitForSingleObject(self._h_data, self.poll_ms)
                if r != 0:
                    continue
                pid = ctypes.c_uint32.from_address(addr).value
                raw = ctypes.string_at(addr + 4, 4092)
                s = raw.split(b"\x00", 1)[0].decode("utf-8", "replace").rstrip("\r\n")
                if not s:
                    continue
                if not self._is_warframe(pid):
                    continue
                ev = parse_ee_line(s)
                if ev is None:
                    continue
                self._events += 1
                try:
                    self.on_event(ev)
                except Exception:  # noqa: BLE001
                    log.debug("DBWIN on_event callback failed", exc_info=True)
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"
            log.warning("DBWIN listener stopped: %s", self._last_error)

    def start(self) -> bool:
        """Open the DBWIN buffer and start the listener thread; True on success."""
        if self.is_running:
            return True
        self._stop.clear()
        if not self._open():
            return False
        self._thread = threading.Thread(target=self._run, name="havvframe-dbwin", daemon=True)
        self._thread.start()
        self._ready = True
        return True

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive():
            t.join(timeout=timeout)
        k32 = self._k32
        if k32 is not None:
            for h in (self._h_ready, self._h_data):
                try:
                    if h:
                        k32.CloseHandle(h)
                except Exception:  # noqa: BLE001
                    pass
            try:
                if self._addr:
                    k32.UnmapViewOfFile(self._addr)
            except Exception:  # noqa: BLE001
                pass
            try:
                if self._h_map:
                    k32.CloseHandle(self._h_map)
            except Exception:  # noqa: BLE001
                pass
        self._k32 = self._h_ready = self._h_data = self._h_map = self._addr = None
        self._ready = False

    def __enter__(self) -> "DebugOutputWatcher":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


def time_sleep(seconds: float) -> None:
    import time

    time.sleep(seconds)
