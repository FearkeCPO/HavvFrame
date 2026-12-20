"""HavvFrameApp v0.1.1 behaviour: settings persistence, HUD offsets, selfcheck, launch errors."""
from __future__ import annotations

import sys
import threading
import time
from typing import Any

import pytest

from havvframe import __version__
from havvframe import launcher
from havvframe.core.config import HUD_OFFSET_MAX, HUD_OFFSET_MIN, AppConfig, load_config


@pytest.fixture
def make_app(qapp, temp_data_dir):
    """Factory for a real HavvFrameApp isolated in a temp data dir (no watchers started)."""
    created: list[Any] = []

    def _make(config: AppConfig | None = None, *, create_overlay: bool = False):
        from havvframe.app import HavvFrameApp

        app = HavvFrameApp(config or AppConfig(), create_overlay=create_overlay)
        created.append(app)
        return app

    yield _make
    for app in created:
        try:
            app.shutdown()
        except Exception:  # noqa: BLE001
            pass


@pytest.fixture
def recorder(qapp):
    """Collect app.notice/error emissions (works across worker threads)."""
    notices: list[str] = []
    errors: list[str] = []
    results: list[Any] = []
    return {"notices": notices, "errors": errors, "results": results}


def _wire(app, recorder):
    app.notice.connect(lambda text: recorder["notices"].append(text))
    app.error.connect(lambda text: recorder["errors"].append(text))
    app.selfcheck_done.connect(lambda checks: recorder["results"].append(checks))


# ---------------------------------------------------------------------------
# game_dir
# ---------------------------------------------------------------------------
def test_set_game_dir_persists_to_config_file(make_app, recorder, temp_data_dir):
    app = make_app()
    _wire(app, recorder)
    assert app.status()["game_dir_configured"] is False

    app.set_game_dir(r"D:\Games\Warframe")
    assert app.config.game_dir == r"D:\Games\Warframe"
    assert load_config().game_dir == r"D:\Games\Warframe"  # written to config.json
    assert app.status()["game_dir_configured"] is True
    assert any("Папка Warframe" in n for n in recorder["notices"])

    # Same value again → no-op, no extra notice.
    count = len(recorder["notices"])
    app.set_game_dir(r"D:\Games\Warframe")
    assert len(recorder["notices"]) == count

    # Empty string resets to auto-detect.
    app.set_game_dir("   ")
    assert app.config.game_dir == ""
    assert load_config().game_dir == ""
    assert app.status()["game_dir_configured"] is False


def test_autodetect_game_dir_found_and_missing(make_app, recorder, monkeypatch, tmp_path):
    app = make_app()
    _wire(app, recorder)
    found = str(tmp_path / "SteamLibrary" / "Warframe")
    monkeypatch.setattr(
        launcher, "find_warframe", lambda *a, **k: {"found": True, "game_dir": found, "source": "steam_library"}
    )
    assert app.autodetect_game_dir() == found
    assert app.config.game_dir == found
    assert load_config().game_dir == found
    assert any("найдена" in n.lower() for n in recorder["notices"])

    monkeypatch.setattr(launcher, "find_warframe", lambda *a, **k: {"found": False})
    assert app.autodetect_game_dir() is None
    assert app.config.game_dir == found  # unchanged
    assert any("не найдена" in e.lower() for e in recorder["errors"])

    monkeypatch.setattr(launcher, "find_warframe", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert app.autodetect_game_dir() is None


# ---------------------------------------------------------------------------
# HUD offset
# ---------------------------------------------------------------------------
def test_set_hud_offset_persists_clamps_and_is_idempotent(make_app, recorder):
    app = make_app()
    _wire(app, recorder)
    assert app.status()["hud_offset"] == {"x": 0, "y": 0}

    app.set_hud_offset(40, -15)
    assert (app.config.hud_offset_x, app.config.hud_offset_y) == (40, -15)
    loaded = load_config()
    assert (loaded.hud_offset_x, loaded.hud_offset_y) == (40, -15)
    assert app.status()["hud_offset"] == {"x": 40, "y": -15}
    assert any("HUD-сдвиг" in n for n in recorder["notices"])

    count = len(recorder["notices"])
    app.set_hud_offset(40, -15)
    assert len(recorder["notices"]) == count  # no-op

    app.set_hud_offset(99999, -99999)
    assert (app.config.hud_offset_x, app.config.hud_offset_y) == (HUD_OFFSET_MAX, HUD_OFFSET_MIN)
    assert (load_config().hud_offset_x, load_config().hud_offset_y) == (HUD_OFFSET_MAX, HUD_OFFSET_MIN)

    # Partial update keeps the other axis.
    app.set_hud_offset(x=5)
    assert (app.config.hud_offset_x, app.config.hud_offset_y) == (5, HUD_OFFSET_MIN)
    # Garbage is ignored in favour of the current value.
    app.set_hud_offset("oops", None)  # type: ignore[arg-type]
    assert app.config.hud_offset_x == 5


class _OverlayBase:
    """Common fake-overlay plumbing (methods the app calls on shutdown/clear)."""

    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}
        self.closed = 0
        self.cards: list[Any] = []
        self.cleared = 0
        self.hidden = 0
        self.is_visible = False
        self.updates = 0

    def set_cards(self, cards):
        self.cards = list(cards)

    def hide_overlay(self):
        self.hidden += 1

    def show_overlay(self):
        self.is_visible = True

    def clear(self):
        self.cleared += 1

    def update(self):
        self.updates += 1

    def close(self):
        self.closed += 1

    def deleteLater(self):
        pass


