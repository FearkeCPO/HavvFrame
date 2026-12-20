#!/usr/bin/env python3
"""Print installed versions + license expressions for the HavvFrame build venv.

Used to keep THIRD_PARTY.md in sync with requirements.txt / the local .venv:

    .venv\\Scripts\\python.exe scripts\\license_report.py
"""
from __future__ import annotations

import importlib.metadata as md
import sys

RUNTIME = [
    "PySide6", "PySide6-Essentials", "PySide6-Addons", "shiboken6", "mss", "pillow", "numpy",
    "RapidFuzz", "requests", "pycryptodome", "winrt-runtime", "winrt-Windows.Foundation",
    "winrt-Windows.Foundation.Collections", "winrt-Windows.Globalization", "winrt-Windows.Graphics",
    "winrt-Windows.Graphics.Imaging", "winrt-Windows.Media.Ocr", "winrt-Windows.Storage",
    "winrt-Windows.Storage.Streams", "urllib3", "idna", "certifi", "charset-normalizer",
]
BUILD = [
    "pytest", "pyinstaller", "pyinstaller-hooks-contrib", "psutil", "altgraph", "pefile",
    "pywin32-ctypes", "packaging", "pluggy", "iniconfig", "Pygments", "colorama", "setuptools",
]


def _meta(name: str) -> str | None:
    try:
        meta = md.metadata(name)
    except md.PackageNotFoundError:
        return None
    version = meta.get("Version", "?")
    lic = meta.get("License-Expression") or (meta.get("License") or "").splitlines()[0:1]
    if isinstance(lic, list):
        lic = lic[0] if lic else ""
    classifiers = [c for c in (meta.get_all("Classifier") or []) if c.startswith("License ::")]
    extra = ""
    if not lic and classifiers:
        extra = "; ".join(c.split("::", 2)[-1].strip() for c in classifiers[:2])
    return f"{name}=={version} | {lic or extra or 'see package metadata'}"


def main() -> int:
    print(f"Python {sys.version.split()[0]} ({sys.executable})")
    for title, names in (("Runtime dependencies", RUNTIME), ("Build / test dependencies", BUILD)):
        print(f"\n## {title}")
        for name in names:
            line = _meta(name)
            if line is None:
                print(f"{name}: NOT INSTALLED")
            else:
                print(line)
    print("\nOptional: Inno Setup (iscc.exe) is installed separately, see docs/PUBLISHING.md.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
