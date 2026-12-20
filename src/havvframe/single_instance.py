"""Single-instance guard for HavvFrame (QLocalServer / QLocalSocket).

Two HavvFrame processes would both listen to DBWIN (only one can own the shared
buffer) and would draw two HUDs on top of each other.  This module makes the
second launch hand a "show" request to the first one and exit::

    guard = SingleInstance()          # per-user pipe name
    if not guard.acquire():           # someone is already running
        return 0                      # "show" was sent to the primary
    ...
    guard.bind_window(window)         # primary shows its window on request
    ...
    guard.close()                     # cleanup (remove the pipe/socket)

Design notes
------------
* The server name is derived from the Windows user name (``HavvFrame-<user>``)
  so two logged-in users (or two test runs with ``HAVVFRAME_INSTANCE_NAME``) do
  not block each other.
* ``acquire()`` first tries to connect to an existing server; only when nobody
  answers does it start listening.  On Windows named pipes disappear with the
  owning process, so there is no stale-pipe cleanup (and no ``removeServer``
  that could steal a pipe from a just-starting instance).  On POSIX the stale
  socket file is removed before listening.
* A request that arrives before :meth:`bind_window` is remembered and the window
  is shown as soon as it is bound — so a primary started with ``--no-window``
  (hidden in the tray) still shows its window on the second launch.
* Signals are plain Qt signals; the primary lives on the Qt main thread and the
  socket callbacks run there.  The secondary only uses the synchronous
  ``waitFor*`` calls, so it works before/without an event loop.

The guard never touches the network or the game; it only opens a local named
pipe (``\\\\.\\pipe\\...`` on Windows, a socket file on POSIX).
"""
from __future__ import annotations

import getpass
import hashlib
import logging
import os
import sys
import time
from typing import Any, Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger("havvframe.single_instance")

__all__ = [
    "DEFAULT_SERVER_PREFIX",
    "SHOW_MESSAGE",
    "SingleInstance",
    "default_server_name",
]

DEFAULT_SERVER_PREFIX = "HavvFrame"
#: Normalised messages the primary treats as "bring the window to the front".
SHOW_MESSAGES = frozenset({"show", "activate", "open", "show-window"})
SHOW_MESSAGE = b"show\n"
ACK_MESSAGE = b"ok\n"

_CONNECT_TIMEOUT_MS = 500
_REPLY_TIMEOUT_MS = 500


def default_server_name() -> str:
    """Per-user pipe/socket name: ``HavvFrame-<username>`` (or env override).

    ``HAVVFRAME_INSTANCE_NAME`` overrides the name (used by tests and portable
    parallel runs).  The user name is shortened to a stable token so the name is
    valid on every platform and does not leak into logs.
    """
    override = os.environ.get("HAVVFRAME_INSTANCE_NAME", "").strip()
    if override:
        return override
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no user database / sandboxed process
        user = ""
    token = ""
    if user:
        token = hashlib.sha1(user.encode("utf-8", "replace")).hexdigest()[:10]
    return f"{DEFAULT_SERVER_PREFIX}-{token}" if token else f"{DEFAULT_SERVER_PREFIX}-default"


