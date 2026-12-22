# HavvFrame — архитектура (v0.1.3)

> **Публичный репозиторий:** внутренние артефакты `research/`, `docs/research/`, `docs/dev/`,
> `live/` и `tests/_tmp/` в него не входят (там приватные данные разведки/разработки).
> Публичные документы: `README.md`, `docs/SAFETY.md`, `docs/ACCEPTANCE.md`, `docs/PUBLISHING.md`,
> `CHANGELOG.md`, `CREDITS.md`, `THIRD_PARTY.md`.

## 1. Что делает приложение

**HavvFrame** — десктопное приложение Windows, которое запускается перед Warframe и дальше само
работает в фоне:

1. **Инвентарь** — пассивно читает локальный кэш AlecaFrame `%LOCALAPPDATA%\AlecaFrame\lastData.dat`
   (AES-128-CBC/PKCS#7); альтернатива — ручной «Импорт JSON…». MITM/прокси исключены (см.
   `docs/SAFETY.md`).
2. **Экран наград реликвий** — ловит по `EE.log` + DBWIN (`OutputDebugString`), делает скриншот,
   распознаёт названия (Windows OCR ru-RU + маска яркости ×2), матчит на каталог (fuzzy).
3. **HUD** — прозрачный click-through оверлей поверх borderless-игры: под каждой наградой —
   типичная онлайн-цена Warframe.Market (платина), дукаты и пометки инвентаря; скрывается
   при закрытии экрана / alt-tab / таймауте.

Вводные: RU-клиент; цена — типичная **онлайн**-цена warframe.market (мода среди 4 самых дешёвых предложений); раздача через GitHub
(portable zip + Inno Setup установщик).

## 2. Стек

- Python 3.11, PySide6 6.12 (окно/трей/HUD), SQLite (каталог + инвентарь + кэш цен),
  Windows OCR (WinRT `Windows.Media.Ocr`, ru-RU), rapidfuzz, pillow/numpy/mss, requests,
  pycryptodome. **mitmproxy не используется** и в сборку не входит.
- DBWIN — через `ctypes` (kernel32: `DBWIN_BUFFER`/`DBWIN_DATA_READY`/`DBWIN_BUFFER_READY`).
- Сборка: PyInstaller onedir (`HavvFrame.spec`), `scripts/release.ps1` → portable zip + Inno Setup.
- Тесты: pytest (`.venv\Scripts\python.exe -m pytest`), `pythonpath = ["src"]` в `pyproject.toml`.

## 3. Структура репозитория

```
assets/
  havvframe_catalog.sqlite        # каталог (10.8 МБ): items/sets/relics/relic_rewards/recipe_products
  havvframe.ico
  fixtures/                       # ОБЕЗЛИЧЕННЫЕ фикстуры: инвентарь, 3 кадра наград, ocr_live_ref_cells.json
docs/                             # SAFETY, architecture, ACCEPTANCE, PUBLISHING, screenshots/
src/havvframe/
  __init__.py                     # __version__
  __main__.py                     # QApplication, single-instance guard, --demo/--no-window/--debug/--version
  app.py                          # HavvFrameApp: контроллер (потоки/сигналы, OCR, цены, marks, HUD, selfcheck)
  single_instance.py              # QLocalServer/QLocalSocket: второй запуск показывает окно первого
  launcher.py                     # обычный запуск Warframe (direct; без прокси/CA), поиск игры
  core/                           # paths, config, models, db, catalog, matching, selfcheck
  inventory/                      # normalizer, marks, service, alecaframe (watcher + AES)
  game/                           # ee_log, debug_output (DBWIN), state_machine
  vision/                         # screen, ui_scale, layout_detect, capture, ocr, reward_parser, fallback, items
  overlay/                        # hud (PySide6 click-through HUD, offset/layout)
  market/                         # Warframe.Market v2 client (кэш, лимитер, prefetch)
  ui/                             # main_window, dialogs (Готовность/О программе), tray, icons
tools/                            # demo_hud, layout_probe, capture_summary, live_snapshot, grab_screen, make_icon
scripts/                          # release.ps1, sanitize_fixtures.py, check_release.py, install.ps1, …
installer/HavvFrame.iss           # Inno Setup (per-user, ярлыки, деинсталляция)
tests/                            # pytest: core, vision, market, app
```

