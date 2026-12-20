"""Launcher v0.1.1: config.game_dir, friendly errors, Steam check, no real launches."""
from __future__ import annotations

import pytest

import havvframe.launcher as launcher


def _make_install(root):
    wf = root / "Warframe"
    wf.mkdir(parents=True, exist_ok=True)
    exe = wf / "Warframe.x64.exe"
    exe.write_bytes(b"MZ")
    tools = wf / "Tools"
    tools.mkdir()
    (tools / "Launcher.exe").write_bytes(b"MZ")
    return wf, exe


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------
def test_find_warframe_respects_configured_game_dir(tmp_path):
    wf, exe = _make_install(tmp_path)
    info = launcher.find_warframe(str(wf), include_discovered=False)
    assert info["found"] is True
    assert info["source"] == "config"
    assert info["game_dir"] == str(wf)
    assert info["exe"] == str(exe)
    assert info["searched"][0] == str(wf)


def test_find_warframe_accepts_exe_path_and_parent_folder(tmp_path):
    wf, exe = _make_install(tmp_path)
    # Full path to Warframe.x64.exe.
    info = launcher.find_warframe(str(exe), include_discovered=False)
    assert info["found"] is True and info["exe"] == str(exe)
    # The Steam "common" folder (parent of Warframe) also works.
    info2 = launcher.find_warframe(str(tmp_path), include_discovered=False)
    assert info2["found"] is True and info2["game_dir"] == str(wf)


def test_find_warframe_missing_dir_does_not_find(tmp_path):
    info = launcher.find_warframe(str(tmp_path / "nope"), include_discovered=False)
    assert info["found"] is False
    assert info["exe"] is None
    empty = tmp_path / "empty"
    empty.mkdir()
    info2 = launcher.find_warframe(str(empty), include_discovered=False)
    assert info2["found"] is False


# ---------------------------------------------------------------------------
# Plan building
# ---------------------------------------------------------------------------
def test_build_launch_plan_uses_config_dir_and_strips_proxy_env(tmp_path, monkeypatch):
    wf, exe = _make_install(tmp_path)
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: True)
    base_env = {
        "PATH": "C:\\Windows",
        "HTTPS_PROXY": "http://127.0.0.1:8080",
        "HTTP_PROXY": "http://127.0.0.1:8080",
        "ALL_PROXY": "socks5://127.0.0.1:9",
        "NO_PROXY": "",
        "https_proxy": "x",
        "SSL_CERT_FILE": "ca.pem",
        "CURL_CA_BUNDLE": "ca.pem",
        "KEEP_ME": "1",
    }
    plan = launcher.build_launch_plan(
        "direct", game_dir=str(wf), base_env=base_env, discovery=launcher.find_warframe(str(wf), include_discovered=False)
    )
    assert plan.mode == "direct"
    assert plan.command[0] == str(exe)
    assert plan.cwd == str(wf)
    assert plan.exe == str(exe)
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "https_proxy", "SSL_CERT_FILE", "CURL_CA_BUNDLE"):
        assert key not in plan.env
    assert plan.env["KEEP_ME"] == "1"
    assert plan.notes == []  # Steam running, launcher present


def test_build_launch_plan_notes_missing_steam_and_launcher(tmp_path, monkeypatch):
    wf = tmp_path / "Warframe"
    wf.mkdir()
    (wf / "Warframe.x64.exe").write_bytes(b"MZ")  # no Tools/Launcher.exe
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: False)
    info = launcher.find_warframe(str(wf), include_discovered=False)
    plan = launcher.build_launch_plan("direct", game_dir=str(wf), base_env={}, discovery=info)
    assert any("Launcher.exe" in n for n in plan.notes)
    assert any("Steam is not running" in n for n in plan.notes)


def test_not_found_error_is_friendly_and_has_no_paths():
    discovery = {"found": False, "exe": None, "searched": [r"C:\Users\Alice\Steam\Warframe"]}
    with pytest.raises(launcher.WarframeNotFoundError) as excinfo:
        launcher.build_launch_plan("direct", discovery=discovery, base_env={})
    msg = str(excinfo.value)
    assert "not found" in msg.lower()
    assert "settings" in msg.lower()
    assert "Alice" not in msg


def test_unknown_mode_raises_value_error(tmp_path, monkeypatch):
    wf, _exe = _make_install(tmp_path)
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: True)
    info = launcher.find_warframe(str(wf), include_discovered=False)
    with pytest.raises(ValueError):
        launcher.build_launch_plan("bogus", discovery=info, base_env={})


# ---------------------------------------------------------------------------
# launch_warframe: guards + process creation (no real game is ever started)
# ---------------------------------------------------------------------------
def test_dry_run_never_checks_processes_or_starts(tmp_path, monkeypatch):
    wf, _exe = _make_install(tmp_path)

    def _should_not_run(*a, **k):
        raise AssertionError("dry-run must not query running processes")

    monkeypatch.setattr(launcher, "is_warframe_running", _should_not_run)
    # build_launch_plan() only adds a note when Steam is not running; it never
    # starts anything.  Keep that probe deterministic.
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: True)
    monkeypatch.setattr(launcher, "_find_steam_exe", lambda: None)
    plan = launcher.launch_warframe("direct", dry_run=True, game_dir=str(wf))
    assert isinstance(plan, launcher.LaunchPlan)
    assert plan.command[0] == str(wf / "Warframe.x64.exe")


