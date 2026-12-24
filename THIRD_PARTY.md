# Third-party software & licenses

HavvFrame itself is released under the [MIT License](LICENSE). It bundles, links against or is
built with the third-party components below. Each component keeps its own license; nothing in the
MIT license overrides those terms. Versions match `requirements.txt`, `requirements-dev.txt` and
the lock-free venv used for the v0.3.0 build (Python 3.11.9 x64).

License identifiers are taken from each distribution's `METADATA` (`License-Expression` / `License`
fields) in the build venv. Full license texts ship inside the packages / wheels and are available
from the upstream project pages.

## Runtime dependencies (shipped inside `HavvFrame/`)

| Component | Version | License | What it is used for |
|---|---|---|---|
| **PySide6** (`PySide6-Essentials`, `PySide6-Addons`, `shiboken6`) | 6.12.1 | **LGPL-3.0-only** OR GPL-2.0-only OR GPL-3.0-only (Qt for Python; Qt 6 is LGPLv3) | Main window, tray icon, click-through HUD (`QtCore`, `QtGui`, `QtWidgets`) |
| **mss** | 10.3.0 | MIT | Fast screen capture of the reward screen |
| **Pillow** | 13.0.0 | MIT-CMU (HPND) | Screenshot crops, OCR pre-processing, demo/icon tooling |
| **numpy** | 2.4.6 | BSD-3-Clause (bundled parts: 0BSD, MIT, Zlib, CC0-1.0) | Image/array processing, icon generation |
| **RapidFuzz** | 4.0.1 | MIT | Fuzzy OCR-name matching (`WRatio` + trigram similarity) |
| **requests** | 2.34.2 | Apache-2.0 | Warframe.Market HTTP client |
| **pycryptodome** | 4.8.0 | BSD-2-Clause AND Unlicense AND MIT | AES-128-CBC decryption of AlecaFrame `lastData.dat` |
| **winrt-runtime** + `winrt-Windows.*` (Foundation, Foundation.Collections, Globalization, Graphics, Graphics.Imaging, Media.Ocr, Storage, Storage.Streams) | 4.2.1 / 4!10.0.28000.3231 | MIT | Windows OCR (`ru-RU`), bitmaps, storage streams |
| **Python** (embedded by PyInstaller) | 3.11.9 | PSF-2.0 | Runtime |
| **Tesseract OCR** + `rus.traineddata` (tessdata_fast) | 5.4.0 (UB-Mannheim) / tessdata_fast | **Apache-2.0** | Запасной OCR, когда Windows OCR (`ru-RU`) недоступен (`_internal/tesseract/`; в git не входит — `assets/tesseract/`, кладётся в релизную сборку) |

### PySide6 / Qt (LGPLv3) notice

HavvFrame uses unmodified PySide6 wheels and dynamically links the Qt libraries shipped with them.
PySide6/Qt are available under the LGPLv3 (alternatively GPLv3 or a commercial Qt license); this
project relies on the LGPLv3 option. The PySide6 and Qt license texts, copyright notices and source
are available from:

- https://www.qt.io/licensing/ (Qt licensing overview, LGPLv3 obligations)
- https://doc.qt.io/qt-6/licensing.html (Qt 6 licensing)
- https://pypi.org/project/PySide6/ (sources/wheels, `LICENSES/` inside the wheel)
- https://code.qt.io/cgit/pyside/pyside-setup.git/ (PySide6 source)

The libraries are shipped unmodified inside the PyInstaller onedir bundle. You may replace the
PySide6/Qt DLLs in `HavvFrame/_internal/` with compatible builds of your own. The HavvFrame
application source is available in this repository (MIT); the LGPLv3 does not require HavvFrame's
own code to be relicensed.

### Transitive runtime dependencies (pulled in by the packages above)

| Component | License | Pulled in by |
|---|---|---|
| urllib3 | MIT | requests |
| idna | BSD-3-Clause | requests |
| certifi | MPL-2.0 | requests |
| charset-normalizer | MIT | requests |
| shiboken6 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | PySide6 |
| PySide6-Essentials / PySide6-Addons | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | PySide6 |

## Build & test dependencies (not part of the user's runtime install)

These are needed to run the tests and/or build the EXE/installer. They are **not** shipped to end
users (except whatever PyInstaller embeds into the bundle as runtime support).

