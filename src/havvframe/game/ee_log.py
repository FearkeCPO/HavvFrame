"""Tail Warframe's ``EE.log`` and turn relic-reward markers into events.

The markers were verified against a live session (see
``docs/research/relic-ocr-overlay.md`` §2.2–2.6 and appendix A):

* ``open``  - ``OpenVoidProjectionRewardScreen`` or ``Relic rewards initialized``
* ``open_rmi`` - ``OpenVoidProjectionRewardScreenRMI``: early network pre-announcement
  (opens the state machine, but never arms the OCR watchdog — 0.3.13)
* ``ready`` - ``ProjectionRewardChoice.lua: Got rewards`` (the OCR trigger)
* ``close`` - ``Relic reward screen shut down`` / ``CloseVoidProjectionRewardScreen``
  / ``EndOfMatch.lua: Initialize`` (fallback)
* ``reset`` - ``MatchingService::EndSession`` (force back to idle)
* ``relic_uid``    - ``ResourceLoader .../Projections/T2VoidProjection...``
* ``local_reward`` - ``VoidProjections: local player gets reward <path>``
* ``focus_lost`` / ``focus_gained`` - ``WM_ACTIVATEAPP 0`` / ``WM_ACTIVATEAPP 1``
* ``inventory_open`` / ``inventory_close`` - only lines whose body is literally
  ``InventoryTest.lua: InventoryTest - CurrMode: Inventory``,
  ``InventoryTest.lua: DBG: HudVis 1`` (open) or
  ``InventoryTest.lua: DBG: HudVis 0`` (close).  ``FocusManager.lua: DBG: HudVis``
  and ``InventoryTest.lua: ... CurrMode: Selecting Enemies`` are NOT inventory
  open/close markers.

Deliberately ignored: ``ResourceLoader .../ProjectionRewardChoice.swf`` (preloaded
long before the screen), every ``Relic timer closed`` / ``Countdown timer expired``
line (they also occur before ``Got rewards`` on the host and at close time).

The watcher is a polling tail (default every 100 ms) that starts at EOF, tolerates
the optional ``!`` prefix (lines written while the game was unfocused), partial
lines, log truncation and log rotation/recreation.  All marker logic lives in the
pure function :func:`parse_ee_line` so it is trivial to test.
"""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional, Union

__all__ = [
    "EELogEvent",
    "EELogWatcher",
    "parse_ee_line",
    "read_events",
    "read_recent_screen_state",
    "EVENT_KINDS",
]

EVENT_KINDS = (
    "open",
    #: 0.3.13: `OpenVoidProjectionRewardScreenRMI` — a *network pre-announcement* of
    #: the reward screen; it can lead the real screen by seconds (live 23:25: 5.0 s).
    #: Opens the state machine like ``open`` but must NOT arm the OCR watchdog.
    "open_rmi",
    "ready",
    "close",
    "end_of_match",
    "reset",
    "relic_uid",
    "local_reward",
    "focus_lost",
    "focus_gained",
    "inventory_open",
    "inventory_close",
    "relic_open",
    "relic_close",
)

# Optional "!" right before the timestamp: lines logged while Warframe was unfocused.
_TS_RE = re.compile(r"^!?(\d+(?:\.\d+)?)\s+\S+\s+\[\w+\]:\s+(.*)$")

_MARK_OPEN = ("OpenVoidProjectionRewardScreen", "Relic rewards initialized")
_MARK_READY = ("Got rewards",)
_MARK_CLOSE = (
    "Relic reward screen shut down",
    "CloseVoidProjectionRewardScreen",
)
# "EndOfMatch.lua: Initialize" is emitted *after* the reward screen closes in normal
# fissures, but during endless/Requiem fissures the game also fires it spuriously
# mid-mission (observed 2026-12-20: Dakata Requiem, Orokin Defense wave spam).  It is
# therefore a separate kind: the state machine treats it as a close fallback only
# when a reward screen is actually READY, never while merely OPEN/IDLE.
_MARK_EOM = ("EndOfMatch.lua: Initialize",)
_MARK_RESET = ("MatchingService::EndSession",)

_LOCAL_RE = re.compile(r"VoidProjections:\s+local player gets reward\s+(\S+)")
# ResourceLoader / Resloader / "Resource load completed" all mention the path; only
# the first ("ResourceLoader ... Found N items to load") is the load start, so we
# emit relic_uid once per load instead of three times.
_PROJECTION_RE = re.compile(r"/Lotus/Types/Game/Projections/([A-Za-z0-9_]+)")
_ACTIVATE_RE = re.compile(r"\bWM_ACTIVATEAPP\s+(\d+)\b")
_INVENTORY_PREFIX = "InventoryTest.lua:"
_INVENTORY_OPEN_TAILS = (
    "InventoryTest - CurrMode: Inventory",
    "DBG: HudVis 1",
)
_INVENTORY_CLOSE_TAILS = ("DBG: HudVis 0",)
_RELIC_OPEN_BODY = "ThemedProjectionManager.lua: PopulateInventoryGrid"
_RELIC_CLOSE_RE = re.compile(r"^Created /Lotus/Interface/(?:TopMenu|EpisodeStatus)\.swf$")


