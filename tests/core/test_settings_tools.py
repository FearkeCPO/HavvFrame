"""0.5.0: autostart (HKCU Run) and Tesseract install helpers."""
from __future__ import annotations

import sys
import uuid

import pytest


def test_autostart_registry_roundtrip(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows-only registry")
    import winreg

    from havvframe.core import autostart

    # Simulate a GitHub-hosted runner: neither the interpreter nor the pytest
    # entry script lives under a directory named "HavvFrame".  The registry
    # value must match launch_command() regardless of where the repo lives.
    runner_python = r"C:\hostedtoolcache\windows\Python\3.11.9\x64\python.exe"
    runner_script = (
        r"C:\hostedtoolcache\windows\Python\3.11.9\x64\Lib\site-packages\pytest\__main__.py"
    )
    monkeypatch.setattr(sys, "executable", runner_python)
    monkeypatch.setattr(sys, "argv", [runner_script])
    monkeypatch.delattr(sys, "frozen", raising=False)

    expected = autostart.launch_command()
    assert expected == f'"{runner_python}" "{runner_script}"'
    # Sanity check of the simulation: the old `"HavvFrame" in value` assertion
    # could never pass on these runner paths.
    assert "HavvFrame" not in expected

    run_key = rf"Software\HavvFrameTests\{uuid.uuid4().hex}"
    try:
        assert autostart.is_enabled(run_key=run_key, value_name="HavvFrameTest") is False
        ok, _msg = autostart.set_enabled(True, run_key=run_key, value_name="HavvFrameTest")
        assert ok is True
        assert autostart.is_enabled(run_key=run_key, value_name="HavvFrameTest") is True
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key) as key:
            value, _typ = winreg.QueryValueEx(key, "HavvFrameTest")
        # Contract: HKCU value is exactly the quoted launch command, built from
        # the simulated interpreter/script, not from the repository path.
        assert isinstance(value, str) and value.strip()
        assert value == expected
        assert value.startswith('"') and value.endswith('"')
        assert runner_python in value and runner_script in value
        ok, _msg = autostart.set_enabled(False, run_key=run_key, value_name="HavvFrameTest")
        assert ok is True
        assert autostart.is_enabled(run_key=run_key, value_name="HavvFrameTest") is False
        # idempotent: disabling a missing value is fine
        ok, _msg = autostart.set_enabled(False, run_key=run_key, value_name="HavvFrameTest")
        assert ok is True
    finally:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, run_key)
        except OSError:
            pass


def test_autostart_command_shape(monkeypatch):
    from havvframe.core import autostart

    cmd = autostart.launch_command()
    assert cmd.startswith('"') and cmd.endswith('"')
    assert "python" in cmd.lower() or "havvframe" in cmd.lower()


def test_tesseract_setup_find_size_remove(tmp_path, monkeypatch):
    from havvframe.core import tesseract_setup as ts

    monkeypatch.setenv("HAVVFRAME_DATA_DIR", str(tmp_path / "data"))

    d = tmp_path / "tesseract"
    (d / "tessdata").mkdir(parents=True)
    (d / "tesseract.exe").write_bytes(b"x" * 10)
    (d / "tessdata" / "rus.traineddata").write_bytes(b"y" * 10)
    monkeypatch.setattr(ts, "_candidate_dirs", lambda: [d])
    assert ts.is_installed() is True
    assert ts.find_install_dir() == d
    assert ts.install_target() == d
    assert ts.installed_size_mb() >= 0.0

    ok, msg = ts.remove()
    assert ok is True and "Tesseract" in msg
    assert not d.exists()
    assert ts.is_installed() is False

    # nothing installed → target becomes the user data dir, remove is a no-op
    assert ts.install_target() == tmp_path / "data" / "tesseract"
    ok, msg = ts.remove()
    assert ok is True


def test_tesseract_disabled_env_hides_it(monkeypatch, tmp_path):
    """0.5.0: the «Система» toggle sets HAVVFRAME_DISABLE_TESSERACT — is_available() respects it."""
    from havvframe.vision import ocr as ocr_mod

    monkeypatch.setattr(ocr_mod.TesseractOcr, "find_exe", classmethod(lambda cls: tmp_path / "tesseract.exe"))
    monkeypatch.setenv("HAVVFRAME_TESSERACT", str(tmp_path / "tesseract.exe"))
    td = tmp_path / "tessdata"
    td.mkdir()
    (td / "rus.traineddata").write_bytes(b"x")
    monkeypatch.delenv("HAVVFRAME_DISABLE_TESSERACT", raising=False)
    assert ocr_mod.TesseractOcr.is_available() is True
    monkeypatch.setenv("HAVVFRAME_DISABLE_TESSERACT", "1")
    assert ocr_mod.TesseractOcr.is_available() is False
