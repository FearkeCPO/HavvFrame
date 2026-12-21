"""0.5.0: Tesseract fallback OCR — locate it, remove it, download it back.

The release bundle ships Tesseract 5.4.0 (UB-Mannheim) + ``rus.traineddata``
(tessdata_fast) in ``_internal/tesseract`` (~120 MB).  Users who don't need the
fallback (Windows OCR ru-RU is present) can delete it to free the space and
later download it back from the same public sources:

* installer: https://github.com/UB-Mannheim/tesseract/releases (v5.4.0.20240606)
* rus model: https://github.com/tesseract-ocr/tessdata_fast (Apache-2.0)

The installer is run silently into ``%LOCALAPPDATA%\\HavvFrame\\tesseract`` (the
same place ``vision.ocr._tesseract_candidates`` looks at); then ``rus.traineddata``
is downloaded next to it.  Nothing here raises: every function returns a status.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional

from . import paths

INSTALLER_URL = (
    "https://github.com/UB-Mannheim/tesseract/releases/download/"
    "v5.4.0.20240606/tesseract-ocr-w64-setup-5.4.0.20240606.exe"
)
RUS_URL = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/rus.traineddata"
INSTALLER_SHA256 = "c885fff6998e0608ba4bb8ab51436e1c6775c2bafc2559a19b423e18678b60c9"

ProgressFn = Optional[Callable[[str], None]]


def _candidate_dirs() -> list[Path]:
    """Folders where a (bundled / downloaded) tesseract.exe may live."""
    out: list[Path] = []
    env = os.environ.get("HAVVFRAME_TESSERACT")
    if env:
        out.append(Path(env).parent)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        out.append(Path(meipass) / "tesseract")
        out.append(Path(meipass) / "assets" / "tesseract")
    try:
        exe_dir = Path(sys.executable).resolve().parent
        out.append(exe_dir / "tesseract")
        out.append(exe_dir / "_internal" / "tesseract")
    except Exception:  # noqa: BLE001
        pass
    try:
        root = Path(__file__).resolve().parents[3]
        out.append(root / "tesseract")
        out.append(root / "assets" / "tesseract")
    except Exception:  # noqa: BLE001
        pass
    try:
        out.append(paths.app_data_dir() / "tesseract")
    except Exception:  # noqa: BLE001
        pass
    seen: set[str] = set()
    uniq: list[Path] = []
    for d in out:
        key = str(d)
        if key not in seen:
            seen.add(key)
            uniq.append(d)
    return uniq


def _dir_ok(d: Path) -> bool:
    try:
        return (d / "tesseract.exe").is_file() and (d / "tessdata" / "rus.traineddata").is_file()
    except OSError:
        return False


def find_install_dir() -> Optional[Path]:
    """The folder with a working tesseract.exe + rus.traineddata, if any."""
    for d in _candidate_dirs():
        if _dir_ok(d):
            return d
    return None


def is_installed() -> bool:
    return find_install_dir() is not None


def install_target() -> Path:
    """Where a fresh download is unpacked: the current install, else the user data dir."""
    found = find_install_dir()
    if found is not None:
        return found
    return paths.app_data_dir() / "tesseract"


def dir_size_mb(d: Optional[Path]) -> float:
    if d is None:
        return 0.0
    total = 0
    try:
        for p in d.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return round(total / (1024 * 1024), 1)


def installed_size_mb() -> float:
    return dir_size_mb(find_install_dir())


def remove() -> tuple[bool, str]:
    """Delete every *bundled/downloaded* Tesseract folder we know about."""
    removed: list[Path] = []
    try:
        current = find_install_dir()
        dirs = [current] if current is not None else []
    except Exception:  # noqa: BLE001
        dirs = []
    if not dirs:
        # nothing usable found — still clean up a partial download folder
        try:
            partial = paths.app_data_dir() / "tesseract"
            if partial.is_dir():
                dirs = [partial]
        except Exception:  # noqa: BLE001
            dirs = []
    for d in dirs:
        try:
            if d.is_dir() and (d / "tesseract.exe").is_file():
                shutil.rmtree(d, ignore_errors=False)
                removed.append(d)
        except Exception:  # noqa: BLE001
            return False, f"Не удалось удалить папку Tesseract: {d}"
    if not removed:
        return True, "Tesseract не установлен — удалять нечего"
    return True, "Tesseract удалён — освобождено ≈ 120 МБ"


def _download(url: str, target: Path, progress: ProgressFn = None) -> None:
    import requests

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    with requests.get(url, stream=True, timeout=(15, 120)) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with open(tmp, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=1 << 16):
                if not chunk:
                    continue
                fh.write(chunk)
                done += len(chunk)
                if progress is not None and total > 0:
                    try:
                        progress(f"{done * 100 // total}%")
                    except Exception:  # noqa: BLE001
                        pass
    os.replace(tmp, target)


def download_and_install(progress: ProgressFn = None) -> tuple[bool, str]:
    """Download the UB-Mannheim installer, install it silently, add rus.traineddata."""
    target = install_target()
    tmpdir: Optional[Path] = None
    try:
        tmpdir = Path(tempfile.mkdtemp(prefix="havvframe_tess_dl_"))
        installer = tmpdir / "tesseract-setup.exe"
        if progress is not None:
            progress("Скачиваю Tesseract (~48 МБ)…")
        _download(INSTALLER_URL, installer)
        if progress is not None:
            progress("Устанавливаю Tesseract…")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            [
                str(installer),
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                f"/DIR={target}",
            ],
            timeout=600,
            check=False,
            creationflags=flags,
        )
        if not (target / "tesseract.exe").is_file():
            return False, "Установщик Tesseract не создал tesseract.exe (тихий режим не сработал)"
        if progress is not None:
            progress("Скачиваю русскую модель (rus.traineddata)…")
        _download(RUS_URL, target / "tessdata" / "rus.traineddata")
        if not _dir_ok(target):
            return False, "Tesseract установлен, но rus.traineddata не найден"
        return True, "Tesseract установлен — запасной OCR снова доступен"
    except Exception as exc:  # noqa: BLE001
        return False, f"Не удалось скачать Tesseract: {type(exc).__name__}: {exc}"
    finally:
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)
