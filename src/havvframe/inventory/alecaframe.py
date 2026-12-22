"""AlecaFrame local-cache reader and mtime watcher - the primary inventory source.

AlecaFrame (Overwolf app, installed alongside Warframe) keeps a full local copy of the
game's inventory response in ``%LOCALAPPDATA%\\AlecaFrame\\lastData.dat``.  The file is
AES-128-CBC / PKCS#7 encrypted with the public static key/IV (same constants as
``research/net/read_alecaframe.py`` and the Sainan/alecaframe-inventory-parser
project).  Two on-disk shapes occur:

1. raw inventory JSON (192 top-level keys), written after login / full sync;
2. an envelope ``{"InventoryJson": "<nested raw JSON string>", "MissionRewards": [...],
   "InventoryChanges": {...}, ...}``, written after a mission or another delta.

This module provides:

* :func:`read_alecaframe` - pure function: read + decrypt + parse one file, returning
  the inner raw inventory dict (both shapes supported, retries while AlecaFrame may be
  rewriting the file);
* :func:`try_read_alecaframe` - same, returning ``None`` instead of raising;
* :class:`AlecaFrameWatcher` - background mtime/size watch calling ``on_payload`` with
  the decrypted raw inventory dict whenever the file changes.  Missing file is a
  normal state (wait for AlecaFrame to write it); corrupt/partial files are retried
  on the next poll.  The watcher is the product's main inventory path:
  ``on_payload = lambda payload: service.apply_raw_payload(payload, "alecaframe")``.

Privacy: the data file contains account-linked state.  Payload content is never
logged; log messages only carry the exception *class* name (never exception messages
or the user's file path, which contains the Windows user name).  The decrypted dict is
handed straight to the caller.
"""
from __future__ import annotations

import errno
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from ..core import paths

__all__ = [
    "ALECAFRAME_KEY",
    "ALECAFRAME_IV",
    "KEY",
    "IV",
    "ENVELOPE_KEYS",
    "AlecaFrameError",
    "AlecaFrameReadError",
    "decrypt_alecaframe",
    "parse_alecaframe_plaintext",
    "read_alecaframe",
    "try_read_alecaframe",
    "AlecaFrameWatcher",
]

logger = logging.getLogger(__name__)

#: AES-128 key: ``LEO-ALEC\tEO-ALEC`` (16 bytes).
ALECAFRAME_KEY = bytes([76, 69, 79, 45, 65, 76, 69, 67, 9, 69, 79, 45, 65, 76, 69, 67])
#: AES-CBC IV: ``12FGB36-LE3-q=9\0`` (16 bytes).
ALECAFRAME_IV = bytes([49, 50, 70, 71, 66, 51, 54, 45, 76, 69, 51, 45, 113, 61, 57, 0])
#: Short aliases matching the research POC.
KEY = ALECAFRAME_KEY
IV = ALECAFRAME_IV

#: Top-level keys of the post-mission envelope shape.
ENVELOPE_KEYS = frozenset(
    {"InventoryJson", "MissionRewards", "InventoryChanges", "TotalCredits", "MissionCredits"}
)


class AlecaFrameError(RuntimeError):
    """Base class for AlecaFrame cache problems (no payload data in messages)."""


class AlecaFrameReadError(AlecaFrameError, ValueError):
    """The file exists but could not be decrypted or parsed as an inventory."""


def _crypto() -> tuple[Any, Any]:
    """Import pycryptodome lazily so the rest of inventory/ works without it."""
    try:
        from Crypto.Cipher import AES  # type: ignore
        from Crypto.Util.Padding import unpad  # type: ignore
    except Exception as exc:  # pragma: no cover - dependency is part of the stack
        raise AlecaFrameReadError("pycryptodome is not installed") from exc
    return AES, unpad


def decrypt_alecaframe(raw: bytes) -> bytes:
    """Decrypt raw ``lastData.dat`` bytes (AES-128-CBC / PKCS#7) and unpad.

    Raises :class:`AlecaFrameReadError` for empty / non-block-aligned data, bad
    padding, or a missing pycryptodome.
    """
    if not raw:
        raise AlecaFrameReadError("AlecaFrame data file is empty")
    if len(raw) % 16 != 0:
        raise AlecaFrameReadError("AlecaFrame data size is not a multiple of 16 (partial write?)")
    AES, unpad = _crypto()
    try:
        decrypted = AES.new(ALECAFRAME_KEY, AES.MODE_CBC, ALECAFRAME_IV).decrypt(raw)
        return unpad(decrypted, 16)
    except ValueError as exc:
        raise AlecaFrameReadError("AlecaFrame data has invalid padding / wrong key") from exc


