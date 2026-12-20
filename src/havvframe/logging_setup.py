"""Logging setup: rotating file in %LOCALAPPDATA%\\HavvFrame\\logs + console."""
from __future__ import annotations

import faulthandler
import logging
import sys
import threading
from logging.handlers import RotatingFileHandler

from .core.paths import logs_dir

_FAULT_FILE = None


def setup_logging(verbose: bool = False) -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # noqa: BLE001
            pass
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        fh = RotatingFileHandler(
            logs_dir() / "havvframe.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass
    if sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        root.addHandler(sh)


def install_crash_hooks() -> None:
    """Make crashes visible in the log file (windowed exe has no stderr).

    * uncaught exceptions in worker threads (``threading.excepthook``) — e.g. a
      ``BaseException`` such as ``asyncio.CancelledError`` that bypasses
      ``except Exception`` in a worker; previously such a thread died silently;
    * uncaught exceptions in the main thread;
    * native faults (access violation, stack overflow, abort) via faulthandler
      into ``logs/fault.log`` (all threads, append).
    """
    global _FAULT_FILE
    log = logging.getLogger("havvframe.crash")

    def _thread_hook(args) -> None:  # noqa: ANN001 - threading.ExceptHookArgs
        try:
            log.critical(
                "unhandled exception in thread %s",
                getattr(args.thread, "name", "?"),
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )
        except Exception:  # noqa: BLE001
            pass

    def _sys_hook(exc_type, exc_value, tb) -> None:
        try:
            log.critical("unhandled exception in main thread", exc_info=(exc_type, exc_value, tb))
        except Exception:  # noqa: BLE001
            pass

    threading.excepthook = _thread_hook
    sys.excepthook = _sys_hook
    try:
        if _FAULT_FILE is None:
            _FAULT_FILE = open(logs_dir() / "fault.log", "a", encoding="utf-8")
        faulthandler.enable(file=_FAULT_FILE, all_threads=True)
    except Exception:  # noqa: BLE001
        pass
