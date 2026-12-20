# HavvFrame

**HavvFrame** — десктопное приложение для Windows, которое запускается перед Warframe и дальше
само работает в фоне: при появлении экрана выбора наград реликвий рисует поверх игры
прозрачные плашки с **минимальной текущей ценой Warframe.Market**, **дукатами** и **пометками
вашего инвентаря** («Уже есть: 2 шт.», «В кузнице», «Не хватает для сета: 2 из 4», «Освоено»).
Когда экран наград закрывается — плашки исчезают.

Никаких ручных скриншотов, консоли и Overwolf-приложений: запустил `HavvFrame.exe` перед игрой —
и всё.

![Живой HUD в Warframe](docs/screenshots/hud_live.png)

> Живой кадр из Neo-разрыва бездны (Ороkin Defense, RU-клиент, 2560×1440): 4/4 награды распознаны,
> цены — самый дешёвый онлайн-sell Warframe.Market на момент прогона, дукаты и пометки инвентаря.
>
> Живой HUD на 2 игрока (v0.1.2, 2560×1440, 100%): [docs/screenshots/hud_live_2p.png](docs/screenshots/hud_live_2p.png)
> — плашки под двумя центрированными карточками; ники игроков обезличены.

## Скриншоты

| HUD поверх экрана наград | Окно HavvFrame |
|---|---|
| ![HUD](docs/screenshots/hud_demo.png) | ![Окно](docs/screenshots/main_window.png) |

## Установка и первый запуск

Скачайте последний релиз из **GitHub → Releases**:

- **`HavvFrame-0.1.3-setup.exe`** — установщик (per-user, без прав администратора): ярлыки в
  «Пуск» и на рабочем столе, деинсталляция, опция «Запустить HavvFrame».
- **`HavvFrame-0.1.3-portable.zip`** — портативная сборка: распаковать в любую папку и запустить
  `HavvFrame.exe` из корня архива (рядом лежат `_internal/`, `docs/`, README).
- `SHA256SUMS.txt` — контрольные суммы (`Get-FileHash <файл> -Algorithm SHA256`).

Python и права администратора **не нужны** — всё упаковано в exe.

**Что нужно:**
- Windows 10/11 x64;
- Warframe (Steam), **русский клиент**, режим **«Без рамки»** (borderless), соотношение 16:9;
- для пометок инвентаря — установленный и запущенный **AlecaFrame** (как обычно, до старта игры);
  без него HUD покажет только цены и дукаты (либо «Импорт JSON…» в окне);
- интернет для цен Warframe.Market.

**Первый запуск:**
1. Запустите `HavvFrame.exe` (или ярлык после установки). Появится окно статуса и значок
   **HavvFrame** в трее.
2. При желании нажмите **«Проверить готовность»** — приложение проверит каталог, `EE.log`/DBWIN,
   AlecaFrame, Windows OCR, доступность Warframe.Market, путь к игре и раскладку экрана и покажет
   ✓/⚠/✗ с подсказками.
3. Запустите Warframe — кнопкой **«▶ Запустить Warframe»** (нужен запущенный Steam) или как обычно
   из Steam. HavvFrame ловит экран по логу в любом случае.
4. Зайдите в обычный **Разрыв бездны** (Meso/Lith/Neo/Axi) с реликвией. При появлении экрана
   наград HUD сам покажет под каждой наградой цену, дукаты и пометки. Выберите награду — плашки
   исчезнут.
   > **Соло:** экрана выбора наград нет — награда сразу уходит в инвентарь, HUD не появляется
   > (это норма, для соло он не нужен). **1 карточка** бывает, когда реликвию открыл только один
   > игрок в пати (например, из 2 игроков открыл 1): экран показывает одну карточку — HUD встанет
   > под неё.
5. Без игры: кнопка **«Демо HUD»** — распознает встроенный скриншот наград и покажет плашки на
   15 секунд (реальные цены Warframe.Market, реальные пометки инвентаря).

> `HavvFrame.exe` не подписан: Windows SmartScreen может показать «Неизвестный издатель» →
> «Подробнее → Выполнить всё равно». Возможны ложные срабатывания антивируса на PyInstaller-сборку.