def parse_alecaframe_plaintext(plaintext: bytes | str) -> dict[str, Any]:
    """Parse decrypted plaintext (raw inventory or ``InventoryJson`` envelope).

    Returns the inner raw inventory dict.  Works for both observed on-disk shapes
    (``InventoryJson`` as a JSON string, or already a dict).
    """
    if isinstance(plaintext, (bytes, bytearray, memoryview)):
        try:
            plaintext = bytes(plaintext).decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise AlecaFrameReadError("AlecaFrame payload is not valid UTF-8") from exc
    if isinstance(plaintext, str) and plaintext.startswith("\ufeff"):
        plaintext = plaintext[1:]
    try:
        obj = json.loads(plaintext)
    except (json.JSONDecodeError, ValueError) as exc:
        raise AlecaFrameReadError("AlecaFrame payload is not valid JSON") from exc
    if not isinstance(obj, Mapping):
        raise AlecaFrameReadError("AlecaFrame payload is not a JSON object")
    if "InventoryJson" in obj:
        inner = obj["InventoryJson"]
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except (json.JSONDecodeError, ValueError) as exc:
                raise AlecaFrameReadError("AlecaFrame InventoryJson field is not valid JSON") from exc
        if not isinstance(inner, Mapping):
            raise AlecaFrameReadError("AlecaFrame InventoryJson is not a JSON object")
        return dict(inner)
    return dict(obj)


def read_alecaframe(
    path: Path | str,
    *,
    retries: int = 5,
    retry_delay: float = 0.2,
) -> dict[str, Any]:
    """Read, decrypt and parse an AlecaFrame data file into the raw inventory dict.

    Retries up to ``retries`` times (sleeping ``retry_delay`` seconds between
    attempts) while the file is being rewritten / has bad padding or JSON - AlecaFrame
    overwrites it in place after missions and syncs.

    Raises
    ------
    FileNotFoundError
        The file does not exist (no retry: a missing cache is a normal state for the
        watcher; callers can also use :func:`try_read_alecaframe`).
    AlecaFrameReadError
        The file exists but could not be read, decrypted or parsed after all retries.
    """
    src = Path(path)
    attempts = max(1, int(retries))
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            raw = src.read_bytes()
        except FileNotFoundError:
            raise FileNotFoundError(errno.ENOENT, "AlecaFrame data file not found", src.name) from None
        except OSError as exc:
            last_exc = exc
        else:
            try:
                plaintext = decrypt_alecaframe(raw)
                return parse_alecaframe_plaintext(plaintext)
            except AlecaFrameReadError as exc:
                last_exc = exc
        if attempt + 1 < attempts and retry_delay > 0:
            time.sleep(retry_delay)
    if isinstance(last_exc, AlecaFrameReadError):
        raise last_exc
    raise AlecaFrameReadError(
        f"could not read AlecaFrame data file ({type(last_exc).__name__ if last_exc else 'unknown error'})"
    ) from last_exc


def try_read_alecaframe(
    path: Path | str,
    *,
    retries: int = 2,
    retry_delay: float = 0.1,
) -> dict[str, Any] | None:
    """Like :func:`read_alecaframe`, but returns ``None`` on any failure (no raise)."""
    try:
        return read_alecaframe(path, retries=retries, retry_delay=retry_delay)
    except (OSError, AlecaFrameError, ValueError) as exc:
        logger.debug("AlecaFrame read skipped (%s)", type(exc).__name__)
        return None