@dataclass(frozen=True)
class EELogEvent:
    """One parsed marker from EE.log.

    ``kind`` is one of :data:`EVENT_KINDS`.  ``text`` is the original log line
    (without the trailing newline), ``uid`` is the extracted path for
    ``relic_uid`` / ``local_reward`` and empty otherwise.
    """

    kind: str
    text: str = ""
    uid: str = ""


def _parse_inventory_kind(body: str) -> Optional[str]:
    """Strict InventoryTest open/close markers (never FocusManager/Enemies)."""
    stripped = body.lstrip()
    if not stripped.startswith(_INVENTORY_PREFIX):
        return None
    tail = stripped[len(_INVENTORY_PREFIX):].strip()
    if tail in _INVENTORY_OPEN_TAILS:
        return "inventory_open"
    if tail in _INVENTORY_CLOSE_TAILS:
        return "inventory_close"
    return None


def _parse_relic_screen_kind(body: str) -> Optional[str]:
    """Strict ThemedProjectionManager open / TopMenu|EpisodeStatus close markers."""
    stripped = body.strip()
    if stripped == _RELIC_OPEN_BODY:
        return "relic_open"
    if _RELIC_CLOSE_RE.fullmatch(stripped):
        return "relic_close"
    return None


def parse_ee_line(line: str) -> Optional[EELogEvent]:
    """Return the event for one raw log line, or ``None`` if it is not a marker."""
    raw = line.rstrip("\r\n")
    if not raw:
        return None
    m = _TS_RE.match(raw)
    body = m.group(2) if m else raw

    # --- InventoryTest (stack inventory monitor): strict prefix + exact tails ---
    inventory_kind = _parse_inventory_kind(body)
    if inventory_kind is not None:
        return EELogEvent(inventory_kind, raw)

    # --- relic screen monitor (stage 20B): strict exact lines only -----------
    relic_kind = _parse_relic_screen_kind(body)
    if relic_kind is not None:
        return EELogEvent(relic_kind, raw)

    # --- local player reward (needs the path) --------------------------------
    lm = _LOCAL_RE.search(body)
    if lm:
        return EELogEvent("local_reward", raw, lm.group(1))

    # --- relic preload (pool candidates) -------------------------------------
    if "ResourceLoader" in body:
        pm = _PROJECTION_RE.search(body)
        if pm:
            return EELogEvent("relic_uid", raw, pm.group(0))

    # --- alt-tab / focus ------------------------------------------------------
    am = _ACTIVATE_RE.search(body)
    if am:
        return EELogEvent("focus_gained" if am.group(1) != "0" else "focus_lost", raw)

    # --- close / reset (checked before open: "CloseVoid..." contains "Void...") --
    for needle in _MARK_CLOSE:
        if needle in body:
            return EELogEvent("close", raw)
    for needle in _MARK_RESET:
        if needle in body:
            return EELogEvent("reset", raw)
    for needle in _MARK_EOM:
        if needle in body:
            return EELogEvent("end_of_match", raw)

    # --- early RMI pre-announcement ------------------------------------------
    # `OpenVoidProjectionRewardScreenRMI` is usually 10-20 ms before
    # `Relic rewards initialized`, but live 2026-12-20 23:25:46.805 it arrived
    # 5.0 s early (init at 23:25:51.011).  Treated as `open` it armed the 1 s
    # OCR watchdog too early: OCR ran on the previous screen / card-reveal
    # animation and locked a false 1-card layout.  Keep it a separate kind so
    # only a real `open` (init / PostMigration) arms the watchdog.
    if "OpenVoidProjectionRewardScreenRMI" in body:
        return EELogEvent("open_rmi", raw)

    # --- open / ready ---------------------------------------------------------
    for needle in _MARK_OPEN:
        if needle in body:
            return EELogEvent("open", raw)
    for needle in _MARK_READY:
        if needle in body:
            return EELogEvent("ready", raw)
    return None


def _read_events_from_lines(lines: Iterable[str]) -> list[EELogEvent]:
    out: list[EELogEvent] = []
    for line in lines:
        ev = parse_ee_line(line)
        if ev is not None:
            out.append(ev)
    return out


def read_events(path: Union[str, Path], *, start_at_end: bool = False) -> list[EELogEvent]:
    """Synchronously parse markers from a log file (no polling / no thread)."""
    p = Path(path)
    watcher = EELogWatcher(p, lambda _ev: None, start_at_end=start_at_end)
    events: list[EELogEvent] = []
    while True:
        batch = watcher.poll_once()
        if not batch:
            break
        events.extend(batch)
    return events