Публичный git НЕ содержит `research/`, `live/`, `docs/dev/`, `docs/research/`, `docs/NEXT.md`,
`tests/_tmp/`, `dist/`, `build*/`, `.venv/` — они закрыты `.gitignore` и проверяются
`scripts/sanitize_fixtures.py --check` + `scripts/check_release.py`.

## 4. Потоки и жизненный цикл

**Запуск** (`__main__.py`): `ensure_dpi_awareness` → `QApplication` → `SingleInstance.acquire()`
(второй экземпляр шлёт `show` первому и выходит с 0) → `load_config()` → `HavvFrameApp` →
`MainWindow` → `guard.bind_window(window)` → трей → `controller.start()` → `qt_app.exec()`.
`--no-window` не показывает окно (его можно открыть из трея/вторым запуском); `--demo` через 1 с
запускает `run_demo()`.

**Инвентарь.** `AlecaFrameWatcher` (mtime раз в секунду) → `InventoryService.apply_raw_payload(
payload, "alecaframe")` → нормализация → `inventory_*` в SQLite → `load_snapshot()`. При старте
снимок сразу читается из БД. `RewardCard.marks = InventoryService.marks_for_item(item)`.
Ручной импорт — `apply_raw_payload(payload, "import")`.

**Экран наград.**
- `EELogWatcher` (файл, start_at_end, poll 0.1 с, ротация/truncate) + `DebugOutputWatcher` (DBWIN,
  zero-delay). Оба парсят строки одним `parse_ee_line`; события DBWIN имеют приоритет, файловые
  дубли с `timestamp <= _dbwin_last_ts` отбрасываются.
- `RewardStateMachine` (`game/state_machine.py`): `open` → OPEN; `ready` (`Got rewards`) → READY
  (callback `on_ready(pool, local)`); `relic_uid` копит пул; `close` → IDLE
  (`on_close`); `focus_lost/focus_gained` → скрыть/показать; таймауты: ready → 15.8 с, open → 20 с,
  debounce ready 1.0 с. `end_of_match` (`EndOfMatch.lua: Initialize`) **игнорируется** — в
  endless/Requiem-миссиях он спамится посреди боя; закрытие — только `Relic reward screen shut
  down` / `CloseVoidProjectionRewardScreen` / дедлайн.
- `app._on_screen_ready`: prefetch пула → worker-поток: sleep `ocr_initial_delay=0.6` →
  `RewardRecognizer.recognize(pool=…, local_item=…)` (1–4 карточки, до `ocr_max_attempts=3`
  попыток с `ocr_retry_delay=0.5`; лучшая по `(ok_count, score)`), `_last_layout =
  recognizer.last_layout` → `_ocr_done(token, cards)` (устаревшие токены отбрасываются).
- **Устойчивость к задержкам логов (0.1.2).** `EELogWatcher._feed` помечает каждое событие
  `batch_age` — на сколько оно старше самой свежей строки того же чтения. `_handle_ee_event`
  для `source="file"` игнорирует `ready`/`open`/`close`/`reset`/`focus_*`/`local_reward` старше
  `stale_event_age=2.5 с` (кроме `relic_uid`): пачка `ready + close` из позднего флаша не
  запускает и не убивает сессию. На `open` (state `screen_open`) взводится `_open_watchdog`
  (1.0 с): если `Got rewards` не пришёл (DBWIN теряет строки), синтезируется `ready` → OCR;
  `_watchdog_mode` в `_handle_ocr_done` показывает HUD только при ≥1 `ok`-карточке (экраны без
  наград остаются без плашек). `ready`/`close`/`reset` снимают таймер. Выбор лучшей попытки —
  `app.ocr_attempt_rank()` (авто-детект → совпадение UI scale с EE.cfg → доля ok → confidence →
  номер попытки → ok/score): fallback-4 не побеждает найденную раскладку (баг 14:45: 4 плашки на
  2 предмета).
