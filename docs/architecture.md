# HavvFrame — архитектура и контракты (v0.1)

> **Публичный репозиторий:** внутренние артефакты `research/`, `docs/research/`, `docs/dev/`,
> `live/` и `tests/_tmp/` в него не входят (там приватные данные разведки/разработки). Ссылки на
> них ниже — исторические, для разработчиков с доступом к локальному архиву. Публичные
> документы: `README.md`, `docs/SAFETY.md`, `docs/ACCEPTANCE.md`, `docs/PUBLISHING.md`,
> `CHANGELOG.md`, `CREDITS.md`, `THIRD_PARTY.md`.

Статус: волна 2 (разработка). Разведка завершена: `docs/research/inventory-capture.md`,
`docs/research/relic-ocr-overlay.md`, `docs/research/market-data.md`.

> ⚠️ **ВАЖНО (2026-12-20, после требования пользователя «только то, за что не накажет античит»):
> MITM-прокси / перехват HTTPS-трафика ИСКЛЮЧЁН из продукта.** EULA Warframe прямо запрещает
> сторонние программы, которые intercept/redirect коммуникации. См. `docs/SAFETY.md`.
> Инвентарь теперь берём из локального кэша AlecaFrame (`lastData.dat`, пассивное чтение) —
> это основной источник; архивные прокси-модули перенесены в `research/archive/proxy/` и в
> продукт не входят. Безопасный запуск игры — обычный (без proxy env/CA). Всё остальное (EE.log,
> OCR, HUD, Market) — в силе.

## 1. Что делаем

**HavvFrame** — десктопное приложение Windows, которое пользователь запускает перед Warframe.
Оно работает в фоне и само:

1. **Собирает инвентарь** (приоритет №1): пассивно читает локальный кэш AlecaFrame
   `%LOCALAPPDATA%\AlecaFrame\lastData.dat` (AES-128-CBC, тот же JSON ~600 КБ, что отдаёт игра;
   проверено). MITM-прокси исключён по EULA (`docs/SAFETY.md`). Дополнительно — импорт JSON вручную.
2. **Ловит экран наград реликвий** по `EE.log` (`Got rewards` и др.), делает скриншот 4 колонок,
   распознаёт названия (Windows OCR ru-RU + маска яркости ×2), матчит на каталог (fuzzy).
3. **Рисует прозрачный click-through HUD** поверх borderless-игры: под каждой наградой —
   минимальная текущая цена Warframe.Market (платина), дукаты и пометки инвентаря
   («Уже есть: N шт.», «В кузнице», «Не хватает для сета: …», «Освоено»). Плашки исчезают
   при закрытии экрана / alt-tab / таймауте.

Вводные пользователя: RU-клиент, 2560×1440, без рамки; цена — **самая дешёвая на данный момент**
на warframe.market; на выходе `.exe` + исходники + README с прицелом на раздачу другим.
Ограничение: не более 3 субагентов одновременно; оркестратор — `lead`.

## 2. Стек (решение по итогам разведки)

- Python 3.11 (`C:\Python311\python.exe`), виртуальное окружение проекта — `.venv\` в корне.
- PySide6 6.12.1 (UI/трей/прозрачный HUD), SQLite (каталог + инвентарь + кэш цен),
  Windows OCR (WinRT `Windows.Media.Ocr`, ru-RU), rapidfuzz, pillow/numpy/mss, requests,
  pycryptodome. **mitmproxy не используется** (остался в recon-артефактах).
- Сборка: PyInstaller (один exe/папка) + README. C#/Titanium не выбираем: нужен .NET 10 SDK,
  а весь остальной стек уже проверен на Python.

## 3. Структура репозитория

```
assets/
  havvframe_catalog.sqlite        # каталог (10.7 МБ): items/sets/relics/relic_rewards/recipe_products + runtime-таблицы
  fixtures/                       # локальные фикстуры (PII! в релиз не класть): screenshot'ы наград, реальный инвентарь
docs/research/                    # отчёты разведки (read-only)
research/                         # артефакты разведки (read-only)
src/havvframe/
  __init__.py
  __main__.py                     # запуск GUI / --demo / --headless (lead, фаза интеграции)
  app.py                          # оркестратор приложения (lead)
  core/                           # [dev-core] paths, config, models, db, catalog, matching
  inventory/                      # [dev-core] normalizer, marks, service, alecaframe watcher
  game/                           # [dev-hud] ee_log watcher + state machine
  vision/                         # [dev-hud] screen capture, OCR, reward recognizer
  overlay/                        # [dev-hud] PySide6 HUD
  market/                         # [dev-net] Warframe.Market client + cache
  launcher.py                     # [lead] обычный запуск Warframe (без прокси/CA)
  ui/                             # [lead] трей, главное окно, онбординг
