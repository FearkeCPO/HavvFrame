"""Single-instance guard: second launch notifies + shows the primary's window."""
from __future__ import annotations

import getpass
import uuid

import pytest
from PySide6.QtCore import QObject, Signal

import havvframe.__main__ as entry
import havvframe.single_instance as si
from havvframe import __version__
from havvframe.core.config import AppConfig


def _name(prefix: str = "HavvFrame-test") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


class _ShowWindow:
    def __init__(self) -> None:
        self.show_calls = 0

    def show_and_raise(self) -> None:
        self.show_calls += 1


# ---------------------------------------------------------------------------
# Name
# ---------------------------------------------------------------------------
def test_default_server_name_is_per_user_and_hashed(monkeypatch):
    monkeypatch.delenv("HAVVFRAME_INSTANCE_NAME", raising=False)
    name = si.default_server_name()
    assert name.startswith("HavvFrame-")
    assert len(name) > len("HavvFrame-")
    user = getpass.getuser()
    if user:
        assert user.lower() not in name.lower()  # hashed, not the raw user name
    # Stable across calls in the same session.
    assert si.default_server_name() == name


def test_default_server_name_env_override(monkeypatch):
    monkeypatch.setenv("HAVVFRAME_INSTANCE_NAME", "HavvFrame-custom-test-42")
    assert si.default_server_name() == "HavvFrame-custom-test-42"


# ---------------------------------------------------------------------------
# Guard behaviour
# ---------------------------------------------------------------------------
def test_first_acquires_second_notifies_and_shows_window(qapp, wait_until):
    name = _name()
    first = si.SingleInstance(name, connect_timeout_ms=150, reply_timeout_ms=80)
    second = si.SingleInstance(name, connect_timeout_ms=150, reply_timeout_ms=80)
    window = _ShowWindow()
    try:
        assert first.acquire() is True
        assert first.is_primary
        first.bind_window(window)
        assert second.acquire() is False
        assert not second.is_primary
        assert wait_until(lambda: window.show_calls == 1)
        assert "show" in first.messages
    finally:
        second.close()
        first.close()
    assert first.is_primary is False


def test_second_launch_before_bind_window_shows_it_when_bound(qapp, wait_until):
    """Primary started with --no-window: the show request must not be lost."""
    name = _name()
    first = si.SingleInstance(name, connect_timeout_ms=150, reply_timeout_ms=80)
    second = si.SingleInstance(name, connect_timeout_ms=150, reply_timeout_ms=80)
    window = _ShowWindow()
    try:
        assert first.acquire() is True
        # Simulate a hidden-in-tray primary: no window bound yet when launch #2 arrives.
        assert second.acquire() is False
        assert wait_until(lambda: bool(first.messages))
        assert window.show_calls == 0
        first.bind_window(window)
        assert wait_until(lambda: window.show_calls == 1)
    finally:
        second.close()
        first.close()


def test_close_releases_name_for_next_primary(qapp, wait_until):
    name = _name()
    first = si.SingleInstance(name, connect_timeout_ms=150, reply_timeout_ms=80)
    assert first.acquire() is True
    first.close()
    assert first.is_primary is False
    first.close()  # idempotent

    third = si.SingleInstance(name, connect_timeout_ms=150, reply_timeout_ms=80)
    try:
        assert third.acquire() is True
        assert third.is_primary
    finally:
        third.close()


def test_acquire_is_idempotent(qapp):
    name = _name()
    guard = si.SingleInstance(name, connect_timeout_ms=150, reply_timeout_ms=80)
    try:
        assert guard.acquire() is True
        assert guard.acquire() is True
        assert guard.is_primary
    finally:
        guard.close()


def test_bind_window_fallback_to_plain_qt_methods(qapp, wait_until):
    """A window without show_and_raise() is restored through showNormal/raise_/activateWindow."""
    name = _name()
    first = si.SingleInstance(name, connect_timeout_ms=150, reply_timeout_ms=80)
    second = si.SingleInstance(name, connect_timeout_ms=150, reply_timeout_ms=80)
    calls: list[str] = []

    class _PlainWindow:
        def showNormal(self):
            calls.append("showNormal")

        def raise_(self):
            calls.append("raise_")

        def activateWindow(self):
            calls.append("activateWindow")

    try:
        assert first.acquire() is True
        first.bind_window(_PlainWindow())
        assert second.acquire() is False
        assert wait_until(lambda: "activateWindow" in calls)
        assert calls[:2] == ["showNormal", "raise_"]
    finally:
        second.close()
        first.close()


def test_unusable_pipe_degrades_to_running_without_guard(qapp, monkeypatch):
    guard = si.SingleInstance(_name())
    monkeypatch.setattr(guard, "_notify_primary", lambda: False)
    monkeypatch.setattr(guard, "_listen", lambda: False)
    try:
        # Better to run unguarded than to refuse to start.
        assert guard.acquire() is True
        assert guard.is_primary is False
    finally:
        guard.close()


# ---------------------------------------------------------------------------
# __main__ wiring
# ---------------------------------------------------------------------------
class _FakeGuard(QObject):
    show_requested = Signal()

    def __init__(self, result: bool = True) -> None:
        super().__init__()
        self.result = result
        self.acquire_calls = 0
        self.bound = None
        self.closed = 0

    def acquire(self) -> bool:
        self.acquire_calls += 1
        return self.result

    def bind_window(self, window) -> None:
        self.bound = window
        self.show_requested.connect(window.show_and_raise)

    def close(self) -> None:
        self.closed += 1