- `_handle_ocr_done`: `marks_for_item` + кэш-цена → `_cards` → `HudOverlay.set_cards(cards,
  layout=last_layout)` → фоновые `MarketClient.get_quote` на карточку (`_quote_ready` →
  `_sync_overlay`). `_handle_ocr_failed` → 4 карточки `unknown`, layout=None.
- `close` → `_on_close`: session++, очистка `_cards/_last_layout`, `overlay.clear()`;
  `on_hide` → `overlay.hide_overlay()`.

**Демо** (`run_demo`): тот же recognizer по встроенному скриншоту (`assets/fixtures/
reward_user_0324.png`) → те же marks/цены → HUD на 15 с; `_last_layout` тоже передаётся.

**Запуск AlecaFrame (0.8.1):** `HavvFrameApp.launch_alecaframe() -> bool` — `os.startfile` по
ярлыку меню «Пуск» (`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Overwolf\AlecaFrame.lnk`),
иначе `OverwolfLauncher.exe` в `ProgramFiles(x86)` / `ProgramFiles` / `LOCALAPPDATA`; `True`,
если запуск инициирован, иначе/не Windows → `False`. Используется шагом 02 `WelcomeDialog`.

**Самопроверка** (`core/selfcheck.py`): `run_selfcheck(app=None, **overrides)` → список
`{id,title,ok,level,detail,hint}`: `catalog`, `data_dir`, `screen`, `ocr`, `game_path`, `ee_log`,
`dbwin`, `alecaframe`, `market`. В приложении — worker-поток, сигнал `selfcheck_done`.

## 5. Ключевые контракты и API

**Модели** (`core/models.py`): `PriceQuote`, `ItemMarks`, `RewardCard` (index 0..3, raw_text,
item_id, slug, ru_name, status `ok|ambiguous|unknown`, score, margin, quote, marks,
is_local_player, candidates), `InventorySnapshot`. 0.8.3: `ARCANE_NEED = (1, 3, 6, 10, 15,
21)` / `arcane_need(r)`; `PriceQuote` + `arcane, max_rank, rank0_unit, max_unit,
arcane_slices`, `arcane_unit(rank)` (maxed → `max_unit`; r0 → `rank0_unit`; r=1..max−1 →
`rank0_unit × need[r]`; fallback max→`rank0×need[max]`, r0→`max×need[r]/need[max]`) и
`arcane_estimated(rank)`.

**Пути** (`core/paths.py`): `app_data_dir()` → `%LOCALAPPDATA%\HavvFrame` (override
`HAVVFRAME_DATA_DIR`), `database_path()`, `assets_dir()` (работает в PyInstaller `_MEIPASS`),
`ee_log_path()`, `ee_cfg_path()` (`…\Warframe\EE.cfg`), `alecaframe_data_path()`,
`fixtures_dir()`.

**Конфиг** (`core/config.py`): `AppConfig` — `crossplay=False`, `overlay_enabled=True`,
`launch_mode="direct"`, `inventory_source="auto"`, `market_ttl_seconds=45`, `game_dir=""` (пусто =
автопоиск), `ee_log_path=""`, **`hud_offset_x=0`, `hud_offset_y=0`** (±1000, эталонные px
2560×1440, `clamp_hud_offset`). `load_config()` толерантен к старым/битым файлам; `save_config()`.

**Экран / раскладка** (`vision/screen.py`): `ScreenLayout.for_size(width, height, *, ui_scale=None,
plate_height=132, card_count=None, ui_scale_info=None)`.
- 16:9 (1280×720…3840×2160): координаты масштабируются от эталона 2560×1440 (x·W/2560, y·H/1440).
- 16:10 и 21:9: центр-якорная модель `s = min(W/2560, H/1440) * ui_scale` (как WFInfo
  `ScreenScaling`); 5:4/4:3/32:9 → `supported=False` → «?».
