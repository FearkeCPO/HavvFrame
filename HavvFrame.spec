# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for HavvFrame (onedir, windowed).

Build:
    .venv\\Scripts\\pyinstaller.exe --noconfirm --clean HavvFrame.spec
Output:
    dist\\HavvFrame\\HavvFrame.exe
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve()  # noqa: F821 - provided by PyInstaller

datas = [
    (str(ROOT / "assets" / "havvframe_catalog.sqlite"), "assets"),
    (str(ROOT / "assets" / "havvframe_game_items.json.gz"), "assets"),
    (str(ROOT / "assets" / "fixtures" / "reward_user_0324.png"), "assets/fixtures"),
    # 0.6.3: рецепты крафта (WFCD/warframe-public-export-plus ExportRecipes) для LedgerX.
    (str(ROOT / "assets" / "recipes.json"), "assets"),
]
_ui_assets = ROOT / "assets" / "ui"
if _ui_assets.is_dir():
    datas.append((str(_ui_assets), "assets/ui"))
# Optional fallback OCR (Tesseract 5 + rus model, ~120 MB, git-ignored): used when
# the Windows ru-RU OCR language pack is not installed (modified Windows builds).
# 0.7.0: шрифты OFL (Oranienbaum / Cormorant SC / Golos Text + лицензии).
_fonts = ROOT / "assets" / "fonts"
if _fonts.is_dir():
    datas.append((str(_fonts), "assets/fonts"))

_tess = ROOT / "assets" / "tesseract"
if _tess.is_dir():
    datas.append((str(_tess), "tesseract"))

# All havvframe modules except the archived proxy/MITM package (never shipped).
hiddenimports = collect_submodules(
    "havvframe", filter=lambda name: not name.startswith("havvframe.proxy")
)
hiddenimports += [
    "Crypto.Cipher.AES",
    "winrt.windows.media.ocr",
    "winrt.windows.globalization",
    "winrt.windows.graphics.imaging",
    "winrt.windows.storage",
    "winrt.windows.storage.streams",
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
]

# Explicitly do NOT ship the archived MITM/proxy modules or test tooling.
excludes = [
    "mitmproxy",
    "mitmproxy_rs",
    "mitmproxy_windows",
    "pytest",
    "psutil",
    "havvframe.proxy",
    "havvframe.proxy.addon",
    "havvframe.proxy.manager",
    "havvframe.proxy.certificates",
    "havvframe.proxy.system_proxy",
]

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="HavvFrame",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "havvframe.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="HavvFrame",
)