def test_main_secondary_instance_exits_zero_without_creating_controller(qapp, monkeypatch):
    guard = _FakeGuard(result=False)
    monkeypatch.setattr(entry, "SingleInstance", lambda: guard)
    monkeypatch.setattr("havvframe.logging_setup.setup_logging", lambda *a, **k: None)
    constructed: list[object] = []

    class _BoomApp:
        def __init__(self, *a, **k):
            constructed.append("controller")
            raise AssertionError("the second instance must not create a controller")

    monkeypatch.setattr("havvframe.app.HavvFrameApp", _BoomApp)
    rc = entry.main(["--no-window"])
    assert rc == 0
    assert guard.acquire_calls == 1
    assert guard.bound is None
    assert guard.closed >= 1
    assert constructed == []


class _FakeQtApp:
    """Stands in for the QApplication in the ``main()`` wiring test."""

    def __init__(self) -> None:
        self.quit_callbacks: list = []
        self.names: list[str] = []
        self.exec_calls = 0

        class _AboutToQuit:
            def __init__(self, outer):
                self._outer = outer

            def connect(self, fn):
                self._outer.quit_callbacks.append(fn)

        self.aboutToQuit = _AboutToQuit(self)

    def setApplicationName(self, name):
        self.names.append(name)

    def setOrganizationName(self, name):
        self.names.append(name)

    def setQuitOnLastWindowClosed(self, flag):
        pass

    def exec(self):
        self.exec_calls += 1
        for fn in list(self.quit_callbacks):
            fn()
        return 0


class _FakeController:
    def __init__(self, config) -> None:
        self.config = config
        self.started = 0
        self.shutdown_calls = 0
        self.demo_calls = 0

    def start(self):
        self.started += 1

    def shutdown(self):
        self.shutdown_calls += 1

    def run_demo(self, *a, **k):
        self.demo_calls += 1


class _FakeWindow:
    def __init__(self) -> None:
        self.show_calls = 0
        self.show_and_raise_calls = 0
        self.tray = None

    def show(self):
        self.show_calls += 1

    def show_and_raise(self):
        self.show_and_raise_calls += 1

    def set_tray(self, tray):
        self.tray = tray


@pytest.fixture
def patched_main(qapp, monkeypatch):
    """Patch Qt/app dependencies of ``__main__.main``; returns (guard, fake_app, controller, window)."""
    import PySide6.QtWidgets as qtwidgets

    import havvframe.overlay.hud as hud_mod

    guard = _FakeGuard(result=True)
    fake_qt = _FakeQtApp()
    holder: dict[str, object] = {}

    class _FakeQApplication:
        @classmethod
        def instance(cls):
            return fake_qt

        def __new__(cls, *a, **k):
            return fake_qt

    class _NoTray:
        @staticmethod
        def isSystemTrayAvailable():
            return False

    monkeypatch.setattr(qtwidgets, "QApplication", _FakeQApplication)
    monkeypatch.setattr(qtwidgets, "QSystemTrayIcon", _NoTray)
    monkeypatch.setattr(entry, "SingleInstance", lambda: guard)
    monkeypatch.setattr("havvframe.logging_setup.setup_logging", lambda *a, **k: None)
    monkeypatch.setattr(hud_mod, "ensure_dpi_awareness", lambda: None)

    config = AppConfig()
    monkeypatch.setattr("havvframe.core.config.load_config", lambda *a, **k: config)

    def _make_controller(cfg):
        controller = _FakeController(cfg)
        holder["controller"] = controller
        return controller

    def _make_window(controller):
        window = _FakeWindow()
        holder["window"] = window
        return window

    monkeypatch.setattr("havvframe.app.HavvFrameApp", _make_controller)
    monkeypatch.setattr("havvframe.ui.main_window.MainWindow", _make_window)
    return guard, fake_qt, holder


def test_main_primary_wires_single_instance_and_shows_window(patched_main):
    guard, fake_qt, holder = patched_main
    assert entry.main([]) == 0
    controller = holder["controller"]
    window = holder["window"]
    assert guard.acquire_calls == 1 and guard.closed >= 1
    assert guard.bound is window
    assert window.show_calls == 1
    assert controller.started == 1 and controller.shutdown_calls >= 1
    # A second launch arriving later shows the window through the bound window.
    guard.show_requested.emit()
    assert window.show_and_raise_calls == 1


def test_main_no_window_still_binds_window_for_second_launch(patched_main):
    guard, fake_qt, holder = patched_main
    assert entry.main(["--no-window"]) == 0
    window = holder["window"]
    assert window.show_calls == 0  # hidden in tray on first start
    assert guard.bound is window
    guard.show_requested.emit()
    assert window.show_and_raise_calls == 1  # second launch shows it


def test_main_demo_flag_still_runs_demo(patched_main, wait_until):
    guard, fake_qt, holder = patched_main
    assert entry.main(["--no-window", "--demo"]) == 0
    controller = holder["controller"]
    assert wait_until(lambda: controller.demo_calls >= 1, timeout=2.5)


def test_parser_flags_and_version_unchanged(capsys):
    parser = entry.build_parser()
    args = parser.parse_args(["--no-window", "--demo", "--debug"])
    assert args.no_window is True and args.demo is True and args.debug is True
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["--version"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert f"HavvFrame {__version__}" in out
