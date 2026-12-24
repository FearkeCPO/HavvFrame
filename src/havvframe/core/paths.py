"""Filesystem locations for HavvFrame (works in dev and in a PyInstaller build)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "HavvFrame"


def _local_appdata() -> Path:
    raw = os.environ.get("LOCALAPPDATA")
    if raw:
        return Path(raw)
    return Path.home() / "AppData" / "Local"


def app_data_dir() -> Path:
    """Writable per-user data dir: %LOCALAPPDATA%\\HavvFrame (override: HAVVFRAME_DATA_DIR)."""
    override = os.environ.get("HAVVFRAME_DATA_DIR")
    base = Path(override) if override else _local_appdata() / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def resource_dir() -> Path:
    """Root of bundled resources (repo root in dev, sys._MEIPASS when frozen)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[3]


def assets_dir() -> Path:
    return resource_dir() / "assets"


def catalog_asset_path() -> Path:
    return assets_dir() / "havvframe_catalog.sqlite"


def game_items_asset_path() -> Path:
    """Offline full-game item registry (gzip JSON, built from WFCD warframe-items)."""
    return assets_dir() / "havvframe_game_items.json.gz"


def fixtures_dir() -> Path:
    return assets_dir() / "fixtures"


def database_path() -> Path:
    return app_data_dir() / "havvframe.sqlite"


def logs_dir() -> Path:
    d = app_data_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def icons_cache_dir() -> Path:
    """Per-user item-icon cache: %LOCALAPPDATA%\\HavvFrame\\icons (HAVVFRAME_DATA_DIR).

    Icons are downloaded on demand from Warframe.Market static assets (game art,
    © Digital Extremes) — they are not bundled with the app.
    """
    d = app_data_dir() / "icons"
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return app_data_dir() / "config.json"


def ee_log_path() -> Path:
    """Warframe EE.log: %LOCALAPPDATA%\\Warframe\\EE.log."""
    return _local_appdata() / "Warframe" / "EE.log"


def ee_cfg_path() -> Path:
    """Warframe EE.cfg (UI scale etc.): %LOCALAPPDATA%\\Warframe\\EE.cfg.

    The same folder as :func:`ee_log_path`; ``Flash.FlashDrawScale`` there holds
    the in-game UI scale (missing key = 100%).  May not exist (read-only check).
    """
    return _local_appdata() / "Warframe" / "EE.cfg"


def alecaframe_data_path() -> Path:
    """AlecaFrame local cache: %LOCALAPPDATA%\\AlecaFrame\\lastData.dat."""
    return _local_appdata() / "AlecaFrame" / "lastData.dat"


def steam_library_dirs() -> list[Path]:
    """Best-effort list of Steam library folders (for locating Warframe)."""
    dirs: list[Path] = []
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Steam",
    ]
    try:
        import winreg  # type: ignore

        for hive, sub in (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
        ):
            try:
                with winreg.OpenKey(hive, sub) as k:
                    for name in ("SteamPath", "InstallPath"):
                        try:
                            val, _ = winreg.QueryValueEx(k, name)
                            if val:
                                candidates.append(Path(str(val).replace("/", "\\")))
                        except OSError:
                            pass
            except OSError:
                pass
    except Exception:
        pass

    seen: set[str] = set()
    for c in candidates:
        key = str(c).lower()
        if key in seen or not c.exists():
            continue
        seen.add(key)
        dirs.append(c)
        vdf = c / "steamapps" / "libraryfolders.vdf"
        try:
            text = vdf.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        import re

        for m in re.finditer(r'"path"\s+"([^"]+)"', text):
            p = Path(m.group(1).replace("\\\\", "\\"))
            key = str(p).lower()
            if key not in seen and p.exists():
                seen.add(key)
                dirs.append(p)
    return dirs