tools/demo_hud.py                 # [dev-hud] демо-стенд: скриншот наград -> OCR -> цены -> HUD (без игры)
tests/                            # pytest: tests/core, tests/vision, tests/market
```

## 4. Общие контракты (`src/havvframe/core/models.py`)

Эти dataclass'ы — общий язык между модулями (созданы lead, менять поля только по согласованию):

- `PriceQuote`: `item_id, available, platinum, per_trade, unit_price, seller_status, quantity,
  fetched_at, stale, error`.
- `ItemMarks`: `owned, owned_count, owned_label, in_foundry, foundry_label, set_name, set_have,
  set_total, set_complete, set_label, mastered, mastery_label, summary_lines`.
- `RewardCard`: `index (0..3), raw_text, item_id, slug, ru_name, status
  ("pending"|"ok"|"ambiguous"|"unknown"), score, margin, quote, marks, is_local_player, candidates`.
- `InventorySnapshot`: `last_sync, source, fetched_at, stacks, equipment, mastery, pending,
  upgrades, relic_counts, credits, platinum, ducats, unmapped`.

Пути (`core/paths.py`): `app_data_dir()` → `%LOCALAPPDATA%\HavvFrame` (override `HAVVFRAME_DATA_DIR`),
`database_path()` → `havvframe.sqlite`, `assets_dir()` → `assets/` (работает и в PyInstaller
`sys._MEIPASS`), `ee_log_path()` → `%LOCALAPPDATA%\Warframe\EE.log`,
`alecaframe_data_path()` → `%LOCALAPPDATA%\AlecaFrame\lastData.dat`.

Конфиг (`core/config.py`): `AppConfig` (dataclass) + `load_config()/save_config()`;
поля: `crossplay=False, overlay_enabled=True, launch_mode="direct", inventory_source="auto",
market_ttl_seconds=45, game_dir=""` (пусто = автопоиск), `ee_log_path=""` (пусто = стандартный).

## 5. Модули и API (что от кого ждём)

### 5.1 `core/` + `inventory/` — dev-core

- `core/db.py` — `Database`: обёртка над SQLite (`havvframe.sqlite`); при первом запуске копирует
  `assets/havvframe_catalog.sqlite`; `query/execute/transaction`; WAL; `ensure_catalog()`.
- `core/catalog.py` — `Catalog(db)`:
  - `get_item(item_id)`, `get_item_by_slug(slug)`;
  - `find_item_by_game_ref(ref)` — нормализует `/StoreItems`-путь, basename, предпочитает не-сет;
  - `relic_by_uid(uid)`, `reward_pool(relic_uids=None) -> list[dict]` (объединение дроп-таблиц;
    fallback — все `is_reward=1`, 618 шт.);
  - `all_rewards()`, `set_parts(set_id)`, `recipe_product(blueprint_ref)`;
  - `item_for_product(product_ref)`.
- `core/matching.py` — `RewardMatcher(catalog)` (по `research/data/matcher.py`):
  `match(text, pool=None, accept=None) -> MatchResult` (`item, status, score, margin, candidates`),
  `canonicalize(text)`; пул кандидатов (из реликвий) сужает поиск; пороги по умолчанию 78/60/4,
  для чистых карточек допустимы 92/5 (подберём на живых кадрах).
- `inventory/normalizer.py` — `normalize_payload(obj, source) -> (InventorySnapshot, raw_dict)`:
  принимает сырой JSON или конверт `{"InventoryJson": "...", "MissionRewards": [...]}`; пишет
  `stacks` (MiscItems/Recipes/…), `equipment`, `mastery`, `pending`, `upgrades`, `relic_counts`;
  толерантен к неизвестным полям; PII не логирует.
- `inventory/marks.py` — `compute_marks(item, snapshot, catalog) -> ItemMarks` по правилам
  `docs/research/market-data.md` §6.3 (owned / in_foundry / set progress / mastered).
- `inventory/service.py` — `InventoryService(db, catalog)`: `apply_raw_payload(payload, source)`
  (нормализует, пишет в `inventory_*`, возвращает snapshot), `load_snapshot()`,
  `marks_for_item(item_or_id)`, `summary()`.
- `inventory/alecaframe.py` — `AlecaFrameWatcher(path, on_payload, poll_interval=1.0)`:
  AES-128-CBC/PKCS7 (константы из `research/net/read_alecaframe.py`), поддержка обоих форматов,
  ретраи чтения; `start()/stop()`; `read_alecaframe(path) -> dict` (чистая функция для тестов).
- Тесты `tests/core/`: на `assets/fixtures/inventory_real_snapshot.json`, каталоге, строках OCR
  `research/data/ocr_live_ref_cells.json`/`matcher_benchmark_results.json` (если удобно).

### 5.2 `game/` + `vision/` + `overlay/` — dev-hud

- `game/ee_log.py` — `EELogWatcher(path, on_event, start_at_end=True)` + `EELogEvent(kind, text, uid)`.
  `kind`: `"open" | "ready" | "close" | "relic_uid" | "local_reward" | "focus_lost" | "focus_gained"`.
  Точные маркеры — `docs/research/relic-ocr-overlay.md` §2.2–2.6 (open = `OpenVoidProjectionRewardScreen*`
  / `Relic rewards initialized`; ready = `Got rewards`; close = `Relic reward screen shut down` /
  `CloseVoidProjectionRewardScreen` / `EndOfMatch.lua: Initialize`; `^!?`-префикс; хвост с EOF,
  ротация/truncate; `relic_uid` из `Projections/...`-путей; `local_reward` из `local player gets reward`).
- `vision/screen.py` — захват экрана (`mss`), геометрия 2560×1440 (ref: колонки x=637–949, 958–1270,
  1281–1592, 1601–1914; ROI названий y=540–622; масштабирование от размера экрана).
- `vision/ocr.py` — Windows OCR ru-RU (WinRT) + предобработка (маска `max(R,G,B)>135`, ×2 LANCZOS);
  код-образец: `research/vision/ocr_usershot.py`, `ocr_winrt_test.py`, `ocr_multi.py`.
- `vision/reward_parser.py` — `RewardRecognizer(catalog, matcher)`: `recognize(image=None, pool=None,
  local_item=None) -> list[RewardCard]` (4 карточки; кроп → OCR → склейка строк → матчинг;
  `is_local_player` для карточки 0/совпавшей с `local_reward`).
- `overlay/hud.py` — `HudOverlay` (PySide6, click-through topmost как в `research/vision/hud_poc.py`):
  `set_cards(cards: list[RewardCard])`, `hide_overlay()`, `is_visible`; плашки под колонками
  (y≈730–822, высота под 3 строки: цена-платина + дукаты; пометки инвентаря; имя), скрытие при
  alt-tab; обновление по мере прихода цен/пометок. Пустые/неуверенные — «уточняется…»/«?».
- `tools/demo_hud.py` — демо без игры: берёт `assets/fixtures/reward_user_0324.png`, OCR → matcher →
  market (реальные цены) → HUD на 15 с; `--no-network` для офлайна. Показывает HUD поверх
  рабочего стола (можно с подложкой-скриншотом). Это наш стенд приёмки UI.
- Тесты `tests/vision/`: маркеры EE.log на `research/vision/live/ee-live.log`, OCR на 3 фикстурах
  (`reward_user_0324.png`, `reward_live_R1.jpg`, `reward_live_R2.jpg`) → 4/4 матча.

### 5.3 `market/` — dev-net (прокси-эксперимент — только архив)

- `market/client.py` — `MarketClient(db, catalog, crossplay=False, ttl=45, rate_limit_rps=3.0)`:
  - `get_quote(item: dict, force=False) -> PriceQuote`: `GET https://api.warframe.market/v2/orders/item/{slug}/top`
    (заголовки `Language: ru`, `Platform: pc`, `Crossplay: true|false`, осмысленный `User-Agent`,
    gzip), `data.sell[0]` → cheapest online; `perTrade==1` → `platinum`; иначе unit = platinum/perTrade;
    `sell=[]` → `available=False` (negative-cache); ошибка → stale из кэша/`error`.
  - кэш: память + таблица `price_cache` (`(item_id, platform, crossplay)`-ключ не менять без нужды —
    схема в `research/data/schema.sql`); TTL 30–60 с; single-flight; лимитер ≤3 rps;
  - `prefetch(items)` — фоновая очередь (для 6 наград реликвии); `cached_quote(item_id)`.