- `ui_scale`: `vision/ui_scale.py` читает `Flash.FlashDrawScale` из `EE.cfg` (0.50–1.25, шаг 5%;
  env `HAVVFRAME_UI_SCALE` — override); отсутствие ключа = 1.0. Кэш по mtime.
- `card_count` 1–4: 4 — измеренная сетка; 2/3 — средние слоты 4-слотовой сетки; 1 — по центру.
- `vision/layout_detect.py` — консервативный шаблонный фит по яркому тексту (recall/centroid/
  масса слотов; приоритет N=4; fallback 4; перебор 5%-масштабов при несовпадении конфига) **и**
  геометрия по оранжевой линии-подчёркиванию под карточками (`_detect_by_underline`, 0.1.4):
  ширина линии 312/634/956/1277 px для N=1..4 при 2560×1440/100% (центр-якорь; для 16:10/21:9 —
  с полями) — проверяется первой, т.к. у модов-карточек нет текста; текст — запасной путь
  (при наведении линия заменяется рамкой-подсветкой). Fallback-guard в `app._handle_ocr_done`:
  `auto_detected=False` и ok<2 → HUD скрыт (не показывать заведомо неверные 4 плашки); если
  раскладка auto-детектирована, HUD показывается даже при 0 `ok` — N плашек «?» (моды без
  подписей, `local_reward` потерян).
  **0.1.5:** underline — только запасной путь (если текстовый фит ничего не нашёл); маска линии =
  оранжевая ИЛИ яркостный контраст (серые линии «в наличии»), фит по колонкам (coverage/recall),
  только на настроенном UI scale. (0.1.4 пробовал underline первым → на 1080p 3-card кадре
  оранжевая средняя линия дала n=1 при верном текстовом n=3.)
  **0.1.6:** настроенный UI scale — «чемпион» с допуском 0.035 (на 125% UI фит 0.95 давал conf
  0.963 против 0.939 у 1.0, но центры текста совпадают с 1.0); спасение неверного EE.cfg — прежнее
  правило 0.01 между не-настроенными масштабами. Фокус: `HudOverlay.show_overlay()` сбрасывает
  `_focus_ok=True` до проверки карточек, `app._on_show` всегда его зовёт — иначе alt-tab на
  прошлом экране оставлял `_focus_ok=False` и HUD следующего экрана не показывался (15:33).
- `vision/capture.py` — debug-захват при `HAVVFRAME_CAPTURE_DIR`: `full.png`, кропы,
  `info.json`, `diag.json`, `cards.json`, `latest.txt/json`.
- **OCR-движки (0.2.0):** `WindowsOcr` (WinRT, ru-RU) — основной; `TesseractOcr` (встроенный
  Tesseract 5 + `rus.traineddata`, `_internal/tesseract/`, в git не входит) — запасной, когда
  Windows OCR ru-RU недоступен (модифицированная Windows). Выбор — `vision.ocr.create_ocr()`
  (`HAVVFRAME_OCR_ENGINE=tesseract|windows` для форса), тот же API `recognize(image, variant)`.
  Для Tesseract `_recognize_card` пробует все варианты препроцессинга (не останавливается на
  первом `ok`) и берёт лучший; `selfcheck.check_ocr` учитывает фоллбэк (✓ с пояснением).
- **Повторные сканирования + слияние (0.2.2):** `app.merge_cards()` / `card_quality()` — по-колоночное
  слияние попыток (`ok > ambiguous > unknown`, затем score/margin; `ok` не понижается, старый объект
  карточки с quote/пометками сохраняется; другой N — не слияние). После быстрых попыток (3 × 0.5 с)
  worker продолжает **watch-цикл** (`ocr_watch_attempts=6`, `ocr_watch_interval=1.0`): пока state
  READY и есть не-`ok` карточка — новый capture+recognize раз в секунду, `_ocr_done` эмитится
  только при улучшении. Стоп: все ok / close / не READY / лимит.