def read_recent_screen_state(
    path: Union[str, Path],
    *,
    max_bytes: int = 256 * 1024,
    now: Optional[float] = None,
    max_age_s: float = 600,
    end_offset: Optional[int] = None,
) -> Optional[str]:
    """Return the OCR-monitored screen still open at the end of a fresh EE.log tail.

    ``"stack"`` / ``"relic"`` mirror what the app's monitor handler would be
    tracking after replaying the same markers in order; ``None`` means no screen
    is known to be open.  Only the last ``max_bytes`` are read: when the tail
    starts mid-file its first (possibly partial) line is discarded, and the
    final line is parsed only once it is newline-terminated.  A log untouched
    for more than ``max_age_s`` is treated as stale, so a screen marker left
    over from a crashed session never starts a monitor.

    ``end_offset`` limits the snapshot to bytes before that offset (the EOF
    boundary captured by a tail watcher before it started polling).  Lines
    appended after the boundary then belong only to the watcher.  If the file
    has since become shorter than the boundary, that snapshot is gone and
    ``None`` is returned.
    """
    if max_bytes <= 0:
        return None
    p = Path(path)
    try:
        st = os.stat(p)
    except OSError:
        return None
    current = time.time() if now is None else now
    if current - st.st_mtime > max_age_s:
        return None
    size = st.st_size if end_offset is None else int(end_offset)
    if size < 0 or size > st.st_size:
        return None
    if size <= 0:
        return None
    start = max(0, size - max_bytes)
    try:
        with open(p, "rb") as fh:
            # A window that starts right after a newline is already on a line
            # boundary; only a genuine mid-line cut needs its first line dropped.
            at_boundary = True
            if start > 0:
                fh.seek(start - 1)
                at_boundary = fh.read(1) == b"\n"
            fh.seek(start)
            data = fh.read(size - start)
    except OSError:
        return None
    if not data:
        return None
    if not at_boundary:
        nl = data.find(b"\n")
        if nl < 0:
            return None
        data = data[nl + 1:]
    # The last split segment has no terminating newline (or is the empty tail
    # after one): ignore it so a line still being written cannot count.
    lines = data.split(b"\n")[:-1]
    state: Optional[str] = None
    for raw in lines:
        text = raw.decode("utf-8", "replace").lstrip("\ufeff").rstrip("\r")
        ev = parse_ee_line(text)
        if ev is None:
            continue
        if ev.kind == "inventory_open":
            state = "stack"
        elif ev.kind == "inventory_close":
            state = None
        elif ev.kind == "relic_open":
            state = "relic"
        elif ev.kind == "relic_close" and state == "relic":
            state = None
        elif ev.kind == "reset":
            state = None
    return state