- `launcher.py` (lead) — `find_warframe()`, `launch_warframe(mode="direct"|"steam", ...)`:
  обычный запуск игры, из дочернего окружения вычищаются proxy/CA-переменные.
- **MITM-прокси (addon/manager/certificates/system_proxy) исключён из продукта по EULA**
  (см. `docs/SAFETY.md`); архивные файлы — `research/archive/proxy/`, тесты —
  `research/archive/proxy_tests/`. В сборку не входят (`HavvFrame.spec` excludes; `mitmproxy`
  не в `requirements.txt`).
- Тесты `tests/market/` (мок HTTP: `/top` sell[0], perTrade, empty, 429/ошибка→stale).

### 5.4 Интеграция — lead

`src/havvframe/__main__.py`, `app.py`, `launcher.py`, `ui/` (трей, окно статуса: «Запустить
Warframe», «Демо HUD», «Обновить инвентарь», «Импорт JSON…», crossplay), PyInstaller-сборка
(`HavvFrame.spec`, `build.ps1`), README, живой тест.

## 6. Потоки данных

**Инвентарь.** `AlecaFrameWatcher` → `InventoryService.apply_raw_payload(payload, "alecaframe")`
(основной и единственный автоматический источник; MITM исключён). Дополнительно — ручной импорт
JSON-файла через `apply_raw_payload(payload, "import")`. После любого источника:
`RewardCard.marks = InventoryService.marks_for_item(item)`.
При старте: `load_snapshot()` из БД (мгновенно), затем watcher обновляет.