- **Индикатор «идёт подсчёт» (0.2.3):** `HudOverlay.show_loading()` (вызывается в
  `app._on_screen_ready` до OCR) + `paint_loading()`: центрированная пилюля в области плашек
  «HavvFrame · идёт подсчёт» с анимированными точками (QTimer 350 мс). `_sync_visibility`:
  `want = active and focus_ok and (cards or loading)`; `set_cards()`/`clear()` снимают `_loading`.
  `show_overlay()` после alt-tab возвращает пилюлю, пока карточек ещё нет.
- **й→и допуск (0.2.4):** Tesseract читает «Прайм» как «Праим» (91.05 → ambiguous). В
  `core/matching.py::_index_item` и `vision/fallback.py` к exact-алиасам добавляются свёрнутые
  ключи (`_fold_й`); fuzzy-путь и бенчмарк не меняются. Плюс `_apply_local`: если лог совпал с
  лучшим кандидатом OCR, но OCR `ambiguous` → карточка становится `ok` (`diag["local_confirmed"]`).

**Распознаватель** (`vision/reward_parser.py`): `RewardRecognizer.recognize(image=None, pool=None,
local_item=None, *, ui_scale=None, card_count=None, capture=True) -> list[RewardCard]`; после
вызова доступны `last_run` (диагностика) и `last_layout` (`ScreenLayout`). 4 колонки/пул/пороги
92/5, ретраи `mask3`/`x3`, при сомнении `status="ambiguous"` → «?».

**HUD** (`overlay/hud.py`): `HudOverlay(catalog=…, foreground_watch=True, offset_x=0, offset_y=0,
ui_scale=None)`; `set_cards(cards, layout=_UNSET)` (явный `layout` = `recognizer.last_layout`),
`set_offset(x, y)`, `set_layout(layout)`, `set_ui_scale(scale)`, `show_overlay/hide_overlay/clear`,
`update_card`, `set_caption`, `is_visible`, `exstyle`. Окно: topmost/no-activate/layered/transparent/
toolwindow, `WS_EX_TRANSPARENT` (click-through), фокус не крадётся; плашки — под колонками
(`layout.plates`), подпись «HavvFrame · цены Warframe.Market · типичная online», бейдж «ВЫ»;
скрытие при `focus_lost`/alt-tab; `offset` в reference-px масштабируется.
С 0.8.1 плашки и загрузка (`paint_loading`) — в стиле 0.8.0: холодный графит
`rgba(10,14,20,238)`, 1 px `GOLD_DIM` + 2 px `GOLD`-бар, radius 0, Fira Sans / Exo 2,
квадратные marks/бейджи; `hud_states.png`/`hud_loading.png` — стенд состояний.

**Рынок** (`market/client.py`): `MarketClient(db, catalog, crossplay=False, ttl=45, rate_limit_rps=3.0)`;
`get_quote`, `cached_quote`, `prefetch`, `set_crossplay`, `close`. `GET
https://api.warframe.market/v2/orders/item/{slug}/top` (`Language: ru`, `Platform: pc`,
`Crossplay`); `data.sell[0]` — дешёвый онлайн-sell; `perTrade`; кэш 45 с; лимитер ≤3 rps;
stale-fallback.

