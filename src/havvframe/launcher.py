"""Locate and launch Warframe normally (plain process launch, no interception).

Replicates the command line observed on the live Steam install:

* **direct**: start ``Warframe.x64.exe`` with the Steam-style command line
  (``-windowMode:2 -shaderCache:1 -graphicsDriver:dx11 -gpuPreference:2
  -cluster:public -language:ru -clienttype:Steam -relaunch:<base64 UTF-16LE>``);
* **steam**: ``steam.exe -applaunch 230410``.

SAFETY: the MITM/inventory-capture path was dropped from the product after an
EULA review (Warframe forbids intercepting/redirecting game traffic). This module
starts the game as a plain process and strips any proxy/CA environment variables
from the child environment, even if they happen to be present in the parent.

Tests use :func:`build_launch_plan` / ``launch_warframe(..., dry_run=True)`` and
never start the game. ``launch_warframe`` refuses to start when a Warframe
process is already running (pass ``allow_running=True`` to override).
"""
from __future__ import annotations

import base64
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from .core.paths import steam_library_dirs

WARFRAME_EXE = "Warframe.x64.exe"
WARFRAME_LAUNCHER_REL = Path("Tools") / "Launcher.exe"
STEAM_APP_ID = "230410"  # Warframe on Steam
DEFAULT_LANGUAGE = "ru"
PROXY_HOST = "127.0.0.1"


class LauncherError(RuntimeError):
    """Base error for Warframe launch problems."""


class WarframeNotFoundError(LauncherError):
    """Warframe (or Steam) installation could not be located."""


class WarframeAlreadyRunningError(LauncherError):
    """Warframe.x64.exe is already running."""


class SteamNotRunningError(LauncherError):
    """Direct launch needs the Steam client (login), but steam.exe is not running."""


