# HavvFrame — приёмка v0.1.0

> Это исторический отчёт о приёмке **v0.1.0** (2026-12-20). Изменения v0.1.1 и актуальный
> статус — в [CHANGELOG.md](../CHANGELOG.md) и [README.md](../README.md). Локальные пути и ссылки
> на приватные артефакты заменены текстом; публичные скриншоты — в [docs/screenshots](screenshots/).

Дата: 2026-12-20 (MSK). Машина: Windows 11 Pro build 26300, 2560×1440, RU-клиент Warframe
(build 2026.12.18.12.51, Steam), AlecaFrame 3.0.7 установлен. Ограничение: не более 3 субагентов
одновременно (соблюдено: 3 волны разведки → 3 волны разработки).

## 0. Требование и безопасность

- Приложение: запустил перед игрой → само собирает инвентарь, ловит экран наград реликвий по
  `EE.log`, распознаёт названия (Windows OCR), рисует прозрачный HUD с **минимальной текущей
  ценой Warframe.Market**, **дукатами** и **пометками инвентаря**; плашки исчезают при закрытии.
- По требованию пользователя («делай только то, за что античит не накуканит») MITM/перехват
  трафика **исключён**: EULA Warframe запрещает сторонние программы, которые intercept/redirect
  коммуникации. Живой MITM-эксперимент откатан (прокси выкл., CA удалён, системный прокси выкл.,
  WinHTTP Direct, игра перезапущена без proxy-env). Подробно — [SAFETY.md](SAFETY.md).
- В продукте нет: чтения памяти, инъекций, изменения файлов игры, автоматизации ввода, CA/прокси,
  логина с паролем DE. Архивные proxy-модули и тесты вынесены в `research/archive/proxy*`
  и в сборку не входят (`HavvFrame.spec` excludes; `mitmproxy` не в `requirements.txt`).
- Инвентарь — пассивное чтение локального кэша AlecaFrame `lastData.dat` (тот же JSON, что
  отдаёт игра; расшифровка AES-128-CBC, публичный ключ Sainan/alecaframe-inventory-parser).

## 1. Артефакты

| Артефакт | Где |
|---|---|
| Готовая сборка (onedir) | `dist/HavvFrame/HavvFrame.exe` (~190 МБ папка; в git не входит) |
| Портативный zip | `dist/HavvFrame-0.1.0-portable.zip` (артефакт релиза; актуальное имя — `HavvFrame-0.1.1-portable.zip`) |
| Исходники | исходники этого репозитория (`git archive` / GitHub → «Download ZIP») |
| README | `README.md` |
| HUD-композит с живыми ценами | [docs/screenshots/hud_demo.png](screenshots/hud_demo.png) |
| HUD из собранного exe поверх игры | локальный скриншот приёмки (не публикуется) |
| Живой HUD в Warframe до фикса OCR (2/4 неверно) | локальный кадр (не публикуется; описание — §6) |
| Живой HUD в Warframe после фиксов (4/4 верно, DBWIN) | [docs/screenshots/hud_live.png](screenshots/hud_live.png) |
| Self-test HUD (фокус/click-through/отрисовка) | локальный JSON self-test (не публикуется) |
| Отчёты разведки | внутренние отчёты (в публичный репозиторий не входят) |
| Отчёты разработки | внутренние отчёты (в публичный репозиторий не входят) |

## 2. Автотесты и статические проверки

- `pytest` (без архивных proxy-тестов): **342 passed, 1 skipped** (`pytest -p no:cacheprovider`;
  цифры на момент v0.1.0, актуальные — в README/CHANGELOG);
  skipped — opt-in live-тест Market (запускается с `HAVVFRAME_LIVE_MARKET=1`, проверен отдельно).
  - `tests/core` — 203 теста (БД, каталог, матчер, нормализатор, пометки, сервис, AlecaFrame).
  - `tests/vision` — 97 тестов (EE.log watcher, DBWIN, state machine, OCR/матчинг, HUD, демо-стенд).
  - `tests/market` — 42 теста (цены `/top`, perTrade, negative-cache, retry/stale, rate limit, prefetch).