**Ордера WFM** (`market/account.py` + `app.py`): `market_sell`, `market_update_order`,
`market_delete_order`, `refresh_my_orders`; с 0.8.2 — `market_hide_all_orders(ids)` /
`market_cancel_all_orders(ids)` → `_market_bulk_orders(action, ids)`: фоновый воркер, пауза
0.35 с между запросами, `batch_progress(i, total, order_id)`, итог `orders_bulk_done({...})` +
notice/error + `refresh_my_orders()`. `cancel_all` кладёт id в `_wf_delete_pending`, успешные —
в `_wf_order_removed` (404 `already_gone` — не наше снятие), поэтому LedgerX не считает это
продажей. Страница `ui/pages_market.py` — поиск RU/EN (`_norm_search`/`_search_matches`:
`ru_name` + `en_name` + `slug` + `item_id`, все слова AND, casefold, ё→е, пунктуация→пробел),
сортировка `_ORDER_SORTS` (`wf` / `price_asc` / `price_desc` / `oldest` / `newest`; по
`createdAt`, fallback — порядок списка). Массовые «Скрыть всё» / «Отменить всё» (MF1) идут по
ПОКАЗАННЫМ (`_bulk_targets`: hide — видимые среди показанных, cancel — все показанные), кнопки
disabled при пустом выборе, confirm адаптивный («Точно скрыть все N?» / «Точно отменить N
показанных?», `_bulk_armed`, авто-сброс 4 с, `_bulk_busy`), tooltip — область и необратимость
cancel. Пустые состояния (MF2): «Ничего не найдено по запросу «…»» / «В этом фильтре
совпадений нет» + «Искать во всех» / «В ЭТОМ ФИЛЬТРЕ ОРДЕРОВ НЕТ» + «Показать все»; сводка
при поиске/фильтре — только «найдено во всех: N · показано: M» / «найдено: N» / «показано:
M» (MF3: база «ордеров на продажу: N · видимых: … · скрытых: …» — только без них, полный
разбор в tooltip; 1000×660 / 1130×780 без обрезки); без аккаунта — «МОДУЛЬ АККАУНТА
НЕДОСТУПЕН».

**Мистификаторы (0.8.3)** (`market/client.py`, `ui/data.py`): `get_quote(item, force=False,
*, ranks=None)`; для аркан (`game_ref` содержит `CosmeticEnhancers`, `category != 'mod'`)
запрашивает срезы `GET /v2/orders/item/{slug}/top?rank=0` и/или `?rank=max_rank`
(`max_rank` из каталога, `None`→5; 5 — 157 обычных, 3 — 26 Exodia/Pax/Residual/Virtuos);
`400` на срезе — не ошибка (пустой срез); unit = `platinum / perTrade` (дробные 7,5/22,5/
112,5); `raw_json["arcane"]` = `{max_rank, slices, sell0, sell_max, errors}`; `arcane_slices`
— полнота срезов (старые кэши 0.8.2 перезапрашиваются); prefetch с `ranks` (49×r0 + 7×max =
56 запросов на живой БД, ~19 с); не-арканы — прежний один `/top`. `ui/data.py::arcane_cells`
разворачивает агрегат в ячейки (предмет, ранг): `key="id:rank"`, `count` = копии ранга,
`is_maxed`, `total_count`, `all_ranks`. `account.create_sell_order(per_trade=…)` шлёт
`perTrade` при явном значении (вкл. 1) и валидирует делимость; `app.market_batch_sell`
пропускает `key`, `rank`, `per_trade` (payload: `itemId, type, platinum, quantity, visible,
rank, perTrade: 1`; `key` — только для UI).

**Single-instance** (`single_instance.py`): канал `HavvFrame-<sha1(username)[:10]>` (override
`HAVVFRAME_INSTANCE_NAME`); `acquire()`, `bind_window(window)` (запрос `show` до привязки
запоминается), `close()`, сигнал `show_requested`.

**Лаунчер** (`launcher.py`): `find_warframe()`, `launch_warframe(...)`; `game_dir` принимает папку
Warframe / `steamapps\common` / путь к `Warframe.x64.exe`; `WarframeAlreadyRunningError`,
`SteamNotRunningError`; proxy/CA-переменные из дочернего окружения вычищаются.

## 6. Правила и ограничения