@dataclass
class LaunchPlan:
    """Everything needed to start the game (also useful for dry-run diagnostics)."""

    mode: str
    command: list[str]
    cwd: str
    env: dict[str, str]
    exe: Optional[str] = None
    game_dir: Optional[str] = None
    steam_exe: Optional[str] = None
    source: Optional[str] = None
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly view (the full env can be large; no proxy keys are set)."""
        return {
            "mode": self.mode,
            "command": list(self.command),
            "cwd": self.cwd,
            "exe": self.exe,
            "game_dir": self.game_dir,
            "steam_exe": self.steam_exe,
            "source": self.source,
            "notes": list(self.notes),
        }


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------
def _known_game_dirs() -> list[Path]:
    """Well-known Steam library locations for Warframe on Windows."""
    dirs: list[Path] = []
    for env_key in ("ProgramFiles(x86)", "ProgramFiles"):
        pf = os.environ.get(env_key)
        if pf:
            dirs.append(Path(pf) / "Steam" / "steamapps" / "common" / "Warframe")
    dirs += [
        Path(r"C:\Program Files (x86)\Steam\steamapps\common\Warframe"),
        Path(r"C:\Program Files\Steam\steamapps\common\Warframe"),
        Path(r"D:\SteamLibrary\steamapps\common\Warframe"),
        Path(r"D:\Steam\steamapps\common\Warframe"),
        Path(r"C:\SteamLibrary\steamapps\common\Warframe"),
        Path(r"E:\SteamLibrary\steamapps\common\Warframe"),
    ]
    return dirs


def _steam_registry_dirs() -> list[Path]:
    """Steam install/library paths from the registry (best-effort, read-only)."""
    if sys.platform != "win32":
        return []
    out: list[Path] = []
    try:
        import winreg
    except Exception:
        return out
    # Uninstall entry for the Warframe Steam app often carries InstallLocation.
    uninstall = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Steam App " + STEAM_APP_ID),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Steam App " + STEAM_APP_ID),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Steam App " + STEAM_APP_ID),
    ]
    for hive, sub in uninstall:
        try:
            with winreg.OpenKey(hive, sub) as key:
                value, _ = winreg.QueryValueEx(key, "InstallLocation")
                if value:
                    out.append(Path(str(value).strip('"')))
        except OSError:
            continue
    return out


def _steam_library_game_dirs() -> list[Path]:
    """``<library>/steamapps/common/Warframe`` for every Steam library found."""
    out: list[Path] = []
    try:
        libraries = steam_library_dirs()
    except Exception:
        libraries = []
    for lib in libraries:
        try:
            out.append(Path(lib) / "steamapps" / "common" / "Warframe")
        except Exception:
            continue
    return out


def _steam_exe_candidates() -> list[Path]:
    out: list[Path] = []
    for env_key in ("ProgramFiles(x86)", "ProgramFiles"):
        pf = os.environ.get(env_key)
        if pf:
            out.append(Path(pf) / "Steam" / "steam.exe")
    out += [Path(r"C:\Program Files (x86)\Steam\steam.exe"), Path(r"C:\Program Files\Steam\steam.exe")]
    if sys.platform == "win32":
        try:
            import winreg

            for hive, sub, names in (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", ("SteamPath", "InstallPath")),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", ("InstallPath",)),
            ):
                try:
                    with winreg.OpenKey(hive, sub) as key:
                        for name in names:
                            try:
                                value, _ = winreg.QueryValueEx(key, name)
                            except OSError:
                                continue
                            if value:
                                p = Path(str(value).replace("/", "\\"))
                                out.append(p / "steam.exe" if p.suffix.lower() != ".exe" else p)
                except OSError:
                    continue
        except Exception:
            pass
    return out


def _find_steam_exe() -> Optional[Path]:
    for p in _steam_exe_candidates():
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def find_warframe(
    game_dir: Optional[str] = None,
    *,
    extra_dirs: Optional[Iterable[os.PathLike[str] | str]] = None,
    include_discovered: bool = True,
) -> dict[str, Any]:
    """Locate Warframe's install directory / executable / launcher.

    Search order: explicit ``game_dir`` (from config) -> extra dirs -> Steam
    registry/uninstall entries -> Steam library folders (``libraryfolders.vdf``
    via ``core.paths.steam_library_dirs``) -> well-known paths.

    Returns a dict with ``found``, ``game_dir``, ``exe``, ``launcher``,
    ``steam_exe``, ``source`` and ``searched`` (list of candidate dirs).
    """
    candidates: list[tuple[Path, str]] = []
    if game_dir:
        gd = Path(str(game_dir))
        if gd.suffix.lower() == ".exe":
            gd = gd.parent
        candidates.append((gd, "config"))
        # Allow picking the Steam ``common`` folder or the Warframe folder itself.
        candidates.append((gd / "Warframe", "config"))
    for extra in extra_dirs or ():
        candidates.append((Path(extra), "extra"))
    if include_discovered:
        for p in _steam_registry_dirs():
            candidates.append((p, "registry"))
        for p in _steam_library_game_dirs():
            candidates.append((p, "steam_library"))
        for p in _known_game_dirs():
            candidates.append((p, "known_path"))

    steam = _find_steam_exe()
    steam_str = str(steam) if steam else None
    seen: set[str] = set()
    searched: list[str] = []
    partial: Optional[dict[str, Any]] = None
    for directory, source in candidates:
        key = str(directory).lower()
        if key in seen:
            continue
        seen.add(key)
        searched.append(str(directory))
        try:
            if not directory.is_dir():
                continue
            exe = directory / WARFRAME_EXE
            launcher = directory / WARFRAME_LAUNCHER_REL
            if exe.is_file():
                return {
                    "found": True,
                    "game_dir": str(directory),
                    "exe": str(exe),
                    "launcher": str(launcher) if launcher.is_file() else None,
                    "steam_exe": steam_str,
                    "source": source,
                    "searched": searched,
                }
            if partial is None:
                partial = {
                    "found": False,
                    "game_dir": str(directory),
                    "exe": None,
                    "launcher": str(launcher) if launcher.is_file() else None,
                    "steam_exe": steam_str,
                    "source": source,
                    "searched": searched,
                }
        except OSError:
            continue
    result = partial or {
        "found": False,
        "game_dir": None,
        "exe": None,
        "launcher": None,
        "steam_exe": steam_str,
        "source": None,
        "searched": searched,
    }
    result["searched"] = searched
    return result


# ---------------------------------------------------------------------------
# Command / environment building (pure; unit-tested via dry-run)
# ---------------------------------------------------------------------------
def build_command(
    mode: str = "direct",
    *,
    game_dir: Optional[str] = None,
    exe: Optional[str] = None,
    launcher: Optional[str] = None,
    language: str = DEFAULT_LANGUAGE,
    steam_exe: Optional[str] = None,
    steam_app_id: str = STEAM_APP_ID,
) -> list[str]:
    """Build the argv for ``mode`` (``direct`` -> Warframe.x64.exe, ``steam`` -> steam.exe)."""
    mode = (mode or "direct").lower()
    if mode == "direct":
        if not exe:
            raise WarframeNotFoundError("Warframe.x64.exe path is unknown")
        game_dir_path = Path(game_dir) if game_dir else Path(exe).parent
        launcher_path = launcher or str(game_dir_path / WARFRAME_LAUNCHER_REL)
        relaunch = f'"{launcher_path}" -cluster:public -registry:Steam'
        relaunch_b64 = base64.b64encode(relaunch.encode("utf-16-le")).decode("ascii")
        return [
            str(exe),
            "-windowMode:2",
            "-shaderCache:1",
            "-graphicsDriver:dx11",
            "-gpuPreference:2",
            "-cluster:public",
            f"-language:{language}",
            "-clienttype:Steam",
            f"-relaunch:{relaunch_b64}",
        ]
    if mode == "steam":
        if not steam_exe:
            raise WarframeNotFoundError("steam.exe path is unknown")
        return [str(steam_exe), "-applaunch", str(steam_app_id)]
    raise ValueError(f"unknown launch mode: {mode!r} (expected 'direct' or 'steam')")


def build_launch_plan(
    mode: str = "direct",
    *,
    extra_env: Optional[Mapping[str, str]] = None,
    game_dir: Optional[str] = None,
    steam_exe: Optional[str] = None,
    language: str = DEFAULT_LANGUAGE,
    base_env: Optional[Mapping[str, str]] = None,
    discovery: Optional[dict[str, Any]] = None,
) -> LaunchPlan:
    """Build a :class:`LaunchPlan` without starting any process.

    The child environment is the current one plus ``extra_env``, with any proxy/CA
    override variables removed (plain, safe launch).
    """
    mode = (mode or "direct").lower()
    info = discovery if discovery is not None else find_warframe(game_dir)
    notes: list[str] = []
    env = dict(os.environ if base_env is None else base_env)
    # HavvFrame safety rule: never launch Warframe with proxy/CA overrides,
    # even if they happen to be present in the parent environment.
    for name in (
        "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY",
        "https_proxy", "http_proxy", "all_proxy", "no_proxy",
        "SSL_CERT_FILE", "CURL_CA_BUNDLE",
    ):
        env.pop(name, None)
    if extra_env:
        env.update({str(k): str(v) for k, v in extra_env.items()})
    if mode == "direct":
        if not info.get("found") or not info.get("exe"):
            raise WarframeNotFoundError(
                "Warframe.x64.exe was not found. Set the Warframe folder (the one "
                "that contains Warframe.x64.exe) in HavvFrame settings, or launch "
                "the game from Steam."
            )
        exe = str(info["exe"])
        gd = str(info.get("game_dir") or Path(exe).parent)
        command = build_command(
            "direct",
            game_dir=gd,
            exe=exe,
            launcher=info.get("launcher") or str(Path(gd) / WARFRAME_LAUNCHER_REL),
            language=language,
        )
        if not (Path(gd) / WARFRAME_LAUNCHER_REL).is_file():
            notes.append("Tools\\Launcher.exe not found; -relaunch points to a missing path (direct launch may still work).")
        if not _steam_process_running():
            notes.append("Steam is not running: direct launch needs the Steam client for login.")
        return LaunchPlan(
            mode="direct",
            command=command,
            cwd=gd,
            env=env,
            exe=exe,
            game_dir=gd,
            steam_exe=info.get("steam_exe"),
            source=info.get("source"),
            notes=notes,
        )
    if mode == "steam":
        steam = steam_exe or info.get("steam_exe") or str(_find_steam_exe() or "")
        if not steam or not Path(steam).is_file():
            raise WarframeNotFoundError("steam.exe not found; set the Steam path or use mode='direct'.")
        command = build_command("steam", steam_exe=steam)
        if _steam_process_running():
            notes.append("Steam is already running: -applaunch will use the existing client.")
        return LaunchPlan(
            mode="steam",
            command=command,
            cwd=str(Path(steam).parent),
            env=env,
            exe=steam,
            game_dir=info.get("game_dir"),
            steam_exe=steam,
            source=info.get("source"),
            notes=notes,
        )
    raise ValueError(f"unknown launch mode: {mode!r} (expected 'direct' or 'steam')")


# ---------------------------------------------------------------------------
# Process helpers
# ---------------------------------------------------------------------------
def _tasklist_names() -> list[str]:
    if sys.platform != "win32":
        return []
    try:
        proc = subprocess.run(
            ["tasklist", "/NH", "/FO", "CSV"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=0x08000000,
        )
        if proc.returncode != 0:
            return []
        return [line.split(",")[0].strip('"').lower() for line in proc.stdout.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError):
        return []


def _steam_process_running() -> bool:
    return "steam.exe" in _tasklist_names()


def is_steam_running() -> bool:
    """True if ``steam.exe`` is currently running (best-effort via tasklist)."""
    return _steam_process_running()


def is_warframe_running() -> bool:
    """True if ``Warframe.x64.exe`` is currently running (best-effort via tasklist)."""
    return WARFRAME_EXE.lower() in _tasklist_names()


def launch_warframe(
    mode: str = "direct",
    extra_env: Optional[Mapping[str, str]] = None,
    *,
    dry_run: bool = False,
    game_dir: Optional[str] = None,
    steam_exe: Optional[str] = None,
    language: str = DEFAULT_LANGUAGE,
    allow_running: bool = False,
    allow_no_steam: bool = False,
    popen_factory: Any = None,
) -> Any:
    """Launch Warframe (or Steam) as a plain process.

    Returns a :class:`LaunchPlan` when ``dry_run=True`` (nothing is started),
    otherwise a ``subprocess.Popen``. Raises :class:`WarframeNotFoundError` when
    the install cannot be found and :class:`WarframeAlreadyRunningError` when a
    Warframe process is already running (it would not inherit the proxy env).
    In ``direct`` mode the game needs the Steam client for login, so a missing
    Steam raises :class:`SteamNotRunningError` unless ``allow_no_steam=True``.
    ``dry_run`` never checks the running processes (it only builds the plan).
    """
    mode_norm = (mode or "direct").lower()
    if not dry_run and not allow_running and is_warframe_running():
        raise WarframeAlreadyRunningError(
            "Warframe.x64.exe is already running; close it first, then launch again "
            "from HavvFrame (or pass allow_running=True)."
        )
    plan = build_launch_plan(
        mode,
        extra_env=extra_env,
        game_dir=game_dir,
        steam_exe=steam_exe,
        language=language,
    )
    if dry_run:
        return plan
    if mode_norm == "direct" and not allow_no_steam and not _steam_process_running():
        raise SteamNotRunningError(
            "Steam is not running: Warframe needs the Steam client for login. "
            "Start Steam, then launch from HavvFrame again (or start Warframe from "
            "Steam directly)."
        )
    factory = popen_factory or subprocess.Popen
    try:
        return factory(plan.command, cwd=plan.cwd, env=plan.env, close_fds=True)
    except OSError as exc:
        raise LauncherError(f"could not start Warframe: {type(exc).__name__}") from exc