class SingleInstance(QObject):
    """Own the per-user single-instance pipe, or notify the running primary.

    ``acquire()`` returns ``True`` when this process may start the application
    (either it became the primary, or the guard could not be created at all and
    the app should run unguarded rather than refuse to start).  It returns
    ``False`` only when another live instance answered and was asked to show its
    window.
    """

    #: Emitted on the primary when a second launch asks to show the window.
    show_requested = Signal()

    def __init__(
        self,
        server_name: Optional[str] = None,
        parent: Optional[QObject] = None,
        *,
        connect_timeout_ms: int = _CONNECT_TIMEOUT_MS,
        reply_timeout_ms: int = _REPLY_TIMEOUT_MS,
    ) -> None:
        super().__init__(parent)
        self.server_name = server_name or default_server_name()
        self._connect_timeout_ms = max(10, int(connect_timeout_ms))
        self._reply_timeout_ms = max(10, int(reply_timeout_ms))
        self._server: Optional[QLocalServer] = None
        self._links: list[QLocalSocket] = []
        self._buffers: dict[int, bytes] = {}
        self._messages: list[str] = []
        self._is_primary = False
        self._pending_show = False
        self._window_bound = False
        self._closed = False

    # ------------------------------------------------------------------ state
    @property
    def is_primary(self) -> bool:
        """True when this object is listening and owns the pipe."""
        return bool(self._is_primary and self._server is not None)

    @property
    def messages(self) -> list[str]:
        """Messages received from secondary launches (for tests/diagnostics)."""
        return list(self._messages)

    # ------------------------------------------------------------------ public
    def acquire(self) -> bool:
        """Try to become primary; otherwise ask the running instance to show.

        Returns ``True`` if the app should continue starting, ``False`` if
        another instance is already running (and has been notified).
        """
        if self._is_primary:
            return True
        if self._notify_primary():
            self._is_primary = False
            log.info("another HavvFrame instance is running; asked it to show its window")
            return False
        if self._listen():
            self._is_primary = True
            self._closed = False
            log.info("single-instance guard active (%s)", self.server_name)
            return True
        # The primary may have started listening between our probe and listen().
        if self._notify_primary():
            self._is_primary = False
            log.info("another HavvFrame instance is running (started concurrently)")
            return False
        # The local pipe is unusable for an unexpected reason: running without
        # the guard is better than refusing to start at all.
        log.warning("single-instance guard unavailable (%s); starting without it", self.server_name)
        return True

    def bind_window(self, window: Any) -> None:
        """Show ``window`` (and bring it to front) when another launch asks.

        ``window`` only needs a ``show_and_raise()`` method (``MainWindow`` has
        one).  A request that arrived before binding is applied immediately.
        """

        def _show() -> None:
            self._pending_show = False
            try:
                window.show_and_raise()
            except Exception:  # noqa: BLE001 - fall back to plain Qt methods
                try:
                    window.showNormal()
                    window.raise_()
                    window.activateWindow()
                except Exception:  # noqa: BLE001 - never break the event loop
                    log.warning("could not show the main window on second launch", exc_info=True)

        self.show_requested.connect(_show)
        self._window_bound = True
        if self._pending_show:
            self._pending_show = False
            QTimer.singleShot(0, _show)

    def close(self) -> None:
        """Stop listening and drop client sockets (safe to call repeatedly)."""
        if self._closed:
            return
        self._closed = True
        for sock in list(self._links):
            try:
                sock.abort()
            except Exception:  # noqa: BLE001
                pass
        self._links.clear()
        self._buffers.clear()
        server = self._server
        self._server = None
        was_primary = self._is_primary
        self._is_primary = False
        if server is not None:
            try:
                server.close()
            except Exception:  # noqa: BLE001
                pass
            if was_primary and sys.platform != "win32":
                try:
                    QLocalServer.removeServer(self.server_name)
                except Exception:  # noqa: BLE001
                    pass
            try:
                server.deleteLater()
            except Exception:  # noqa: BLE001
                pass

    release = close

    # ------------------------------------------------------------------ server
    def _listen(self) -> bool:
        server = QLocalServer(self)
        try:
            if hasattr(QLocalServer, "SocketOption") and hasattr(
                QLocalServer.SocketOption, "UserAccessOption"
            ):
                server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        except Exception:  # noqa: BLE001 - option is best-effort (POSIX permissions)
            pass
        server.newConnection.connect(self._on_new_connection)
        if sys.platform != "win32":
            # POSIX sockets may be left behind by a crashed process; on Windows
            # named pipes vanish with the process and removeServer() is a no-op
            # (and could race with a concurrently starting instance).
            try:
                QLocalServer.removeServer(self.server_name)
            except Exception:  # noqa: BLE001
                pass
        if not server.listen(self.server_name):
            log.warning(
                "could not listen on the single-instance pipe (%s): %s",
                self.server_name,
                server.errorString(),
            )
            try:
                server.deleteLater()
            except Exception:  # noqa: BLE001
                pass
            return False
        self._server = server
        return True

    def _on_new_connection(self) -> None:
        server = self._server
        if server is None:
            return
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()
            if sock is None:
                break
            self._attach(sock)

    def _attach(self, sock: QLocalSocket) -> None:
        self._links.append(sock)
        sock.readyRead.connect(lambda s=sock: self._read_from(s))
        sock.disconnected.connect(lambda s=sock: self._drop(s))
        if sock.bytesAvailable():
            self._read_from(sock)

    def _drop(self, sock: QLocalSocket) -> None:
        self._buffers.pop(id(sock), None)
        try:
            self._links.remove(sock)
        except ValueError:
            pass
        try:
            sock.deleteLater()
        except Exception:  # noqa: BLE001
            pass

    def _read_from(self, sock: QLocalSocket) -> None:
        try:
            data = bytes(sock.readAll())
        except Exception:  # noqa: BLE001
            data = b""
        key = id(sock)
        buf = self._buffers.get(key, b"") + data
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            text = line.decode("utf-8", "replace").strip().lower()
            if not text:
                continue
            self._messages.append(text)
            self._handle_message(text)
            try:
                sock.write(ACK_MESSAGE)
                sock.flush()
            except Exception:  # noqa: BLE001
                pass
        self._buffers[key] = buf

    def _handle_message(self, text: str) -> None:
        if text in SHOW_MESSAGES or text.startswith("show"):
            self._request_show()
        elif text == "ping":
            pass
        else:
            log.info("single-instance: unknown request %r; showing the window", text[:32])
            self._request_show()

    def _request_show(self) -> None:
        """Emit the show signal; remember it if no window has been bound yet."""
        if not self._window_bound:
            self._pending_show = True
        self.show_requested.emit()

    # ------------------------------------------------------------------ client
    def _notify_primary(self) -> bool:
        """Connect to the primary and send "show"; True if it answered."""
        from PySide6.QtCore import QCoreApplication

        sock = QLocalSocket()
        try:
            sock.connectToServer(self.server_name)
            if not sock.waitForConnected(self._connect_timeout_ms):
                return False
            sock.write(SHOW_MESSAGE)
            try:
                sock.flush()
                sock.waitForBytesWritten(self._connect_timeout_ms)
            except Exception:  # noqa: BLE001
                pass
            # Wait (briefly) for the acknowledgement so the message is delivered
            # before the secondary process exits.  Pump events while waiting: in
            # the usual two-process case the primary's own event loop answers in
            # milliseconds; when primary and secondary share one process (tests),
            # pumping lets the server accept the connection.
            deadline = time.monotonic() + self._reply_timeout_ms / 1000.0
            got = b""
            while b"\n" not in got and time.monotonic() < deadline:
                try:
                    QCoreApplication.processEvents()
                except Exception:  # noqa: BLE001
                    pass
                if sock.bytesAvailable() > 0:
                    got += bytes(sock.readAll())
                    continue
                remaining = max(1, int((deadline - time.monotonic()) * 1000))
                try:
                    sock.waitForReadyRead(min(20, remaining))
                except Exception:  # noqa: BLE001
                    pass
            # A graceful close flushes pending bytes; abort() could drop the
            # "show" message before the server reads it.
            try:
                sock.disconnectFromServer()
                if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
                    sock.waitForDisconnected(max(100, self._reply_timeout_ms))
            except Exception:  # noqa: BLE001
                pass
            return True
        except Exception:  # noqa: BLE001 - any failure means "nobody is listening"
            return False
        finally:
            try:
                sock.abort()
            except Exception:  # noqa: BLE001
                pass
            try:
                sock.deleteLater()
            except Exception:  # noqa: BLE001
                pass
