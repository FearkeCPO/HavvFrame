# Публикация HavvFrame на GitHub

Практическая инструкция: что коммитить, что никогда не коммитить, как собрать релиз, как
создать репозиторий/тег/релиз и как проверить, что приватные данные не утекли. Пуш и создание
репозитория выполняет владелец (у агентов доступа к GitHub нет).

> **Коротко:** в git идут исходники, тесты, каталог, обезличенные фикстуры, публичные документы и
> обезличенные скриншоты. Всё остальное (`research/`, `live/`, `dist/`, `build*/`, `.venv/`,
> `docs/dev/`, `docs/research/`, `docs/NEXT.md`, `tests/_tmp/`, логи, секреты) закрыто
> `.gitignore` и проверяется скриптами `scripts/sanitize_fixtures.py --check` и
> `scripts/check_release.py`.

## 1. Что публикуется, а что нет

| В git (публично) | НЕ в git (только локально) |
|---|---|
| `src/`, `packaging/`, `tools/`, `tests/` (core, vision, market, app) | `research/` — разведка, живые логи, **сырой инвентарь**, **оригиналы скриншотов с никами**, `research/archive/fixtures_raw/`, `research/archive/pii_terms.local.txt` |
| `assets/havvframe_catalog.sqlite`, `assets/havvframe.ico` | `docs/dev/` — отчёты разработки, dev-скриншоты, self-test JSON |
| `assets/fixtures/` — **обезличенные** инвентарь, 3 кадра наград, `ocr_live_ref_cells.json` | `docs/research/` — отчёты разведки |
| `README.md`, `LICENSE`, `CHANGELOG.md`, `CREDITS.md`, `THIRD_PARTY.md` | `docs/NEXT.md` — внутренний бэклог (в нём упоминаются ники) |
| `docs/SAFETY.md`, `docs/architecture.md`, `docs/ACCEPTANCE.md`, `docs/PUBLISHING.md` | `live/` — живые кадры/логи прогонов |
| `docs/screenshots/` — обезличенные кадры HUD, UI 0.8.3 и README-витрины 0.9.0-beta.1 (`hud_*`, `main_window.png`, `ui_*.png`, `readme_*.png`) | `tests/_tmp/`, `build/`, `build_new/`, `dist/`, `installer/Output/`, `.venv/` |
| `scripts/`, `installer/HavvFrame.iss`, `.github/workflows/ci.yml`, `build.ps1`, `HavvFrame.spec`, `requirements*.txt`, `pyproject.toml`, `run_havvframe.cmd` | `*.local.*`, `.env*`, ключи/сертификаты, `*.log`, `*.exe`, `*.zip` |

Почему так:

- **`research/` и `docs/dev/`** — там сырой инвентарь пользователя, оригиналы скриншотов с никами
  игроков, session-id/ники в `EE.log`, внутренние пути и ссылки на приватные артефакты.
- **`docs/ACCEPTANCE.md`** — оставлен в публичном репо, но очищен: локальные пути (`<диск>:\...`,
  `live/...`, `tests/_tmp/...`) заменены текстом, ссылки на скриншоты ведут в `docs/screenshots/`.
  Это исторический отчёт о приёмке (v0.1.0 → v0.9.0); актуальные изменения — в
  `CHANGELOG.md`.
- **`assets/fixtures/reward_*.png|jpg`** — обезличенные версии (нижняя полоса с никами, левый
  оверлей отряда и вкладки чата заблюрены); зона OCR y 540–622 не тронута, поэтому OCR-тесты
  остаются 4/4.
- **`assets/fixtures/inventory_real_snapshot.json`** — пересобран по allowlist: сохранены все
  `ItemType`/`ItemCount`, `XP`, `PendingRecipes`, `Upgrades`, `RawUpgrades`, валюты и счётчики
  (72/7/73/914, Мезо 22 и т.д.); все `$oid` — детерминированные фейки; `GuildId`, `EmailItems`,
  loadout-пресеты, кастомные имена предметов, история, настройки и прочие личные поля удалены.