class AlecaFrameWatcher:
    """Watch ``lastData.dat`` for changes and deliver decrypted payloads.

    The watcher polls ``path`` every ``poll_interval`` seconds and compares
    ``(st_mtime_ns, st_size)`` with the last successfully delivered signature.  When
    the file changes it is read via :func:`read_alecaframe` (with ``retries`` /
    ``retry_delay`` for transient partial writes) and ``on_payload(raw_inventory)`` is
    called from the watcher thread.  Typical wiring::

        watcher = AlecaFrameWatcher(path, on_payload=lambda p: service.apply_raw_payload(p, "alecaframe"))
        watcher.start()
        ...
        watcher.stop()

    Behaviour:

    * missing file -> waiting, no error, no callback; the existing state is kept;
    * read/decrypt/parse failure -> ``on_error(exc)`` is called, ``last_error`` holds
      the exception class name, and the stored signature is reset so the next poll
      retries even if the repaired file has the same ``(mtime_ns, size)`` as the last
      successfully delivered one;
    * callback exception -> reported through ``on_error``; the watcher keeps running;
    * starting with an existing file delivers it immediately (first poll);
    * ``poll_once()`` runs one synchronous poll (handy for tests / manual triggers).

    ``on_error`` (optional) is called with the exception; its own exceptions are
    swallowed.  Nothing about the payload is logged.
    """

    def __init__(
        self,
        path: Path | str | None = None,
        on_payload: Callable[[dict[str, Any]], Any] | None = None,
        poll_interval: float = 1.0,
        *,
        retries: int = 5,
        retry_delay: float = 0.2,
        on_error: Callable[[Exception], Any] | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else paths.alecaframe_data_path()
        if not callable(on_payload):
            raise TypeError("AlecaFrameWatcher requires a callable on_payload")
        if poll_interval is None or float(poll_interval) <= 0:
            raise ValueError("poll_interval must be > 0")
        self.on_payload = on_payload
        self.poll_interval = float(poll_interval)
        self.retries = max(1, int(retries))
        self.retry_delay = max(0.0, float(retry_delay))
        self.on_error = on_error

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._signature: tuple[int, int] | None = None
        self._last_error: str | None = None
        self._delivered = 0
        self._last_delivered_at: float | None = None

    # ------------------------------------------------------------------ state
    @property
    def is_running(self) -> bool:
        """True while the background thread is alive."""
        thread = self._thread
        return thread is not None and thread.is_alive()

    @property
    def last_error(self) -> str | None:
        """Class name of the last error (never a message/path), or ``None``."""
        with self._lock:
            return self._last_error

    @property
    def delivered(self) -> int:
        """How many payloads have been delivered to ``on_payload``."""
        with self._lock:
            return self._delivered

    @property
    def last_delivered_at(self) -> float | None:
        """Unix time of the last successful delivery, or ``None``."""
        with self._lock:
            return self._last_delivered_at

    def status(self) -> dict[str, Any]:
        """Safe status dict for the UI: no payload data, no user path."""
        with self._lock:
            return {
                "running": self.is_running,
                "file": self.path.name,
                "exists": self.path.exists(),
                "delivered": self._delivered,
                "last_delivered_at": self._last_delivered_at,
                "last_error": self._last_error,
            }

    # ------------------------------------------------------------------ polling
    def _note_error(self, exc: BaseException) -> None:
        self._last_error = type(exc).__name__
        logger.warning("AlecaFrame watcher error (%s)", type(exc).__name__)
        callback = self.on_error
        if callback is not None:
            try:
                callback(exc if isinstance(exc, Exception) else Exception(type(exc).__name__))
            except Exception as nested:  # pragma: no cover - defensive
                logger.warning("AlecaFrame on_error callback failed (%s)", type(nested).__name__)

    def poll_once(self) -> bool:
        """Check the file once; deliver the payload if it changed.  Returns delivered?"""
        with self._lock:
            try:
                stat = self.path.stat()
            except FileNotFoundError:
                self._signature = None
                return False
            except OSError as exc:
                self._signature = None
                self._note_error(exc)
                return False
            signature = (int(stat.st_mtime_ns), int(stat.st_size))
            if signature == self._signature:
                return False
            try:
                payload = read_alecaframe(
                    self.path, retries=self.retries, retry_delay=self.retry_delay
                )
            except FileNotFoundError:
                self._signature = None
                return False
            except (AlecaFrameError, OSError) as exc:
                # Reset so a repaired file is retried even when its (mtime_ns, size)
                # matches the last successfully delivered signature (fast rewrite or
                # coarse mtime granularity).  The next poll re-reads the file.
                self._signature = None
                self._note_error(exc)
                return False
            # Signature committed before the callback: a failing callback must not
            # make the same payload loop forever; a new file change triggers a retry.
            self._signature = signature
            self._last_error = None
            try:
                self.on_payload(payload)
            except Exception as exc:
                self._note_error(exc)
            self._delivered += 1
            self._last_delivered_at = time.time()
            return True

    def _run(self) -> None:
        try:
            self.poll_once()
            while not self._stop.wait(self.poll_interval):
                self.poll_once()
        except Exception as exc:  # pragma: no cover - defensive: keep the thread contract
            self._note_error(exc)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> "AlecaFrameWatcher":
        """Start the background polling thread (idempotent); returns ``self``."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._stop.clear()
            thread = threading.Thread(target=self._run, name="havvframe-alecaframe", daemon=True)
            self._thread = thread
            thread.start()
            return self

    def stop(self, timeout: float = 2.0) -> None:
        """Signal the thread to stop and wait for it (safe to call when not running)."""
        with self._lock:
            thread = self._thread
            self._stop.set()
        # Join *without* holding the lock: a poll that is just starting needs it to
        # observe the stop event and exit (holding it here would stall the join).
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)
        with self._lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None

    def __enter__(self) -> "AlecaFrameWatcher":
        return self.start()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()