def test_overlay_receives_offsets_from_config(make_app, monkeypatch):
    seen: list[dict[str, Any]] = []

    class _NewOverlay(_OverlayBase):
        def __init__(self, *args, **kwargs):
            super().__init__()
            seen.append(dict(kwargs))
            self.kwargs = dict(kwargs)
            self.offset = [kwargs.get("offset_x", 0), kwargs.get("offset_y", 0)]

        def set_offset(self, x, y):
            self.offset = [int(x), int(y)]

    monkeypatch.setattr("havvframe.app.HudOverlay", _NewOverlay)
    app = make_app(AppConfig(hud_offset_x=30, hud_offset_y=-20), create_overlay=True)
    assert isinstance(app._overlay, _NewOverlay)
    assert seen and seen[0]["offset_x"] == 30 and seen[0]["offset_y"] == -20
    assert seen[0]["foreground_watch"] is True
    assert seen[0]["catalog"] is app.catalog
    assert app._overlay_offset_kwargs is True
    assert app.status()["overlay"]["available"] is True

    # Live update goes through the overlay's setter (no recreation).
    app.set_hud_offset(55, 10)
    assert app._overlay.offset == [55, 10]
    assert (app.config.hud_offset_x, app.config.hud_offset_y) == (55, 10)


def test_overlay_falls_back_when_offsets_not_supported(make_app, monkeypatch):
    class _OldOverlay(_OverlayBase):
        def __init__(self, *args, **kwargs):
            super().__init__()
            if "offset_x" in kwargs or "offset_y" in kwargs:
                raise TypeError("HudOverlay.__init__() got an unexpected keyword argument 'offset_x'")
            self.kwargs = dict(kwargs)

    monkeypatch.setattr("havvframe.app.HudOverlay", _OldOverlay)
    app = make_app(AppConfig(hud_offset_x=30, hud_offset_y=-20), create_overlay=True)
    assert isinstance(app._overlay, _OldOverlay)
    assert "offset_x" not in app._overlay.kwargs and "offset_y" not in app._overlay.kwargs
    assert app._overlay_offset_kwargs is False
    # Changing the offset still persists and does not crash on the old overlay.
    app.set_hud_offset(15, 5)
    assert (app.config.hud_offset_x, app.config.hud_offset_y) == (15, 5)
    assert isinstance(app._overlay, _OldOverlay)


def test_overlay_unrelated_type_error_is_not_swallowed(make_app, monkeypatch):
    class _BrokenOverlay:
        def __init__(self, *args, **kwargs):
            raise TypeError("broken constructor argument")

    monkeypatch.setattr("havvframe.app.HudOverlay", _BrokenOverlay)
    with pytest.raises(TypeError, match="broken constructor argument"):
        make_app(AppConfig(hud_offset_x=1), create_overlay=True)