> **AlecaFrame:** чтобы её панель не накладывалась на плашки HavvFrame, выключите в AlecaFrame
> Settings → Overlays → Relics: «Enable relic rewards overlay» и «Enable relic recommendations
> overlay». Инвентарь (файл `lastData.dat`) при этом продолжит обновляться. Если что-то всё же
> перекрывается — сдвиньте HUD в настройках HavvFrame.

## Возможности (0.1.3)

- **Автоматический инвентарь** — пассивное чтение локального кэша AlecaFrame
  (`%LOCALAPPDATA%\AlecaFrame\lastData.dat`, AES-128-CBC/PKCS#7). Пометки: «Уже есть: N шт.
  (чертёж/часть/мод)», «В кузнице», «Не хватает для сета: K из N» / «Сет собран»,
  «Освоено (ранг R/30)»; учтены собранные компоненты, реликвии, `XPInfo`. Есть «Обновить
  инвентарь» и ручной «Импорт JSON…».
- **Триггер экрана наград** — `EE.log` + DBWIN-слушатель `OutputDebugString` (как у WFInfo):
  `Got rewards` приходит без задержки флаша файла; файловый watcher — запасной. Учитываются
  alt-tab, повторные маркеры, `EndOfMatch`-спам в endless-миссиях.
- **Устойчивость к задержкам логов (0.1.2)** — `open`-watchdog: если `Got rewards` потерян (DBWIN
  на некоторых системах теряет до половины строк) или `EE.log` сброшен поздно, OCR запускается от
  `Relic rewards initialized` через 1 с; HUD показывается, только если распознана хотя бы одна
  карточка. Устаревшие файловые события (старше 2.5 с относительно свежей строки того же флаша)
  игнорируются. HUD получает фактическую раскладку распознавателя (`layout`) — плашки под
  реальными колонками и найденным UI scale.
- **Выбор лучшей OCR-попытки (0.1.3)** — приоритет: авто-детект раскладки → совпадение UI scale с
  `EE.cfg` → доля распознанных карточек → confidence → более поздняя попытка. Fallback на 4
  колонки больше не может «победить» верную раскладку на 2–3 карточки (был баг: 4 плашки на 2
  предмета, когда карточки ещё анимировались или мод без подписи).
- **OCR** — Windows OCR `ru-RU` по 4 колонкам (маска яркости, ×2 LANCZOS, ретраи), fuzzy-матчинг
  по 618 наградам или пулу реликвий; задержка 0.6 с и до 3 попыток; при сомнении — «?».
- **Цены** — `https://api.warframe.market/v2/orders/item/{slug}/top`: самый дешёвый **онлайн**-sell,
  `perTrade`, кэш 45 с, лимит ≤3 rps, stale-fallback, prefetch пула; **дукаты** из каталога;
  Crossplay — тумблер (по умолчанию выкл.).
- **HUD** — PySide6, click-through/topmost/no-activate, не крадёт фокус; плашки под фактическими
  колонками; бейдж «ВЫ»; скрытие при закрытии экрана и alt-tab.
- **Совместимость (0.1.2+)** — 1920×1080 / 2560×1440 / 3840×2160, best-effort 16:10 и 21:9,
  чтение UI scale из `EE.cfg` (цель — 125%), определение числа карточек по кадру (1 — если
  реликвию открыл только один игрок; 2/3/4 — по числу открывших; авто-детект с фолбэком).
- **Надёжность запуска** — single-instance (второй запуск показывает окно первого и выходит),
  «Проверить готовность», настройка пути к Warframe, понятные сообщения лаунчера.
- **Настройки** — путь к Warframe (`game_dir`), сдвиг HUD (`hud_offset_x`/`hud_offset_y`, в
  эталонных px 2560×1440), Crossplay, вкл/выкл оверлея; «О программе», «Открыть папку логов».
- **Трей** — «Открыть HavvFrame», «Запустить Warframe», «Демо HUD», «Выход». Закрытие окна
  прячет приложение в трей.

## Безопасность и соответствие правилам игры

HavvFrame построен **без** перехвата трафика, чтения памяти и изменения файлов игры. Подробно —
[docs/SAFETY.md](docs/SAFETY.md).

**Используется только:**
- `EE.log` (`%LOCALAPPDATA%\Warframe\EE.log`) и тот же поток `OutputDebugString` (DBWIN) — только
  чтение; так работает WFInfo (DE[Aidan] подтверждал, что его не банят);
- скриншот экрана в момент экрана наград + Windows OCR (локально);
- внешнее прозрачное click-through окно HUD (без инжекта, без перехвата ввода);
- публичный API `api.warframe.market` (только чтение цен);
- локальный кэш AlecaFrame `lastData.dat` — пассивное чтение файла, который пишет AlecaFrame
  (Overwolf GEP; по FAQ AlecaFrame — «explicitly fine in DE's Third Party Policy»).

**Не используется:** MITM/HTTPS-прокси, установка CA, системный прокси, hosts-подмена,
WinDivert/Proxifier, чтение/запись памяти игры, инъекции, хуки, изменение файлов игры,
автоматизация ввода/клики/макросы, логин в companion API с паролем DE.

**Дисклеймер.** Любое стороннее ПО в Warframe — «use at your own risk» (официальная статья DE
«Third Party Software and You»). HavvFrame не читает память игры, не перехватывает трафик, не
меняет файлы и не автоматизирует ввод; окончательное решение об использовании — за вами.

## Ограничения и статус проверки

Проверено на живом экране (RU-клиент, borderless):
- **2560×1440, UI 100%, 4 игрока** (v0.1.0): 4/4 награды, HUD появляется/скрывается, два экрана
  подряд (Neo-разрыв, Ороkin Defense);
- **2560×1440, UI 100%, 2 игрока** (v0.1.2, 14:26): HUD 2/2 — «Бёрстон Прайм (Чертеж)»: 2 плат.,
  15 дукатов, «Уже есть: 2 шт. (чертёж)», «Не хватает для сета: 1 из 4»; «Перигаль Прайм (Чертеж)»:
  2 плат., 15 дукатов, «Не хватает для сета: 3 из 4»; плашки под 2 центрированными колонками,
  скрылись по `Relic reward screen shut down`. Кадр: [docs/screenshots/hud_live_2p.png](docs/screenshots/hud_live_2p.png),
  разбор — [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md) §9;
- **1920×1080 (100% и 125%) и 2560×1440 (125%), 2 игрока** — на реальных кадрах пользователя:
  детект 2 карточек, колонки 0.75× (1080p) / как при 100% (на 125% экран наград не масштабируется),
  OCR 2/2 во всех трёх. Сам HUD в этих трёх экранах не снят (в те моменты приложение
  пересобиралось/отлаживалось).

**Соло:** экрана выбора наград в соло нет — награда сразу приходит в инвентарь, HUD не нужен и не
появляется (это норма; по логу в соло нет `OpenVoidProjectionRewardScreen`/`Got rewards`).
**1 карточка** — когда реликвию открыл только один игрок в пати (например, 2 игрока, открыл 1);
наша модель ставит её по центру (как WFInfo) — синтетически детект/OCR/HUD работают, живьём такой
экран ещё не попадался.

По-прежнему best-effort (живых подтверждений нет): 3840×2160, 16:10 (1920×1200), 21:9 (3440×1440),
3 игрока (2 и 4 проверены), 1-карточный экран, UI scale, если экран наград всё же масштабируется.
При неуверенности HUD покажет «?», а не неверную цену.

- **Только RU-клиент.** EN-клиент не поддерживается (матчинг по русским именам).
- **Requiem-разрывы на Kuva Fortress (Dakata)** — известный баг игры: экран выбора наград не
  появляется, HUD не показывается. Используйте обычные разрывы (Meso/Lith/Neo/Axi).
- **DBWIN может терять строки:** на тестовой машине даже нативный C#-слушатель получал ~половину
  сообщений `OutputDebugString`; `Got rewards` может не дойти. С 0.1.2 есть `open`-watchdog
  (OCR стартует от `Relic rewards initialized`) и фильтр устаревших файловых событий; файловый
  `EE.log` — запасной путь (флаш наблюдался 0.3–15.3 с). Если параллельно запущены
  WFInfo/DebugView, события могут делиться между слушателями; запускайте один экземпляр
  HavvFrame (single-instance есть).
- **Каталог зашит в сборку** (актуальность 2026-12-20): автообновления каталога нет; после крупных
  обновлений игры новые предметы могут не матчиться.
- **Hover-tooltip игры / панель AlecaFrame** могут перекрывать плашки — используйте сдвиг HUD.
  Тултип при наведении также перекрывает названия карточек — не держите курсор над карточкой,
  пока идёт экран наград, иначе OCR получит «?».
- **Карточки-моды без текстовой подписи** (например, «Нетра» — название показывается только в
  тултипе) OCR прочитать не может → плашка «?» (без цены); остальные карточки показываются как
  обычно.
- **Windows 10** не тестировалась; **другая машина/аккаунт** — авто-поиск Warframe и установка
  проверены только локально (установщик протестирован тихой установкой в temp-папку).
- **Один монитор / масштаб Windows 100%** — проверено; DPR 125–150% Windows и мультимонитор не
  тестировались.
- `HavvFrame.exe` не подписан (SmartScreen).

## Разработка

Нужны Python 3.11 x64 и интернет для зависимостей.

```powershell
C:\Python311\python.exe -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

# запуск из исходников (окно + трей)
.\run_havvframe.cmd
# демо HUD из исходников (без игры)
.venv\Scripts\python.exe tools\demo_hud.py
# офлайн-проверка OCR/матчинга без окна
.venv\Scripts\python.exe tools\demo_hud.py --no-network --no-hud

# тесты (в клоне без research/ часть live-тестов пропускается — это нормально)
.venv\Scripts\python.exe -m pytest

# проверка кадра: размер, UI scale, раскладка, карточки, OCR (и матчинг)
.venv\Scripts\python.exe tools\layout_probe.py <картинка> --match
```

**Сборка релиза** (версия, PII-аудит, тесты, PyInstaller, чистый staging, portable zip,
Inno Setup установщик, `dist\SHA256SUMS.txt`):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release.ps1 -Version 0.1.3
# опционально только проверки: -ChecksOnly
```

Установщик требует [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`winget install
JRSoftware.InnoSetup`); без него `scripts\install.ps1` — запасной per-user установщик из zip.
Пошаговая инструкция публикации на GitHub (что коммитить, тег, Release, PII-чек-лист) —
[docs/PUBLISHING.md](docs/PUBLISHING.md).

### Сбор живых кадров для калибровки

```powershell
$env:HAVVFRAME_CAPTURE_DIR = "$env:USERPROFILE\Desktop\HavvFrame-captures"
# опционально: $env:HAVVFRAME_CAPTURE_FORMAT = "jpg"
HavvFrame.exe
```

На каждый распознанный экран наград приложение сохраняет `full.png`, кропы карточек и
OCR-диагностику в `ready_<время>_<pid>/` (+ `latest.txt`). Прогоните 2–3 игрока / 1-карточный
экран (релик открыл только один игрок) / 1920×1080 / UI 125% и проверьте кадры через
`tools/layout_probe.py --capture-dir <папка> --last`.
Сводка по всем захватам (размер, UI scale, детект, OCR, флаги проблем):
`python tools/capture_summary.py <папка>`.
Внимание: `full.png` содержит ники игроков — не публикуйте их.

### Структура

```
assets/                 каталог (havvframe_catalog.sqlite), иконка, обезличенные фикстуры
src/havvframe/
  app.py                контроллер (потоки/сигналы, state machine, OCR, цены, HUD, демо)
  __main__.py           точка входа (--demo, --no-window, --debug, --version)
  single_instance.py    single-instance (QLocalServer)
  launcher.py           обычный запуск Warframe (без прокси/CA)
  core/                 paths, config, models, db, catalog, matching, selfcheck
  inventory/            normalizer, marks, service, alecaframe (watcher + AES)
  game/                 ee_log (tail + маркеры), debug_output (DBWIN), state_machine
  vision/               screen (геометрия/UI scale), capture, layout_detect, ocr, reward_parser
  overlay/              hud (PySide6 click-through HUD, offset)
  market/               client (Warframe.Market v2, кэш, лимитер, prefetch)
  ui/                   main_window, dialogs (Проверка готовности/О программе), tray, icons
tools/                  demo_hud, layout_probe, live_snapshot, make_icon, grab_screen
scripts/                release.ps1, sanitize_fixtures.py, check_release.py, install.ps1
installer/              Inno Setup (HavvFrame.iss)
docs/                   SAFETY, architecture, ACCEPTANCE, PUBLISHING, screenshots/
tests/                  pytest: core, vision, market, app
```

Публичный репозиторий не содержит `research/`, `docs/dev/`, `docs/research/`, `live/`,
`tests/_tmp/` — там были живые логи, сырой инвентарь и скриншоты с никами; публичные версии
фикстур и скриншотов лежат в `assets/fixtures/` и `docs/screenshots/` (обезличены).

## Приватность и данные

- Всё локально: `%LOCALAPPDATA%\HavvFrame\` (`havvframe.sqlite` — каталог + инвентарь + кэш цен;
  `logs\havvframe.log`; `config.json`).
- Сеть: только `api.warframe.market` (цены по slug). Никакой телеметрии/аналитики; инвентарь,
  `accountId`, nonce никуда не отправляются и не логируются.
- Удаление: деинсталлировать приложение и удалить `%LOCALAPPDATA%\HavvFrame` (приложение не
  создаёт системных сертификатов/прокси/записей реестра).
- Экспорт логов — кнопка «Открыть папку логов» (файл `havvframe.log`).

## Диагностика

| Симптом | Что проверить |
|---|---|
| HUD не появляется | окно HavvFrame → «Проверить готовность»; «Оверлей: ✓ слушаю EE.log + DBWIN»; игра в **borderless**; 16:9; RU-клиент; `%LOCALAPPDATA%\HavvFrame\logs\havvframe.log` (строки `reward screen ready`, `OCR attempt`); экран наград живёт 15 с; Requiem-разрывы на Kuva Fortress — баг игры |
| Нет пометок инвентаря | AlecaFrame установлен и запущен до игры; «Обновить инвентарь»; синк обновляется на логинах/загрузочных экранах (зайдите в реле/миссию и обратно) или «Импорт JSON…» |
| Цены «уточняется…»/«?» | нет интернета/Cloudflare/лимит Market; TTL 45 с; для особых наград (Форма, Кува, Осколок) цены нет — «—» |
| Плашки перекрывают панель AlecaFrame | выключить relic-оверлеи AlecaFrame (Settings → Overlays → Relics) или сдвинуть HUD в настройках HavvFrame |
| Второй запуск | просто откроется окно уже запущенного HavvFrame (single-instance) |
| Кнопка «Запустить Warframe» не работает | нужен запущенный Steam; либо запустите игру из Steam как обычно — HavvFrame всё равно поймает экран по логу |
| `--help`/демо в консоли с «кракозябрами» | кодировка консоли; запускайте с `-X utf8` или `chcp 65001` |

## Благодарности и лицензия

- [WFInfo](https://github.com/WFCD/WFInfo) — идея и проверенные приёмы: EE.log/DBWIN,
  OCR-раскладка, UI scale; [Sainan/alecaframe-inventory-parser](https://github.com/Sainan/alecaframe-inventory-parser)
  — AES-ключ/формат кэша AlecaFrame; [Warframe.Market API](https://docs.warframe.market/),
  [WFCD/warframe-items](https://github.com/WFCD/warframe-items) — каталог/реликвии;
  [FrameForge](https://github.com/WyrmStudios/FrameForge) — ориентир по данным инвентаря.
- Лицензия: [MIT](LICENSE) © 2026 HavvFrame contributors. Сторонние компоненты — см.
  [THIRD_PARTY.md](THIRD_PARTY.md); подробнее — [CREDITS.md](CREDITS.md).
- Изменения — [CHANGELOG.md](CHANGELOG.md); приёмка v0.1.0 — [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md);
  архитектура — [docs/architecture.md](docs/architecture.md).