| Component | Version | License | Role |
|---|---|---|---|
| **PyInstaller** | 6.22.3 | GPL-2.0-or-later **with a special exception** allowing use of PyInstaller to build and distribute non-free programs (including commercial ones) | Builds the onedir portable bundle |
| pyinstaller-hooks-contrib | 2026.11 | Apache-2.0 / GPL-2.0 | PyInstaller hooks |
| altgraph | 0.17.5 | MIT | PyInstaller dependency |
| pefile | 2024.8.26 | MIT | PyInstaller dependency |
| pywin32-ctypes | 0.3.0 | BSD-3-Clause | PyInstaller dependency |
| pytest | 9.2.0 | MIT | Test runner |
| psutil | 7.2.2 | BSD-3-Clause | Dev/test helper dependency (excluded from the bundle) |
| iniconfig, pluggy, packaging, Pygments, colorama | MIT / MIT / Apache-2.0 OR BSD-2-Clause / BSD-2-Clause / BSD-3-Clause | pytest & build tooling |
| setuptools | 65.5.0 | MIT | Python packaging |
| **Inno Setup** (optional, only for `installer/HavvFrame.iss`) | 6.x | Inno Setup License (freeware; see https://jrsoftware.org/isinfo.php) | Compiles `HavvFrame-*-setup.exe`; not bundled with the app itself |

**PyInstaller exception.** PyInstaller is GPLv2-or-later with a bootloader exception: the
bootloader (and the bundled executable) may be distributed as part of a program under any license,
including this MIT-licensed application; the exception text is in PyInstaller's `COPYING.txt`.
HavvFrame does not relicense PyInstaller or claim ownership of it.

## Explicitly NOT used / NOT shipped

- **mitmproxy / mitmproxy_rs / mitmproxy_windows** — not a dependency; an early MITM/HTTPS-proxy
  experiment was rolled back and archived, and `HavvFrame.spec` excludes `havvframe.proxy` and
  `mitmproxy*`. The build contains no proxy/CA code.
- **pydivert, WinDivert, Proxifier, custom CA, system-proxy manipulation** — never part of the
  product. (They might appear in a developer's `.venv` from the archived research only; they are
  excluded from the bundle and from `requirements*.txt`.)
- **pywin32 / ctypes memory APIs / DLL injection / input automation** — not used.
- No DE account password, companion-API login, session token, or telemetry is used.

## Data & trademarks

Warframe item names, relic drop tables and market data belong to their respective owners and are
used as factual community data — see [CREDITS.md](CREDITS.md). Warframe is a trademark of Digital
Extremes; HavvFrame is not affiliated with or endorsed by Digital Extremes, Overwolf/AlecaFrame or
Warframe.Market.

## Rebuilding the dependency list

```powershell
.venv\Scripts\python.exe scripts\license_report.py     # prints installed versions + license expressions
```

The report is generated from the local `.venv` metadata; update this file when dependencies change.

### Tesseract OCR (Apache-2.0)

The release bundle ships Tesseract OCR 5.4.0 for Windows (UB-Mannheim build, https://github.com/UB-Mannheim/tesseract)
with the `tessdata_fast` Russian model (`rus.traineddata`, https://github.com/tesseract-ocr/tessdata_fast).
Tesseract is licensed under the Apache License 2.0; it is used as a fallback when the Windows OCR
Russian language pack is not installed. `assets/tesseract/` is not part of the source repository —
it is assembled into the release zip/setup by `HavvFrame.spec`.


### Warframe item/relic icons (Warframe.Market static assets)

The user UI (0.4.0+) displays Warframe item/relic icons fetched on demand from
`https://warframe.market/static/assets/items/images/...` (128px thumbs, WebP/PNG) and from 0.4.5
also the component sub-icons `https://warframe.market/static/assets/sub_icons/...` (e.g.
`warframe/prime_helmet_128x128.png`), cached in `%LOCALAPPDATA%\HavvFrame\icons\`. They are game artwork © Digital Extremes, served by
Warframe.Market; they are **not** shipped in this repository or in the release bundle and are **not**
covered by the MIT license. Not affiliated with Digital Extremes or Warframe.Market.


### Craft recipes (WFCD/warframe-public-export-plus)

`assets/recipes.json` — a compact extract of `ExportRecipes` from
https://github.com/WFCD/warframe-public-export-plus (blueprint → result, count,
ingredients) used by LedgerX to attribute crafting. Game data © Digital Extremes.

### Full game-item registry (WFCD/warframe-items)

`assets/havvframe_game_items.json.gz` — a compact, offline projection of the 19 item
collections from https://github.com/WFCD/warframe-items, pinned at commit
`a4ee6215fd471469ecf33df14d62a720bea37d61`, plus Russian item names from
`data/json/i18n/ru.json`. Generated by `scripts/build_game_items_registry.py`; raw source
JSON files and images are not bundled. The dataset is MIT-licensed: Copyright (c) 2017
Kaptard, see the upstream
[LICENSE](https://github.com/WFCD/warframe-items/blob/a4ee6215fd471469ecf33df14d62a720bea37d61/LICENSE).
Warframe game items, names and data belong to Digital Extremes and are not covered by
the MIT license; HavvFrame is not affiliated with or endorsed by Digital Extremes.

### Relic refinement art (WFCD/warframe-items)

`assets/ui/relics/Relic{Axi,Lith,Meso,Neo,Immortal}{A,B,C,D}.png` — the in-game relic icons for the
four refinement tiers (A = Exceptional, B = Flawless, C = Radiant, D = Intact; Requiem relics use
the "Immortal" art, Vanguard relics use the Axi art). Source: https://github.com/WFCD/warframe-items
(`data/img/Relic*.png`, MIT license), downscaled from 512×512 to 128×128. The artwork itself is
game art © Digital Extremes and is not covered by the MIT license.

### Currency icons & player glyph avatars

Four small currency icons in the profile (`assets/ui/currency/*.png`: Platinum, Credits, Ducats, Endo)
come from the WARFRAME Wiki (Platinum64.png, IconCredits.png, OrokinDucats.png, Endo64.png) — game
artwork (c) Digital Extremes, not covered by the MIT license. The player's glyph avatar is downloaded
on demand via Digital Extremes' official Public Export (`content.warframe.com/PublicExport`) and
cached in `%LOCALAPPDATA%\HavvFrame\avatar\`; no avatar images are bundled.

### Warframe.Market logo

`assets/ui/wfm_logo.png` is the Warframe.Market logo mark derived from the site's own app icon
(`https://warframe.market/static/assets/favicons/android-chrome-128x128.png`, trimmed and scaled to
92×64). It is used only to mark items listed on Warframe.Market (inventory highlight, sidebar entry,
the Market page). The logo is a trademark of Warframe.Market; it is not covered by the MIT license
and does not imply endorsement.


## Fonts (0.8.0) — SIL Open Font License 1.1

| Шрифт | Файлы | Роль | Лицензия |
|---|---|---|---|
| Fira Sans (400/500/600/700) | `assets/fonts/FiraSans-{Regular,Medium,SemiBold,Bold}.ttf` | body, имена, цифры, поля, подсказки | OFL 1.1 — `assets/fonts/OFL-FiraSans.txt` |
| Exo 2 (variable, `wght`) | `assets/fonts/Exo2-VF.ttf` (из `Exo2[wght].ttf`, переименован; семейство в Qt — «Exo 2») | CAPS: секции, навигация, кнопки, бейджи, шапка таблицы | OFL 1.1 — `assets/fonts/OFL-Exo2.txt` |
| Forum (Regular) | `assets/fonts/Forum-Regular.ttf` | H1, заголовки диалогов, вордмарк (только крупно, ≥20 px) | OFL 1.1 — `assets/fonts/OFL-Forum.txt` |
| Golos Text (400/500/600/700) | `assets/fonts/GolosText-{Regular,Medium,SemiBold,Bold}.ttf` (статические инстансы variable-шрифта) | fallback в QSS-стеках `STACK_BODY`/`STACK_CAPS`/`STACK_DISPLAY` | OFL 1.1 — `assets/fonts/OFL-GolosText.txt` |

Источник: google/fonts (github.com/google/fonts: `ofl/firasans`, `ofl/exo2`, `ofl/forum`, `ofl/golostext`).
Файлы без модификаций; тексты лицензий лежат рядом в `assets/fonts/`. `theme.load_fonts()` регистрирует все
`*.ttf` из `assets/fonts/` при старте.