def test_overlay_constructor_only_support_rebuilds_on_change(make_app, monkeypatch):
    created: list[Any] = []

    class _CtorOnlyOverlay(_OverlayBase):
        def __init__(self, *args, **kwargs):
            super().__init__()
            created.append(self)
            self.kwargs = dict(kwargs)
            self._ox = kwargs.get("offset_x", 0)
            self._oy = kwargs.get("offset_y", 0)

    # No set_offset and no plain public/private offset attributes → recreate path.
    del_attrs = ("set_offset", "set_hud_offset", "set_offsets")
    monkeypatch.setattr("havvframe.app.HudOverlay", _CtorOnlyOverlay)
    app = make_app(AppConfig(hud_offset_x=5, hud_offset_y=6), create_overlay=True)
    old = app._overlay
    assert old is created[0] and old.kwargs["offset_x"] == 5
    app.set_hud_offset(12, 13)
    assert app._overlay is not old
    assert len(created) == 2
    assert app._overlay.kwargs["offset_x"] == 12 and app._overlay.kwargs["offset_y"] == 13
    assert old.closed == 1
    assert not hasattr(old, "set_offset") and not any(hasattr(old, a) for a in del_attrs)


def test_real_hud_overlay_accepts_offsets_and_set_offset(make_app):
    """Integration with the v011-compat HUD API: constructor kwargs + live set_offset."""
    from havvframe.overlay.hud import HudOverlay

    app = make_app(AppConfig(hud_offset_x=30, hud_offset_y=-12), create_overlay=True)
    overlay = app._overlay
    assert isinstance(overlay, HudOverlay)
    assert app._overlay_offset_kwargs is True
    assert (overlay.offset_x, overlay.offset_y) == (30, -12)
    assert overlay.offsets == (30, -12)

    app.set_hud_offset(44, -7)
    assert (overlay.offset_x, overlay.offset_y) == (44, -7)
    assert app._overlay is overlay  # live update, no recreation


# ---------------------------------------------------------------------------
# selfcheck (background thread)
# ---------------------------------------------------------------------------
def _check(check_id: str, level: str = "ok") -> dict[str, Any]:
    return {
        "id": check_id,
        "title": f"Проверка {check_id}",
        "ok": level == "ok",
        "level": level,
        "detail": "детали",
        "hint": "" if level == "ok" else "подсказка",
    }


def test_run_selfcheck_runs_in_background_and_emits(make_app, recorder, monkeypatch, wait_until):
    app = make_app()
    _wire(app, recorder)
    captured: dict[str, Any] = {}

    def fake_run(app_arg, **kwargs):
        captured["app"] = app_arg
        captured["screen_size"] = kwargs.get("screen_size")
        return [_check("catalog"), _check("market", "warn")]

    monkeypatch.setattr("havvframe.app.selfcheck.run_selfcheck", fake_run)
    started = time.monotonic()
    app.run_selfcheck()
    assert time.monotonic() - started < 0.5  # returns immediately (worker thread)
    assert wait_until(lambda: bool(recorder["results"]))
    checks = recorder["results"][0]
    assert [c["id"] for c in checks] == ["catalog", "market"]
    assert captured["app"] is app
    # screen_size comes from the Qt main thread (offscreen: some positive size or None).
    assert "screen_size" in captured
    assert recorder["errors"] == []


def test_run_selfcheck_stale_result_is_dropped(make_app, recorder, monkeypatch, wait_until):
    app = make_app()
    _wire(app, recorder)
    gate = threading.Event()
    call_no = {"n": 0}

    def fake_run(app_arg, **kwargs):
        call_no["n"] += 1
        if call_no["n"] == 1:
            gate.wait(3.0)
            return [_check("stale")]
        return [_check("fresh")]

    monkeypatch.setattr("havvframe.app.selfcheck.run_selfcheck", fake_run)
    app.run_selfcheck()  # slow first run
    app.run_selfcheck()  # second run supersedes it
    assert wait_until(lambda: bool(recorder["results"]))
    assert [c["id"] for c in recorder["results"][0]] == ["fresh"]
    gate.set()
    time.sleep(0.15)
    _ = app._on_tick  # keep the loop pumping
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        wait_until(lambda: False, timeout=0.02)
        if call_no["n"] >= 2:
            break
    assert len(recorder["results"]) == 1  # stale result ignored