- **`assets/fixtures/ocr_live_ref_cells.json`** — только тексты 6 OCR-ячеек (названия наград, без
  PII), чтобы `tests/core/test_matching.py` не зависел от `research/`.

## 2. Публичные скриншоты

| Файл | Откуда | Что обезличено |
|---|---|---|
| `docs/screenshots/hud_demo.png` | `docs/dev/hud_demo_final.png` | ники 2/3/4-й колонок над плашками, левый оверлей отряда, вкладки чата; HUD-плашки и подпись не тронуты |
| `docs/screenshots/hud_live.png` | `docs/dev/hud_live_0420_postfix.png` | в живом кадре ники не видны (перекрыты HUD; левый оверлей и чат отсутствуют) — только перекодировано в настоящий PNG |
| `docs/screenshots/main_window.png` | кроп окна HavvFrame из `docs/dev/ui_main_window.png` | весь рабочий стол/чат/панель задач отрезаны; в окне только статус, кнопки и агрегированные счётчики (72/7/73/914) |

`docs/dev/ui_main_window.png` — полный скриншот рабочего стола (с чатом и другими окнами) —
**никогда не публиковать целиком**; для README используется только `docs/screenshots/main_window.png`.

## 3. Обезличивание фикстур: как пересобрать и проверить

Скрипт: `scripts/sanitize_fixtures.py` (идемпотентный, детерминированный).

```powershell
# пересобрать всё из приватных оригиналов research\archive\fixtures_raw\
.venv\Scripts\python.exe scripts\sanitize_fixtures.py
# только проверить, ничего не записывая
.venv\Scripts\python.exe scripts\sanitize_fixtures.py --check
# после пересборки — тесты, которые опираются на фикстуры
.venv\Scripts\python.exe -m pytest tests/core tests/vision -q
```

- Оригиналы: `research/archive/fixtures_raw/` (`inventory_real_snapshot.json`,
  `reward_user_0324.png`, `reward_live_R1.jpg`, `reward_live_R2.jpg`) + `SHA256SUMS.txt`.
  Папка в `.gitignore`, в git не попадает. Если оригиналов нет (свежий клон) — `--check` всё равно
  проверит публичные файлы; полная пересборка требует приватный архив.
- Фейковые `$oid`: `f1` + первые 22 hex `sha256("havvframe-fixture-v1:" + старый_oid)`, 24 hex-символа.
  Уже фейковые id при повторном запуске не меняются.
- Блюр: пикселизация блоками 12 px + гауссово размытие; координаты — в константах
  `REWARD_BLUR_BOXES` / `HUD_DEMO_BLUR_BOXES` в скрипте (рассчитаны для 2560×1440).
- **Чего скрипт не делает:** не проверяет картинки на «читаемость» ников (это глазами — откройте
  `docs/screenshots/hud_demo.png` и `assets/fixtures/reward_*.{png,jpg}`), и не трогает
  `assets/havvframe_catalog.sqlite` (это публичные названия предметов/цены, не PII).
- Приватный список ников/меток для проверки утечек: `research/archive/pii_terms.local.txt`
  (не в git). `scripts/check_release.py` читает его, если файл есть, и ищет термины в публичных
текстах. В CI этого файла нет — там работают общие шаблоны (email, `%USERPROFILE%`-пути и т.п.).

## 4. GitHub-репозиторий (уже опубликован)