- `python -m compileall -q src tools` — без ошибок.
- Живая проба Market (`HAVVFRAME_LIVE_MARKET=1`): `gyre_prime_systems_blueprint` 2p, `bronco_prime_receiver` 1p,
  `lex_prime_blueprint` 2p — совпало с контрольными пробами разведки; `stale=False`, `error=None`.

## 3. Разведка → эталоны

- **OCR/матчинг**: 3 живых кадра наград + скриншот пользователя → **4/4 top-1** на каждом (12/12),
  score 100 / margin 100 на быстром пути `mask`; 92–326 мс на кадр.
- **EE.log** (живой лог, 3 экрана): `open` → `ready` → `close`; пулы реликвий 21/16/22;
  `local player gets reward` = 1-я карточка (3/3); `^!?`-префикс, alt-tab `WM_ACTIVATEAPP` — учтены.
  Ловушки (`ResourceLoader ProjectionRewardChoice.swf`, ранний `Countdown timer expired`,
  `Relic timer closed`) не триггерят HUD.
- **Инвентарь** (`lastData.dat`): 72 награды в инвентаре, 7 в кузнице, 73 сета собрано, 914 реликвий,
  149 видов; Мезо Y2 = 21 Intact + 1 Radiant = 22 (совпало с `x22` на скриншоте пользователя).
- **HUD self-test** (реальный стол, без ввода): exstyle `0x080800A8` (TRANSPARENT+LAYERED+NOACTIVATE+
  TOOLWINDOW+TOPMOST), фокус не украден, `WindowFromPoint` не попадает в оверлей (click-through),
  ROI-дифф 33.91 (нарисовано), `hide_overlay()` скрывает.

## 4. Интеграционный прогон (без игры): live EE.log → `app.py` → HUD

Локальный replay-скрипт приёмки (offscreen, не входит в репозиторий): 68 реальных событий из
приватного live-лога `EE.log`
подаются в `HavvFrameApp`; state machine → OCR реальным `RewardRecognizer` по соответствующим
фикстурам → Market (живые цены) → marks → `HudOverlay`.

Результат: **3/3 экрана, 4/4 карточки `ok`**, ошибок нет.

| Экран | Пул | Карточки (статус, цена p) | После close |
|---|---|---|---|
| 1 (R1) | 21 | Джайра Прайм: Система 2 · Чертёж: Форма — · Воруна Прайм: Каркас 3 · Клыки Прайм 1 | state=idle, overlay hidden, cards=0 |
| 2 (R2) | 16 | Коринф Прайм: Приёмник 5 · Венато Прайм: Лезвие 8 · Чертёж: Форма — · Брэйтон Прайм 1 | state=idle, overlay hidden, cards=0 |
| 3 (U) | 22 | Джайра Прайм: Система 2 · Бёрстон Прайм 2 · Акбронко Прайм 2 · Джайра Прайм: Система 2 | state=idle, overlay hidden, cards=0 |

«—» у «Чертёж: Форма» — особая награда без Market-листинга (HUD показывает «не продаётся»), это ожидаемо.
Во время ready: `state=ready`, `visible=True`, `overlay_active=True`, `overlay_visible=True`.
Метки инвентаря в HUD: «Уже есть: 2 шт. (чертёж)», «Не хватает для сета: 2 из 4» и т. д.

## 5. Сборка и запуск exe

- `HavvFrame.spec` (PyInstaller 6.22.3, onedir, windowed, icon `assets/havvframe.ico`):
  - в `_internal` упакованы `assets/havvframe_catalog.sqlite` (10.7 МБ), демо-фикстура,
    `winrt` (20 файлов), PySide6, PIL/numpy/rapidfuzz/pycryptodome/requests/mss;
  - **mitmproxy в сборке отсутствует** (0 файлов), `havvframe.proxy` исключён;
  - размер папки 189.8 МБ, `HavvFrame.exe` 9.8 МБ.