class EELogWatcher:
    """Polling tail of EE.log with EOF, partial-line, truncation and rotation support.

    Usage::

        watcher = EELogWatcher(path, on_event)   # starts at EOF by default
        watcher.start()                          # background daemon thread
        ...
        watcher.stop()

    For tests and single-threaded callers, :meth:`poll_once` can be called directly;
    it returns the events emitted during this poll (and also passes them to
    ``on_event``).
    """

    def __init__(
        self,
        path: Union[str, Path],
        on_event: Callable[[EELogEvent], None],
        start_at_end: bool = True,
        *,
        poll_interval: float = 0.1,
        encoding: str = "utf-8",
        errors: str = "replace",
        max_chunk_bytes: int = 4 * 1024 * 1024,
        max_line_bytes: int = 1024 * 1024,
    ) -> None:
        self.path = Path(path)
        self.on_event = on_event
        self.start_at_end = start_at_end
        self.poll_interval = poll_interval
        self.encoding = encoding
        self.errors = errors
        self.max_chunk_bytes = max_chunk_bytes
        self.max_line_bytes = max_line_bytes

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._initialized = False
        self._offset = 0
        self._start_offset: Optional[int] = None
        self._identity: Optional[tuple[int, int]] = None
        self._partial = b""
        self._skip_partial = False
        self._had_file = False
        self._missing = False
        self.last_error: Optional[str] = None

    # ------------------------------------------------------------------ state
    @property
    def offset(self) -> int:
        return self._offset

    @property
    def start_offset(self) -> Optional[int]:
        """Byte offset this watcher started reading from (None until initialized)."""
        return self._start_offset

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _stat(self) -> Optional[os.stat_result]:
        try:
            return os.stat(self.path)
        except OSError:
            return None

    @staticmethod
    def _ident(st: os.stat_result) -> tuple[int, int]:
        return (int(getattr(st, "st_dev", 0) or 0), int(getattr(st, "st_ino", 0) or 0))

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        st = self._stat()
        if st is None:
            # Log does not exist yet: when it appears later, read it from the start.
            self._offset = 0
            self._start_offset = 0
            self._identity = None
            self._had_file = False
            return
        self._identity = self._ident(st)
        self._had_file = True
        if self.start_at_end:
            self._offset = st.st_size
            # If the file ends mid-line, skip the remainder of that pre-existing line.
            self._skip_partial = self._ends_mid_line(st.st_size)
        else:
            self._offset = 0
        self._start_offset = self._offset

    def _ends_mid_line(self, size: int) -> bool:
        if size <= 0:
            return False
        try:
            with open(self.path, "rb") as fh:
                fh.seek(size - 1)
                return fh.read(1) != b"\n"
        except OSError:
            return False

    # ------------------------------------------------------------------ poll
    def poll_once(self) -> list[EELogEvent]:
        """Read new bytes, emit events, return them (thread-safe)."""
        with self._lock:
            self._ensure_initialized()
            events: list[EELogEvent] = []
            st = self._stat()
            if st is None:
                if self._had_file and not self._missing:
                    # The log vanished (game exit / cleanup). Keep the offset state
                    # but remember; when it comes back we restart from the top.
                    self._missing = True
                return events

            ident = self._ident(st)
            rotated = False
            if self._had_file and (
                self._missing or ident != self._identity or st.st_size < self._offset
            ):
                rotated = True
            if rotated:
                # New session / truncated file: restart from byte 0 and tell the
                # state machine to drop whatever screen it was tracking.
                self._offset = 0
                self._partial = b""
                self._skip_partial = False
                self._identity = ident
                self._missing = False
                events.append(EELogEvent("reset", "EE.log rotated or truncated"))
                self._emit(events[-1])
                if st.st_size == 0:
                    return events
            elif not self._had_file:
                # Log appeared after the watcher was created: read the new session.
                self._had_file = True
                self._identity = ident

            data = self._read_new(st.st_size)
            if data:
                events.extend(self._feed(data))
            return events

    def _read_new(self, size: int) -> bytes:
        if size <= self._offset:
            return b""
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self._offset)
                data = fh.read(min(self.max_chunk_bytes, size - self._offset))
        except OSError as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return b""
        if not data:
            return b""
        self._offset += len(data)
        if self._skip_partial:
            nl = data.find(b"\n")
            if nl < 0:
                return b""
            data = data[nl + 1:]
            self._skip_partial = False
        return data

    def _feed(self, data: bytes) -> list[EELogEvent]:
        buf = self._partial + data
        parts = buf.split(b"\n")
        complete = parts[:-1]
        tail = parts[-1]
        if len(tail) > self.max_line_bytes:
            # Pathological line without newline: flush it rather than grow forever.
            complete.append(tail)
            tail = b""
        self._partial = tail
        out: list[EELogEvent] = []
        times: list[Optional[float]] = []
        for raw in complete:
            text = raw.decode(self.encoding, self.errors).lstrip("\ufeff").rstrip("\r")
            ev = parse_ee_line(text)
            if ev is not None:
                out.append(ev)
                m = _TS_RE.match(text)
                try:
                    times.append(float(m.group(1)) if m else None)
                except ValueError:
                    times.append(None)
        # "Batch age": how much older an event is than the newest event parsed in
        # this read.  EE.log is flushed in bursts (observed up to ~15 s late); a
        # burst can contain `Got rewards` and the much later `Relic reward screen
        # shut down` together.  The app uses ``batch_age`` to ignore stale
        # state-changing events instead of starting a session that is already over.
        numeric = [t for t in times if t is not None]
        batch_max = max(numeric) if numeric else None
        for ev, ts in zip(out, times):
            age = None
            if batch_max is not None and ts is not None:
                age = max(0.0, batch_max - ts)
            object.__setattr__(ev, "batch_age", age)
        for ev in out:
            self._emit(ev)
        return out

    def _emit(self, ev: EELogEvent) -> None:
        try:
            self.on_event(ev)
        except Exception as exc:  # noqa: BLE001 - a bad callback must not kill the tail
            self.last_error = f"on_event failed: {type(exc).__name__}: {exc}"

    # ------------------------------------------------------------------ thread
    def start(self) -> "EELogWatcher":
        """Start the background polling thread (idempotent)."""
        if self.is_running:
            return self
        self._stop.clear()
        # Position the cursor synchronously so start() is deterministic.
        with self._lock:
            self._ensure_initialized()
        self._thread = threading.Thread(target=self._run, name="EELogWatcher", daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:  # noqa: BLE001 - keep watching no matter what
                self.last_error = f"poll failed: {type(exc).__name__}: {exc}"
            self._stop.wait(self.poll_interval)

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)
        self._thread = None

    def __enter__(self) -> "EELogWatcher":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()