- Только чтение: не менять трафик, не читать/не писать память игры, никакой автоматизации ввода.
- **PII:** инвентарь, accountId, session-id — не логировать; логи — в
  `%LOCALAPPDATA%\HavvFrame\logs\`. Захваты (`full.png`) содержат ники игроков — не публиковать.
- Проверенный эталон: RU, 2560×1440, UI 100%, borderless, 4 и 2 игрока. Остальные разрешения/UI
  scale/3 игрока/1-карточный экран — по модели WFInfo (best-effort, калибруются живыми кадрами; при
  неуверенности «?», а не неверная цена). В соло экрана выбора наград нет — награда сразу приходит
  в инвентарь (событий `open`/`ready` в EE.log нет, HUD не появляется). EN-клиент не поддерживается.
  Requiem-разрывы на Kuva Fortress — баг игры (экрана наград нет). Каталог зашит в сборку
  (2026-12-20), автообновления нет.
- DBWIN — один слушатель: при другом debug-слушателе (WFInfo/DebugView) остаётся файловый
  `EE.log` с задержкой флаша (до 15 с). Запускать один экземпляр HavvFrame (single-instance есть).

## 7. UI (0.3.0): пользовательское окно + админ-панель

- `ui/main_window.py` — новое окно `MainWindow`: сайдбар (чип профиля, навигация, «Запустить
  Warframe», Настройки/О программе), `QStackedWidget` со страницами, fade-переход 160 мс,
  профиль-поповер (`ProfilePopup`), Ctrl+Shift+A → `open_admin_panel()`.
- `ui/pages_inventory.py` — «Инвентарь»: вкладки Прайм хлам / Моды / Мистификаторы / Предметы,
  поиск, сортировка по количеству/цене/названию; цены из `MarketClient.cached_quote()` + prefetch.
  С 0.8.3 вкладка «Мистификаторы» — ячейки (предмет, ранг): бейджи «МАКС. · N УР.» / «N УР.» /
  «0 УР.», ×N = копии ячейки; оценки с «≈»; сортировки «По количеству» (ячейки предмета
  рядом, maxed первой), «По цене» (сначала maxed-группа, затем немакс), «По уровню прокачки»,
  «По названию»; выбор по ключам (обе ячейки), рейл «2 ПОЗИЦИИ · 5 ШТ.» и «≈ ВСЕГО» по
  half-up цене (7,5→8; `_sell_unit`); компактный список при viewport <560, 1130×821 large —
  3 колонки. `batch_sell_dialog.py` — kicker «Мистификаторы», строки по `key`, qty = копии
  ячейки, «уже на продаже» по `(item_id, rank)`, оценки «≈ 30 (оценка)», half-up «7,5 → 8 при
  продаже», F1 (без цены — disabled/не в payload); `sell_dialog.py` — `order=` для нужного
  ранга, «(оценка)» в note/subtitle/summary/подписи, PATCH без `rank`/`perTrade`.
- `ui/pages_relics.py` — «Реликвии»: по умолчанию **«Мои реликвии»** и вид **«Средний»** (0.8.1;
  «Все реликвии» рядом, выбор живёт в сессии); эры (Акси/Нео/Мезо/Лит/Реквием/Вангард),
  сортировки По умолчанию/Золото/Серебро/Бронза/Среднее (цены наград из кэша Market); пустые
  «Мои реликвии» → «ПОКАЗАТЬ ВСЕ РЕЛИКВИИ». С 0.8.2 плитка показывает цену по активной
  сортировке: gold/silver/bronze → «ЗОЛОТО 99 ◈» + «СРЕДНЕЕ ≈ 27,4», avg → «СРЕДНЕЕ ≈ Y»,
  default/фарм → «≈ Y»; в списке активная колонка подсвечена (цвет + 2-px underline);
  tooltip сортировки/«?» — динамические. Полировка: подписи блока цен 11 px, иконка платины
  у обеих строк, тулбар не прыгает (слот направления 94 px; поиск 304 px на 1200 / 104 px
  на 1000).
- `ui/welcome_dialog.py` — приветствие (0.7.0; 0.8.1 — frameless): три шага без закрытия окна
  (готовность → проверка AlecaFrame → запуск Warframe), бейдж «ГОТОВО», единственная primary
  «НАЧАТЬ»; Esc/Alt+F4 → `reject()`, `welcome_seen` — только по `accepted`. Шаг 02:
  `inventory_health()`, `launch_alecaframe()`, `set_inventory_mode("ledgerx")`.
- `ui/pages_misc.py` — «Настройки» (перенесены настройки/сервисные кнопки), «О программе»
  (версия, честный текст об обновлениях), `ProfilePopup`. С 0.8.2 шапка, табы и футер — вне
  скролла: прокручивается только тело вкладки (`_body_scroll`), `set_tab` сбрасывает offset
  в 0, `#tab` — fixed 35 px в контейнере `#settingsTabBar`. Журнал/«Расхождения»:
  `_resolve_item_name` → каталог → реликвия → чертёж-продукт → `_humanize_game_ref`
  (`_RESOURCE_NAMES_RU` ~40 ресурсов/валют + CamelCase → «Coda Pathocyst», «Аватар: …»);
  «Неизвестный предмет» — только для нечитаемых кодов.