- Запуск `HavvFrame.exe --no-window --demo` (frozen): создан `havvframe.sqlite` из ассета,
  логи, инвентарь из `lastData.dat`, OCR сработал, 3 запроса к `api.warframe.market` → 200,
  HUD отрисован поверх игры (локальный скриншот приёмки, не публикуется):
  цены 2 / 2 / 2 / 2 плат., дукаты 15, «Уже есть: 2 шт. (чертёж)», «Не хватает для сета: 2 из 4»,
  подпись «HavvFrame · цены Warframe.Market · мин. online», «ВЫ»-бейдж на карточке игрока.
- `run_havvframe.cmd` (запуск из исходников) — проверен локальным smoke-тестом приёмки
  (инвентарь 72/7/73/914, watcher-ы, статус, окно; offscreen-рендер окна — локально).

## 6. Живой end-to-end прогон в Warframe

Попытка 1 (04:02–04:08 MSK): пользователь зашёл в **Requiem-разрыв** (Kuva Fortress, Dakata,
Exterminate) с **Requiem Eterna Relic** (`T5VoidProjectionImmortalOmniA`). Реликвия открыта
(в логе/кадре — 10/10 реагента), но игра **не показала экран выбора наград**: в `EE.log` нет ни
`Relic rewards initialized`, ни `Got rewards`, ни `ProjectionRewardChoice`; вместо этого игра
посреди миссии несколько раз пишет `EndOfMatch.lua: Initialize / Mission Succeeded` и продолжает
бой. Это известный баг Warframe для Requiem-разрывов на Dakata
(форум: «No Relic Reward on Dakata Requiem Void Fissure»). Приложение при этом вело себя корректно:
ложных HUD-плашек не было, `EndOfMatch` в состоянии IDLE ничего не ломает; в логе приложения
  только старты watcher'ов. Локальные кадры и лог приёмки (не публикуются) подтверждают:
в момент 10/10 реагента экран был игровым (не награды).

Попытка 2 — **Neo-разрыв бездны, Ороkin Defense, 4 игрока** (обычный разрыв, не Requiem):

- **04:13:12** — `Got rewards` (EE.log flush 0.3 с), приложение: `reward screen ready: pool=6 local=True`.
  HUD появился сам: 4 плашки, платина/дукаты/пометки, бейдж «ВЫ», подпись
  «HavvFrame · цены Warframe.Market · мин. online» — локальный кадр «до фикса» (не публикуется).
  **Найден баг OCR-тайминга:** 2 из 4 карточек определены неверно («Юфона Прайм» вместо
  «Дайкю Прайм: Верхнее Плечо» и «Чертёж: Форма») — OCR снимал экран, пока карточки ещё
  анимировались. Повторное распознавание устоявшегося локального кадра → **4/4 верно**.
  Исправлено: задержка **0.6 с** перед снимком + до 3 попыток (берётся лучшая по числу `ok`/score).
- **04:13:27** — `Relic reward screen shut down`; HUD скрылся: локальный кадр
  (экран «Эвакуироваться / Битва») — плашек нет. Это живое
  подтверждение скрытия; в replay-прогоне скрытие подтверждено на 3/3 экранах.

Попытка 3 — та же Defense-миссия, **04:16:31** (волна 10):

- `Got rewards` в **файле** EE.log появился только в 04:16:46 — задержка флаша **15.3 с**;
  экран к этому моменту уже закрылся (04:16:46.67), приложение получило ready на 0.3 с позже
  закрытия и корректно отменило OCR. HUD не успел появиться — слабое место файлового watcher'а.
- Исправлено: добавлен **DBWIN-слушатель `OutputDebugString`** (как у WFInfo) —
  `src/havvframe/game/debug_output.py`; те же строки приходят без задержки флаша файла.
  EE.log-watcher остаётся запасным; дубли отбрасываются по timestamp префикса.
  Также `EndOfMatch.lua: Initialize` в endless/Requiem-миссиях (наблюдался спам каждые ~15 с)
  больше не закрывает HUD и не очищает пул реликвий (`end_of_match` — отдельный kind,
  state machine его игнорирует; закрытие — по `Relic reward screen shut down` /
  `CloseVoidProjectionRewardScreen` / дедлайну 15.8 с).

