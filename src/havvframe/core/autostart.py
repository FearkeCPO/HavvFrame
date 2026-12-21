"""0.5.0: autostart for HavvFrame via the current user's Windows Run key.

``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`` → value ``HavvFrame`` =
quoted path of the running executable.  Per-user, no admin rights needed; the
checkbox in «Настройки → Основные» reads the real registry state.
"""
from __future__ import annotations

import sys
from typing import Optional

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "HavvFrame"


def launch_command() -> str:
    """The command Windows will start: the frozen exe (dev: python + script if known)."""
    exe = sys.executable
    if getattr(sys, "frozen", False):
        return f'"{exe}"'
    try:
        script = sys.argv[0]
        if script and script.lower().endswith(".py"):
            return f'"{exe}" "{script}"'
    except Exception:  # noqa: BLE001
        pass
    return f'"{exe}"'


def is_enabled(run_key: Optional[str] = None, value_name: Optional[str] = None) -> bool:
    """True when the Run value exists (and is not empty)."""
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key or RUN_KEY) as key:
            value, _typ = winreg.QueryValueEx(key, value_name or VALUE_NAME)
        return bool(str(value).strip())
    except Exception:  # noqa: BLE001 - missing key/value, non-Windows, no access
        return False


def set_enabled(
    enabled: bool, run_key: Optional[str] = None, value_name: Optional[str] = None
) -> tuple[bool, str]:
    """Create / remove the Run value. Returns ``(ok, message)``; never raises."""
    try:
        import winreg  # type: ignore

        name = value_name or VALUE_NAME
        key_path = run_key or RUN_KEY
        if enabled:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, launch_command())
            return True, "Автозапуск HavvFrame включён"
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, name)
        except FileNotFoundError:
            pass
        return True, "Автозапуск HavvFrame выключен"
    except Exception as exc:  # noqa: BLE001
        return False, f"Не удалось изменить автозапуск: {type(exc).__name__}"