- `ui/theme.py` — «Warframe UI» (0.8.0): холодный графит + сдержанное золото, токены, `QSS` /
  `DIALOG_QSS` / `ADMIN_QSS`, `load_fonts()` (Fira Sans / Exo 2 / Forum, Golos Text — fallback),
  `tabular_font()`; `ui/chrome.py` — `kicker()`, `GoldRule` (линия + ромб), `ChamferPanel`
  (срез 8 px); `ui/icons.py` — монограмма «H», line-иконки, `make_watermark_pixmap`;
  `ui/data.py` — чтение инвентаря/реликвий из локальной БД, ник из EE.log, `player_level` из
  AlecaFrame.
- `ui/admin_window.py` — прежнее окно `AdminWindow` (0.1.x–0.2.x) как админ-панель для разработки.
- `ui/widgets.py` — `UserChip` (аватар+ник+MR+кредиты), `SizeSelector` (вид: маленький/средний/большой; `AppConfig.item_view_size`),
  `PriceBadges` / `price_headers` / `price_legend` — цветные бейджи цен реликвий
  (золото/серебро/бронза/≈ среднее). Страницы: 1 / 2 / 3 колонки (лимиты 250/160/96), иконки
  30/46/64 px.
- `ui/avatar.py` — `AvatarLoader`: глиф-аватар из официального DE Public Export в
  `%LOCALAPPDATA%\HavvFrame\avatar\` (index.json + PNG; fallback WFCD); `assets/ui/currency/` —
  4 иконки валют (иконки из WARFRAME Wiki, © DE). `InventorySnapshot.mastery_xp` (оценка опыта
  мастерства) и `avatar_id`.
- `ui/item_icons.py` — `ItemIconCache`: ленивые иконки Warframe.Market (128px thumb) в
  `%LOCALAPPDATA%\HavvFrame\icons\` (память+диск, воркер, общий лимитер 3 req/s, ключ
  `hash:thumb`), placeholder «◇»; иконки не входят в сборку (арт © Digital Extremes).
  `RelicsPage` не префетчит цены наград, пока не видима или выбран сорт «По умолчанию»
  на «Все реликвии» (иначе 300 предметов ≈100 с занимали очередь).

## 8. Тесты

`tests/core` — каталог/матчер/нормализатор/пометки/сервис/AlecaFrame (на обезличенных
фикстурах); `tests/vision` — EE.log, DBWIN, state machine, OCR/матчинг, раскладки 1080p/4K/16:10/
21:9/UI scale/1–4 карточки, capture, HUD; `tests/market` — Market-клиент (мок HTTP) + opt-in live;
`tests/app` — конфиг, single-instance, selfcheck, UI smoke, лаунчер, layout propagation.
Итог v0.8.3 (локально, с research-фикстурами и Tesseract): **795 passed, 1 skipped**
(collected 796); HUD vision — **174 passed**; чистый клон без `research/` и `assets/tesseract`
— см. `docs/ACCEPTANCE.md` §64 (live-тесты и Tesseract-тесты пропускаются; перепроверено перед
релизом).
CI: `.github/workflows/ci.yml`
(core+market — обязательные; vision+app — advisory: ru-RU OCR не гарантирован на windows-latest).