Попытка 4 — та же Defense-миссия, экран «Эвакуироваться / Битва» с теми же 4 наградами,
**04:20:09**:

- DBWIN доставил `Got rewards` за **0.2 с** (метка строки 2265.611 → лог приложения 04:20:09.836).
- OCR: `attempt 1/3: 4/4 ok, score=394.4`; имена: «Наутилус Прайм: Панцирь»,
  «Сарофанг Прайм: Рукоять», «Клыки Прайм: Рукоять», «Брэйтон Прайм: Ствол».
- **Живой HUD после фиксов** — [docs/screenshots/hud_live.png](screenshots/hud_live.png):
  «Наутилус Прайм: Панцирь» — 5 плат., 15 дукатов, «Не хватает для сета: 4 из 4»;
  «Сарофанг Прайм: Рукоять» — 2 плат., 15 дукатов, «Не хватает для сета: 2 из 3»;
  «Клыки Прайм: Рукоять» — 2 плат., 15 дукатов, «Не хватает для сета: 3 из 3»;
  «Брэйтон Прайм: Ствол» — 1 плат., 15 дукатов, «Уже есть: 1 шт.», «Освоено (ранг 30/30)».
  Все 4 карточки верные, цены — самый дешёвый онлайн-sell Warframe.Market на момент прогона.
- `Relic reward screen shut down` в 04:20:24.6 (2280.613); к 04:20:51 (alt-tab в браузер)
  HUD отсутствует. Замечание: на кадре 04:20:25 (через ~0.4 с после close) плашки ещё были
  видны на переходном экране — в этот момент параллельно работал второй DBWIN-слушатель
  (snapshot watcher, остановлен), перехвативший часть debug-сообщений; в продукте DBWIN
  слушает только HavvFrame (snapshot-хелпер для приёмки после этого остановлен).

Итого живой прогон: **HUD появляется и показывает верные названия/цены/дукаты/пометки**
(attempt 4), **скрывается после закрытия** (attempt 2, кадр 04:13:37). Ограничение: при
сильной задержке флаша EE.log срабатывает DBWIN; если DBWIN недоступен (например, уже занят
другим debug-слушателем) — остаётся файловый watcher с возможной задержкой (см. attempt 3).

## 7. Ограничения / что не проверено

- Только RU-клиент, 2560×1440, UI 100%, borderless, 4 игрока. Соло/2–3 игрока, 1080p/4K/21:9,
  UI scale ≠ 100%, Requiem/Steel Path как отдельные ветки — не проверялись (при не-16:9 → «?»).
- Задержка флаша `EE.log` (0.9–4.6 с; худший 11 с) — HUD может появиться позже; страховка 15.8 с.
- Hover-tooltip / панель AlecaFrame могут перекрывать часть плашек.
- Формат AlecaFrame `lastData.dat` может измениться (тогда «Импорт JSON…» / ручной импорт).
- Цены — самый дешёвый онлайн-sell на момент запроса, кэш 45 с, лимит Market ≤3 rps; при ошибках —
  «уточняется…»/«?»/stale с «кэш».
- Любое стороннее ПО в Warframe — «use at your own risk» (DE). HavvFrame не трогает память/трафик/
  файлы игры и не автоматизирует ввод.

## 8. Воспроизведение приёмки

```powershell
cd HavvFrame
.venv\Scripts\python.exe -m pytest -p no:cacheprovider                    # 342 passed, 1 skipped (v0.1.0)
.venv\Scripts\python.exe tools\demo_hud.py --image u --seconds 0 --screenshot docs\screenshots\hud_demo.png
.venv\Scripts\python.exe tools\demo_hud.py --no-network --selftest --selftest-json hud_selftest.local.json
# replay-скрипт приёмки — локальный, в репозиторий не входит
dist\HavvFrame\HavvFrame.exe --no-window --demo    # демо поверх рабочего стола; выход — трей → Выход
```