**Экран наград (контроллер в `app.py`).**
`EELogWatcher` события → state machine из отчёта §2.5:
- `open` → `SCREEN_OPEN`; `relic_uid` копим (уникальные, последние 2–8 за миссию);
- `ready` → через 250–350 мс: `RewardRecognizer.recognize(pool=reward_pool(relic_uids), local_item=...)`
  → карточки со статусами `pending` → `HudOverlay.set_cards` (сразу показать имена/«уточняется…»);
  асинхронно (потоки) `MarketClient.get_quote(item, force=True)` для распознанных + prefetch пула;
  `marks_for_item`; по мере готовности — `set_cards` с обновлёнными данными;
- `close` / таймаут 15.8 с / `focus_lost` → `HudOverlay.hide_overlay()` (при возврате фокуса, если
  экран ещё открыт, — показать снова).

**Демо.** `tools/demo_hud.py` + `--demo` в приложении: без EE.log/игры, картинка-фикстура →
тот же `RewardRecognizer` → те же `MarketClient`/marks → `HudOverlay`; плашки держим 15 с.

## 7. Правила и ограничения

- Только чтение: не менять трафик, не читать/не писать память игры, никакой автоматизации ввода.
- **PII:** инвентарь, accountId, URL с параметрами — не логировать и не выводить в отчёты.
  Логи приложения — в `%LOCALAPPDATA%\HavvFrame\logs\`; в тестах не печатать содержимое инвентаря.
- MVP-геометрия: 2560×1440, RU, UI 100%, borderless. Для других разрешений — масштабирование от
  2560×1440 (16:9); иные раскладки — предупреждать/«?».
- Не трогать `docs/research/`, `research/**`, `assets/` (кроме чтения) и чужие каталоги `src/`.
- Все запускают тесты через `.venv\Scripts\python.exe -m pytest` (PYTHONPATH=src уже в
  `pyproject.toml`); пакеты не ставить в `.venv` без согласования с lead.
- Временные файлы/логи тестов — в `%TEMP%` или `tests/_tmp/` (не в `research/`).

## 8. Известные факты для разработки (кратко)

- Каталог: `assets/havvframe_catalog.sqlite` (4009 items, 618 is_reward, 237 sets, 3361 relic-тиров,
  `relic_rewards`, `recipe_products`, `price_cache`, `inventory_*`). См. `research/data/schema.sql`.
- Награды: `items.is_reward=1`; `ducats`; `set_id`; `game_ref`; `ru_name` вида
  «Джайра Прайм: Система (Чертеж)»; в игре — «Чертёж: Джайра Прайм: Система».
- OCR-строки и пороги: `docs/research/relic-ocr-overlay.md` §3; матчер: `research/data/matcher.py`.
- Market: только `/v2/*`; `/v2/orders/item/{slug}/top` → `data.sell[0]`; `Language: ru`,
  `Platform: pc`, `Crossplay`; ≤3 rps; TTL 30–60 с.
- Инвентарь: `Suits/LongGuns/...` (equipment), `MiscItems`/`Recipes`/… (stacks), `PendingRecipes`,
  `Upgrades`+`RawUpgrades`, `XPInfo`, реликвии — по `relics.uid`; см. market-data §6.
- Живой лог/кадры: `research/vision/live/ee-live.log`, `research/vision/refs/`.

## 9. Волна 2 — распределение

| Агент | Задача | Зона записи |
|---|---|---|
| `dev-core` | ядро: db/catalog/matching/inventory/marks/Алека | `src/havvframe/core/`, `src/havvframe/inventory/`, `tests/core/`, `docs/dev/core.md` |
| `dev-hud` | EE.log, OCR, распознавание наград, HUD, демо-стенд | `src/havvframe/game/`, `src/havvframe/vision/`, `src/havvframe/overlay/`, `tools/demo_hud.py`, `tests/vision/`, `docs/dev/hud.md` |
| `dev-net` | **только market-клиент** (цены); `proxy/*` — не развивать и в продукт не включать (MITM исключён) | `src/havvframe/market/`, `tests/market/`, `docs/dev/net.md` |

Каждый: `team_task_get` → `claim` → работа → `complete`; субагентов не создавать; по завершении —
короткий отчёт lead'у (что готово, как запустить, результаты тестов, риски/что не проверено).
Контракт `core/models.py` менять только через lead; при нехватке поля — сообщить.