def test_run_selfcheck_crash_is_reported_as_failure(make_app, recorder, monkeypatch, wait_until):
    app = make_app()
    _wire(app, recorder)

    def boom(app_arg, **kwargs):
        raise RuntimeError("selfcheck exploded")

    monkeypatch.setattr("havvframe.app.selfcheck.run_selfcheck", boom)
    app.run_selfcheck()
    assert wait_until(lambda: bool(recorder["results"]))
    checks = recorder["results"][0]
    assert len(checks) == 1
    assert checks[0]["level"] == "fail" and checks[0]["ok"] is False
    assert "RuntimeError" in checks[0]["detail"]


# ---------------------------------------------------------------------------
# logs dir
# ---------------------------------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="os.startfile is Windows-only")
def test_open_logs_dir_uses_startfile(make_app, recorder, monkeypatch, temp_data_dir):
    app = make_app()
    _wire(app, recorder)
    opened: list[str] = []
    monkeypatch.setattr("havvframe.app.os.startfile", lambda path: opened.append(path), raising=False)
    assert app.open_logs_dir() is True
    assert opened == [str(temp_data_dir / "logs")]
    assert (temp_data_dir / "logs").is_dir()
    assert any("логов" in n.lower() for n in recorder["notices"])

    def fail(path):
        raise OSError("no shell")

    monkeypatch.setattr("havvframe.app.os.startfile", fail, raising=False)
    assert app.open_logs_dir() is False
    assert any("Не удалось открыть папку логов" in e for e in recorder["errors"])


# ---------------------------------------------------------------------------
# launch_game error mapping
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("exc", "channel", "expected"),
    [
        (launcher.WarframeAlreadyRunningError("running"), "notices", "Warframe уже запущена"),
        (launcher.SteamNotRunningError("no steam"), "errors", "Steam не запущен"),
        (launcher.WarframeNotFoundError("not found"), "errors", "Warframe не найдена"),
        (launcher.LauncherError("os error"), "errors", "Не удалось запустить Warframe"),
        (RuntimeError("weird"), "errors", "Не удалось запустить Warframe"),
    ],
)
def test_launch_game_maps_errors_to_friendly_russian(
    make_app, recorder, monkeypatch, wait_until, exc, channel, expected
):
    app = make_app(AppConfig(game_dir=r"D:\Configured\Warframe"))
    _wire(app, recorder)
    calls: list[dict[str, Any]] = []

    def fake_launch(**kwargs):
        calls.append(kwargs)
        raise exc

    monkeypatch.setattr(launcher, "launch_warframe", fake_launch)
    app.launch_game()
    assert wait_until(lambda: bool(recorder[channel]))
    assert expected in recorder[channel][0]
    assert calls and calls[0]["game_dir"] == r"D:\Configured\Warframe"
    assert calls[0]["allow_running"] is False
    assert calls[0]["mode"] == "direct"
    other = "errors" if channel == "notices" else "notices"
    assert recorder[other] == []


def test_launch_game_success_notice(make_app, recorder, monkeypatch, wait_until):
    app = make_app()
    _wire(app, recorder)
    seen: list[dict[str, Any]] = []

    class _Proc:
        pass

    def fake_launch(**kwargs):
        seen.append(kwargs)
        return _Proc()

    monkeypatch.setattr(launcher, "launch_warframe", fake_launch)
    app.launch_game()
    assert wait_until(lambda: bool(recorder["notices"]))
    assert "Warframe запускается" in recorder["notices"][0]
    assert seen and seen[0]["game_dir"] is None
    assert recorder["errors"] == []


def test_status_version_and_defaults(make_app):
    app = make_app()
    st = app.status()
    assert st["version"] == __version__
    assert st["hud_offset"] == {"x": 0, "y": 0}
    assert st["game_dir_configured"] is False
    assert "ee_log" in st and "aleca" in st


# --------------------------------------------------------------------------- 0.3.8: ducat threshold
def test_set_ducat_min_ratio_persists_and_clamps(make_app, temp_data_dir):
    app = make_app()
    assert app.config.ducat_min_ratio == 10
    app.set_ducat_min_ratio(11)
    assert app.config.ducat_min_ratio == 11
    assert load_config().ducat_min_ratio == 11  # written to config.json
    app.set_ducat_min_ratio(1000)
    assert app.config.ducat_min_ratio == 100
    app.set_ducat_min_ratio(0)
    assert app.config.ducat_min_ratio == 1
    app.set_ducat_min_ratio("бред")
    assert app.config.ducat_min_ratio == 10