Репозиторий создан и опубликован: [FearkeCPO/HavvFrame](https://github.com/FearkeCPO/HavvFrame).
В рабочем клоне `origin` уже указывает на него; ветка `main` опубликована. На 2026-12-23
на GitHub оставлено **9 тегов** (остальные старые удалены только на GitHub; локально могут
оставаться): `v0.1.1`, `v0.2.4`, `v0.3.15`, `v0.4.11`, `v0.5.0`, `v0.6.11`, `v0.7.1`,
`v0.8.3`, `v0.9.0-beta.1`. Аннотированный `v0.9.0-beta.1` указывает на `df7e668` — это
исторический тег, его нельзя переиспользовать или перезаписывать.

Первый push уже сделан — `git init`, `git remote add origin` и подстановка `<USER>` из
старых инструкций больше не нужны.

**Пуш тегов — только явной ссылкой на конкретный тег.** После релизного коммита и тега:

```powershell
git push origin main
git push origin refs/tags/v0.9.0
```

Никогда не запускать `git push --tags`, `git push --follow-tags` и
`git push origin main --tags`: локально могут оставаться старые теги, и массовый пуш
вернёт удалённые теги на GitHub или затронет лишние. Каждый новый релиз — только новый
собственный тег.

Для нового клона:

```powershell
git clone https://github.com/FearkeCPO/HavvFrame.git
cd HavvFrame
```

Если git ещё не настроен: `git config user.name "..."`, `git config user.email "..."`.

Перед каждым push — чек-лист PII из §5. Если в настройках репозитория на GitHub ещё не заполнены
поля: Settings → General → Description: «Warframe relic reward HUD: min Market price, ducats,
inventory marks. EE.log + Windows OCR + AlecaFrame cache.»; Topics: `warframe`, `overlay`, `ocr`,
`pyside6`; License должен определиться как MIT из `LICENSE`.

## 5. Чек-лист «не залить PII» (перед каждым push/релизом)

```powershell
# 1) автоматические проверки (обе должны напечатать [OK], exit code 0)
.venv\Scripts\python.exe scripts\sanitize_fixtures.py --check
.venv\Scripts\python.exe scripts\check_release.py

# 2) в индексе нет приватных/сборочных путей (вывод должен быть пустым)
git ls-files | findstr /i /r "^research/ ^live/ ^dist/ ^build/ ^\.venv/ ^docs/dev/ ^docs/research/ ^tests/_tmp/ \.exe$ \.zip$ \.msi$ \.log$ \.local\."

# 3) что именно попало в git из чувствительных папок
git ls-files docs/screenshots assets/fixtures docs
#    ожидаем: docs/screenshots/{hud_demo,hud_live,main_window}.png;
#    assets/fixtures/{inventory_real_snapshot.json, reward_*.png|jpg, ocr_live_ref_cells.json};
#    docs/{ACCEPTANCE,SAFETY,architecture,PUBLISHING}.md

# 4) нет ли в публичных текстах ников/локальных путей (термины — в приватном списке)
Get-ChildItem -Recurse -File -Include *.md,*.py,*.ps1,*.iss,*.yml,*.json,*.txt |
  Where-Object { $_.FullName -notmatch '\\(research|docs\\dev|docs\\research|live|tests\\_tmp|\.venv|dist|build|__pycache__)\\' } |
  Select-String -Pattern (Get-Content research\archive\pii_terms.local.txt | Where-Object { $_ -and $_ -notmatch '^#' })
#    ожидаем: пусто (или только этот приватный список/исходные research-файлы, которые в git не идут)
```

Визуально перед push откройте `docs/screenshots/hud_demo.png`, `docs/screenshots/hud_live.png` и
три `assets/fixtures/reward_*` — ников и читаемых имён игроков быть не должно. `docs/screenshots/main_window.png`
не должен содержать ничего, кроме окна HavvFrame.

Дополнительно:

- `research/archive/fixtures_raw/` и `research/archive/pii_terms.local.txt` — **никогда** не
  `git add -f`.
- Не коммитить `dist/` (там exe/zip/setup), `build*/`, `.venv/`, `tests/_tmp/`, `live/`.
- Не добавлять в публичные docs реальные ники, e-mail, `%USERPROFILE%`-пути, абсолютные пути с буквой диска, session-id
  из `EE.log`.
- Если добавляете новый скриншот — кладите только обезличенную версию в `docs/screenshots/` и
  добавляйте координаты блюра в `scripts/sanitize_fixtures.py`.

## 6. Тег и GitHub Release — 0.9.0 (стабильный)

Версия в `CHANGELOG.md` — `[0.9.0] — 2026-12-25`; `src/havvframe/__init__.py` —
`__version__ = "0.9.0"`; `pyproject.toml` — `version = "0.9.0"` (PEP 440). Это
делает `scripts/release.ps1 -Version 0.9.0` (он же считает numeric-версию установщика
`0.9.0.0`). Release создаётся только после успешной сборки, аудитов и заполнения
`docs/ACCEPTANCE.md` §66 фактическими SHA-256 и итогами; чистый клон и CI после
публикации проверяются отдельно, их результаты записаны в §66.

```powershell
git add -A
git commit -m "Release 0.9.0"
git tag -a v0.9.0 -m "HavvFrame 0.9.0"
git push origin main
git push origin refs/tags/v0.9.0
```

Только эти две push-команды: **никогда** не `git push --tags`/`--follow-tags` и не
`git push origin main --tags` (см. §4). Не переиспользовать тег или Release
`v0.9.0-beta.1`.

Порядок для 0.9.0 выполнен 25.12.2026: сборка — коммит `25f950e`, релизная документация —
коммит `657e813dd33f7a9b8baf818720378a6a6964feec` (изменений кода между ними нет).
Аннотированный тег `v0.9.0` — объект `d947b311448859fe0a351c90c3bbc52ce8fdc437`, tagger
`HavvFrame contributors`, taggerdate 2026-12-25 15:54:39 +0300, указывает на
`657e813dd33f7a9b8baf818720378a6a6964feec`. `git push origin main` — `5148b16..657e813`;
`git push origin refs/tags/v0.9.0` — только новый тег; remote `refs/heads/main` и peeled
tag на момент пуша равны `657e813dd33f7a9b8baf818720378a6a6964feec`.

GitHub Release опубликован: id `497326871`, tag `v0.9.0`, title `HavvFrame 0.9.0`, URL
https://github.com/FearkeCPO/HavvFrame/releases/tag/v0.9.0, published_at
`2026-12-25T12:58:21Z` (15:58:21 MSK), `draft=false`, `prerelease=false`,
target_commitish `main`; `/releases/latest` вернул тот же id/tag (`prerelease=false`).

Параметры стабильного Release: tag `v0.9.0`, title `HavvFrame 0.9.0`, описание — секция
`[0.9.0]` из `CHANGELOG.md`; «This is a pre-release» не отмечено, включено «Set as the
latest release» (`prerelease=false`; для 0.9.0 Latest подтверждён `/releases/latest`).
Ассеты из `dist/`:

| Ассет | Что это |
|---|---|
| `HavvFrame-0.9.0-portable.zip` | портативная сборка: `HavvFrame.exe` + `_internal/` + публичные docs/скриншоты |
| `HavvFrame-0.9.0-setup.exe` | установщик Inno Setup (per-user, ярлыки, деинсталляция); numeric-версия `0.9.0.0` |
| `SHA256SUMS.txt` | SHA-256 zip и setup (проверка: `Get-FileHash <файл> -Algorithm SHA256`) |

Загружены (state `uploaded`): zip id `940643329` (190 037 369 байт), setup id `940654516`
(140 725 084 байт), SHA256SUMS id `940662795` (187 байт); все три скачаны обратно с GitHub,
SHA-256 совпали с локальными (см. `docs/ACCEPTANCE.md` §66).

GitHub сам добавит Source code (zip/tar.gz) — отдельный `-src.zip` не нужен. `dist/` в git не
коммитится. В release notes (и в README) — ограничения: Windows 11 x64 (Windows 10 не
тестировалась и не гарантируется), EXE не подписан (SmartScreen → «Подробнее → Выполнить в
любом случае»), автообновления нет (обновления вручную с GitHub Releases), нужен интернет
для цен WFM/live API, авто-применение OCR-наблюдений и живой POST `perTrade:1` публично
вживую не подтверждены, установщик не проверялся на чистой Windows 11 VM.

## 7. Сборка релиза

Требования: **Windows 11 x64** (Windows 10 не тестировалась и не гарантируется), Python 3.11
x64, интернет (pip), Inno Setup 6 — опционально.

> В примерах используется Windows PowerShell 5.1 (`powershell -NoProfile -ExecutionPolicy
> Bypass -File ...`): скрипты требуют только `#Requires -Version 5.1`. Если установлен
> PowerShell 7, можно писать `pwsh -File ...` — результат тот же.

```powershell
cd HavvFrame
C:\Python311\python.exe -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
# опционально, для установщика:
winget install --id JRSoftware.InnoSetup --exact --silent
```

Основная команда (делает всё: версия → аудит PII → pytest → PyInstaller → чистый staging →
zip → installer → SHA256):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release.ps1 -Version 0.9.0
```

Что делает `scripts/release.ps1`:

1. `-Version X.Y.Z` или prerelease `X.Y.Z-beta.N` (по умолчанию — текущая
   `havvframe.__version__`): для `0.9.0` ставит `__version__ = "0.9.0"` в
   `src/havvframe/__init__.py`, `0.9.0` (PEP 440) в `pyproject.toml` и сам считает
   numeric-версию установщика `0.9.0.0`; `-NoBump` — не менять файлы. Prerelease-схема
   сохранена для будущих бета/rc (`0.9.1-beta.1` → `0.9.1b1`, см. §65).
2. `sanitize_fixtures.py --check` и `check_release.py` (PII/фикстуры/индекс).
3. Полный `pytest` (если не `-SkipTests`).
4. `pyinstaller --noconfirm --clean HavvFrame.spec` → `dist\HavvFrame\` (если не `-SkipBuild`).
5. **Чистый staging** `build\release_stage\HavvFrame`: копия onedir-сборки, но `docs/` полностью
   пересобирается из публичных документов (`SAFETY.md`, `ACCEPTANCE.md`, `PUBLISHING.md`,
   `docs/screenshots/*`), а `docs/dev`, `research`, `live`, `tests` удаляются, даже если старый
   `build.ps1` их туда положил. Staging проверяется `check_release.py --scan-dir`.
6. `dist\HavvFrame-0.9.0-portable.zip` (если не `-SkipZip`).
7. `dist\HavvFrame-0.9.0-setup.exe` через ISCC (если найден и не `-SkipInstaller`; ищет
   `ISCC.exe` в `%LOCALAPPDATA%\Programs\Inno Setup 6`, `Program Files`, `PATH` или `$env:ISCC_PATH`).
8. `dist\SHA256SUMS.txt` и итоговая сводка.

Полезные режимы:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release.ps1 -ChecksOnly                              # только аудит PII/фикстур
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release.ps1 -SkipTests -SkipBuild -SkipInstaller    # пересобрать staging+zip из готового dist
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release.ps1 -Version 0.9.0 -SkipBuild -SkipInstaller # пересобрать zip/setup из уже собранного exe
```

Замечания:

- `release.ps1` не коммитит, не ставит тег и не пушит. Если рабочая копия git «грязная», скрипт
  остановится (обойти локально: `-AllowDirty`).
- Полный `pytest` локально: `research/` на месте, поэтому live-тесты `EE.log` выполняются, а
  opt-in live-тест Market — skipped (1 skipped). На чистом клоне без `research/` тесты с живым
  логом пропускаются (`_vision_fixtures.py` делает `pytest.skip`), а `test_ocr_cells...` теперь
  читает `assets/fixtures/ocr_live_ref_cells.json` — падений из-за отсутствия `research/` нет.
- Старый `build.ps1` оставлен для быстрой сборки; каноническая релизная сборка — `release.ps1`
  (он не доверяет содержимому `dist\HavvFrame\docs` и всегда пересобирает его из публичных docs).
- `dist\HavvFrame\` и `dist\*.zip` в git не попадают.

### Проверка, что `requirements-dev.txt` ставится в чистый venv

```powershell
C:\Python311\python.exe -m venv build\pipcheck
build\pipcheck\Scripts\python.exe -m pip install --dry-run -r requirements-dev.txt
# реальная установка (по желанию): build\pipcheck\Scripts\python.exe -m pip install -r requirements-dev.txt
```

`--dry-run` проверяет разрешение всех версий без изменения окружения. В этом окружении dry-run
выполнен успешно: exit 0, «Would install …» 43 пакета (PySide6 6.12.1, pyinstaller 6.22.3,
pytest 9.2.0, winrt-* 4.2.1/4!10.0.28000.3231 и т.д.).

## 8. Установщик

Основной установщик — Inno Setup 6: `installer/HavvFrame.iss` → `dist/HavvFrame-<version>-setup.exe`.

- **Per-user**, без UAC: `%LOCALAPPDATA%\Programs\HavvFrame` (`PrivilegesRequired=lowest`,
  `DisableDirPage=yes`).
- Ярлыки: меню «Пуск» (`HavvFrame`, а также `Uninstall HavvFrame`) и рабочий стол (задача
  `desktopicon`, отмечена по умолчанию).
- Деинсталляция: «Параметры → Приложения» / `unins000.exe`; удаляет файлы программы и ярлыки.
  Пользовательские данные `%LOCALAPPDATA%\HavvFrame` (БД, логи, `config.json`) **не** удаляются.
- В конце установки предлагает запустить `HavvFrame.exe` (`skipifsilent` — тихая установка без
  запуска).
- `MinVersion=10.0.22000`, `ArchitecturesAllowed=x64compatible` — Windows 11 x64 (Windows 10
  не тестировалась и не гарантируется).
- EXE не подписан: Windows SmartScreen покажет «Неизвестный издатель» → «Подробнее → Выполнить
  в любом случае». Это ожидаемо; для подписи нужен сертификат Code Signing (к релизу 1.0).
- Установщик собирается из **чистого staging** (только публичные docs/скриншоты); исходные
  `docs/dev/*` с никами в него не попадают.
- Ручная сборка (если нужно без `release.ps1`): сначала подготовить staging (см. шаг 5 выше), затем
  ```powershell
  & "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" `
    /DMyAppVersion=0.9.0 /DMyAppVersionNumeric=0.9.0.0 `
    /DStageDir="$PWD\build\release_stage\HavvFrame" installer\HavvFrame.iss
  ```
  `-DStageDir` должен быть абсолютным путём; по умолчанию `.iss` берёт `..\dist\HavvFrame`.

### Запасной вариант: `scripts/install.ps1` (без Inno)

Если ISCC недоступен или установщик не собрался, можно установить из portable zip тем же
per-user способом (ярлыки + запись в «Приложениях»):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1                                  # последний dist\HavvFrame-*-portable.zip
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1 -ZipPath dist\HavvFrame-0.9.0-portable.zip -NoLaunch
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1 -Uninstall                       # снять установку (данные в %LOCALAPPDATA%\HavvFrame остаются)
```

Скрипт копирует себя в `%LOCALAPPDATA%\Programs\HavvFrame\uninstall.ps1`, создаёт ярлыки в меню
«Пуск» и на рабочем столе, пишет per-user запись `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\HavvFrame`.
Администратор не нужен. Если HavvFrame запущен — попросит выйти через трей (или `-Force`).

## 9. CI (`.github/workflows/ci.yml`)

- `core-tests` (обязательный): `windows-latest`, Python 3.11 x64, `pip install -r requirements-dev.txt`,
  `sanitize_fixtures.py --check`, `check_release.py`, `pytest tests/core tests/market -q`.
  Не требует `research/`, живого OCR или сети (live Market-тест skipped).
- `ui-tests` (advisory, `continue-on-error: true`, `timeout-minutes: 15`):
  `pytest tests/app tests/vision -q` (app первым: после teardown QApplication в vision
  `theme._FONTS_LOADED` остаётся True, и app-layout тесты в обратном порядке падают).
  Установка русского OCR из CI убрана:
  `Install-Language ru-RU` / `Add-WindowsCapability -Online -Name Language.OCR~~~ru-RU` на
  hosted-раннере зависали — job провёл 24м17с в шаге установки, pytest не стартовал, сработал
  timeout. На GitHub-hosted раннерах ru-RU OCR нет: два теста с собственным guard'ом
  пропускаются (`tests/vision/test_compat_011.py:1135`, `tests/vision/test_reward_ocr.py:338`),
  tesseract-тесты — без gitignored `assets/tesseract`, а OCR-зависимые тесты
  `test_reward_ocr.py` (13) пропускаются runtime-проверкой при отсутствии русского OCR-движка. Поэтому
  job advisory и не блокирует CI. Полный набор тестов перед релизом прогоняется локально
  (см. `release.ps1`). После исправлений run #5 на `1b361d3` — оба job зелёные.
- Тесты, которым нужен приватный `research/vision/live/ee-live.log`, на CI пропускаются
  (`pytest.skip`), это ожидаемо.
- CI не собирает exe/установщик. Сборка — локально `scripts/release.ps1`.
- Локальный полный прогон (25.12.2026): **2332 passed, 1 skipped** (167,54 с;
  collected **2333**; skipped — opt-in live Market); `tests/core`, `tests/vision`,
  `tests/market`, `tests/app` — зелёные. `git diff --check`,
  `sanitize_fixtures.py --check`, `check_release.py` — PASS.
- Релизная сборка 25.12.2026 (коммит `25f950e`):
  `release.ps1 -Version 0.9.0` — exit 0; pytest внутри скрипта прошёл, маркеры
  fixture/release/stage-аудитов — PASS, staging чист. Stage-аудит
  `check_release.py --scan-dir build\release_stage\HavvFrame` — PASS (561 файл,
  8 текстовых файлов; только известные предупреждения о захардкоженных путях с диском);
  `sanitize_fixtures.py --check`, `check_release.py` — exit 0. Собраны
  `dist\HavvFrame\HavvFrame.exe`, portable zip, setup и SHA256SUMS; локальный smoke
  собранного exe — PASS. Факты и SHA-256 — в `docs/ACCEPTANCE.md` §66.
- После публикации (25.12.2026) проверено: аннотированный тег `v0.9.0` — объект
  `d947b311448859fe0a351c90c3bbc52ce8fdc437`, tagger `HavvFrame contributors`,
  taggerdate 2026-12-25 15:54:39 +0300, коммит
  `657e813dd33f7a9b8baf818720378a6a6964feec` (docs-коммит после сборки `25f950e`;
  изменений кода нет); стабильный GitHub Release id `497326871` (tag `v0.9.0`, title
  `HavvFrame 0.9.0`, published_at `2026-12-25T12:58:21Z`, `prerelease=false`) — Latest
  по `/releases/latest`; все 3 скачанных с GitHub ассета совпали с локальными по
  SHA-256. Чистый клон с GitHub main (`--depth 1 --branch main`, HEAD `657e813`):
  `sanitize_fixtures.py --check` — PASS, `check_release.py` — PASS (223 текстовых файла,
  0 локальных PII-терминов, только известные предупреждения о захардкоженных путях с
  диском); полный pytest — **2322 passed, 11 skipped, 1 warning in 179.61s** (пропуски —
  gitignored research/Tesseract-ассеты; предупреждение — известный DeprecationWarning
  `app.py` invalid escape). Ранее чистый клон из тега дал те же 2322/11/1 за 171.10s.
  GitHub Actions CI — run id `51788661702`, workflow `CI`, head_sha `657e813`, status
  completed, conclusion success:
  https://github.com/FearkeCPO/HavvFrame/actions/runs/51788661702.
  Исторический baseline беты (809/810, клон 799/11 на `df7e668`) сохранён в §65 и не
  является актуальным.

## 10. Статус 0.9.0 и что осталось сделать вручную после релиза

**Статус на 25.12.2026 (стабильный релиз 0.9.0 опубликован):** версия `0.9.0`,
About/CHANGELOG/README/PUBLISHING и pinned-тесты подготовлены; локальный полный прогон —
**2332 passed, 1 skipped** (167,54 с), `git diff --check`,
`sanitize_fixtures.py --check`, `check_release.py` — PASS. Стабильная сборка выполнена
из коммита `25f950e`: `release.ps1 -Version 0.9.0` — exit 0, stage-аудит — PASS
(561 файл), собраны `dist\HavvFrame\HavvFrame.exe`, portable zip, setup и SHA256SUMS,
локальный smoke собранного exe — PASS (см. `docs/ACCEPTANCE.md` §66). Опубликованы
аннотированный тег `v0.9.0` (объект `d947b311448859fe0a351c90c3bbc52ce8fdc437`, tagger
`HavvFrame contributors`, taggerdate 2026-12-25 15:54:39 +0300, коммит
`657e813dd33f7a9b8baf818720378a6a6964feec` — docs-коммит релиза после сборки `25f950e`,
изменений кода между ними нет) и стабильный GitHub Release id `497326871`, tag `v0.9.0`,
title `HavvFrame 0.9.0`, URL https://github.com/FearkeCPO/HavvFrame/releases/tag/v0.9.0,
published_at `2026-12-25T12:58:21Z` (15:58:21 MSK), `draft=false`, `prerelease=false`,
target_commitish `main`; `/releases/latest` вернул тот же id/tag (`prerelease=false`).
Все 3 ассета загружены (state `uploaded`): zip id `940643329` (190 037 369 байт), setup
id `940654516` (140 725 084 байт), SHA256SUMS id `940662795` (187 байт); скачаны с
GitHub, SHA-256 совпали с локальными. Чистый клон с GitHub main (`--depth 1 --branch
main`, HEAD `657e813`): `sanitize_fixtures.py --check` — PASS, `check_release.py` — PASS
(223 текстовых файла, 0 локальных PII-терминов, только известные предупреждения о
захардкоженных путях с диском); полный pytest — **2322 passed, 11 skipped, 1 warning in
179.61s** (пропуски — gitignored research/Tesseract-ассеты; предупреждение — известный
DeprecationWarning `app.py` invalid escape). CI GitHub Actions — run id `51788661702`,
head_sha `657e813`, status completed, conclusion success:
https://github.com/FearkeCPO/HavvFrame/actions/runs/51788661702. Установщик в чистой
Windows 11 VM по-прежнему не запускался; живое авто-применение OCR-наблюдений и живой
POST `perTrade:1` на WFM не подтверждены (подробности и SHA-256 — в
`docs/ACCEPTANCE.md` §66, значения не выдумывать). Это обновление документации после
релиза код не меняет; remote `main` на момент публикации — `657e813`.

Историческая бета `v0.9.0-beta.1` опубликована 22.12.2026 как **Pre-release** (не
Latest): сборка, чистый клон, аудит, тег и Release сделаны, факты и артефакты — §65.
Повторно собирать, тегировать или публиковать бету1 не нужно; её тег/Release не
переиспользуются.

После публикации стабильного релиза остаётся вручную:

1. **Smoke на чистой Windows 11 VM.** Установщик ещё не запускался: проверить установку
   (SmartScreen → «Подробнее → Выполнить в любом случае»), ярлыки и деинсталляцию;
   portable-сборку; онбординг/selfcheck/инвентарь/реликвии/WFM. Локальный smoke
   `dist\HavvFrame\HavvFrame.exe --debug` в изолированном окружении (процесс жив 12 с, окно
   HavvFrame) — не замена VM.
2. **Мониторить GitHub Issues**; при необходимости выпустить `0.9.1`.
3. **Не-блокеры:** скриншоты README сняты на 0.9.0-beta.1 и для 0.9.0 не переснимались
   (можно переснять отдельно); живой POST `perTrade:1` на WFM и авто-применение
   OCR-наблюдений публично вживую не подтверждены; живой POST требует отдельного
   явного согласия владельца — авторизация стабильного релиза не покрывает live
   API-тест; LedgerX не хранит ранг; остальные известные ограничения — в
   `docs/ACCEPTANCE.md` §66 и ограничениях README.

**Для следующего релиза (0.9.1 / 1.0):** чек-лист сборки, версии, установщика и аудитов —
§7, тега и GitHub Release — §6; перед стартом подтвердить его у владельца простым языком.
Артефакты прошлых версий не коммитить в git; старые версии — в
`research/archive/<version>/`. Новый тег пушить только явной ссылкой
`git push origin refs/tags/vX.Y.Z` (см. §4).