def test_launch_refuses_when_warframe_already_running(monkeypatch, tmp_path):
    wf, _exe = _make_install(tmp_path)
    monkeypatch.setattr(launcher, "is_warframe_running", lambda: True)
    monkeypatch.setattr(
        launcher, "build_launch_plan", lambda *a, **k: (_ for _ in ()).throw(AssertionError("plan built"))
    )
    with pytest.raises(launcher.WarframeAlreadyRunningError):
        launcher.launch_warframe("direct", game_dir=str(wf))


def test_launch_direct_requires_steam(monkeypatch, tmp_path):
    wf, _exe = _make_install(tmp_path)
    monkeypatch.setattr(launcher, "is_warframe_running", lambda: False)
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: False)
    monkeypatch.setattr(launcher, "_find_steam_exe", lambda: None)
    factory_called: list = []
    with pytest.raises(launcher.SteamNotRunningError) as excinfo:
        launcher.launch_warframe(
            "direct",
            game_dir=str(wf),
            popen_factory=lambda *a, **k: factory_called.append(1),
        )
    assert "Steam" in str(excinfo.value)
    assert factory_called == []


def test_launch_missing_game_raises_not_found(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "is_warframe_running", lambda: False)
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: True)
    info = {"found": False, "exe": None, "searched": [], "steam_exe": None}
    monkeypatch.setattr(launcher, "find_warframe", lambda *a, **k: info)
    with pytest.raises(launcher.WarframeNotFoundError):
        launcher.launch_warframe("direct", game_dir=str(tmp_path / "nowhere"))


def test_launch_starts_popen_with_clean_env(tmp_path, monkeypatch):
    wf, exe = _make_install(tmp_path)
    monkeypatch.setattr(launcher, "is_warframe_running", lambda: False)
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: True)
    monkeypatch.setattr(launcher, "_find_steam_exe", lambda: None)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8080")
    monkeypatch.setenv("SSL_CERT_FILE", "ca.pem")
    captured: dict = {}

    def fake_popen(command, **kwargs):
        captured["command"] = list(command)
        captured["kwargs"] = kwargs
        return object()

    proc = launcher.launch_warframe(
        "direct",
        game_dir=str(wf),
        extra_env={"HAVVFRAME_TEST_EXTRA": "1"},
        popen_factory=fake_popen,
    )
    assert proc is not None
    assert captured["command"][0] == str(exe)
    assert captured["kwargs"]["cwd"] == str(wf)
    assert "HTTPS_PROXY" not in captured["kwargs"]["env"]
    assert "SSL_CERT_FILE" not in captured["kwargs"]["env"]
    assert captured["kwargs"]["env"]["HAVVFRAME_TEST_EXTRA"] == "1"
    assert captured["kwargs"]["close_fds"] is True


def test_launch_allow_no_steam_override(tmp_path, monkeypatch):
    wf, _exe = _make_install(tmp_path)
    monkeypatch.setattr(launcher, "is_warframe_running", lambda: False)
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: False)
    monkeypatch.setattr(launcher, "_find_steam_exe", lambda: None)
    called: list = []
    launcher.launch_warframe(
        "direct",
        game_dir=str(wf),
        allow_no_steam=True,
        popen_factory=lambda command, **kwargs: called.append(list(command)) or object(),
    )
    assert called and called[0][0] == str(wf / "Warframe.x64.exe")


def test_launch_oserror_is_wrapped(tmp_path, monkeypatch):
    wf, _exe = _make_install(tmp_path)
    monkeypatch.setattr(launcher, "is_warframe_running", lambda: False)
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: True)
    monkeypatch.setattr(launcher, "_find_steam_exe", lambda: None)

    def bad_popen(*a, **k):
        raise OSError("access denied C:\\Users\\Alice\\Warframe.x64.exe")

    with pytest.raises(launcher.LauncherError) as excinfo:
        launcher.launch_warframe("direct", game_dir=str(wf), popen_factory=bad_popen)
    assert "OSError" in str(excinfo.value)
    assert "Alice" not in str(excinfo.value)


def test_steam_mode_dry_run(tmp_path, monkeypatch):
    wf, _exe = _make_install(tmp_path)
    steam = tmp_path / "steam.exe"
    steam.write_bytes(b"MZ")
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: True)
    plan = launcher.launch_warframe("steam", dry_run=True, game_dir=str(wf), steam_exe=str(steam))
    assert plan.mode == "steam"
    assert plan.command == [str(steam), "-applaunch", launcher.STEAM_APP_ID]
    assert any("already running" in n for n in plan.notes)


def test_is_steam_running_delegates(monkeypatch):
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: True)
    assert launcher.is_steam_running() is True
    monkeypatch.setattr(launcher, "_steam_process_running", lambda: False)
    assert launcher.is_steam_running() is False
