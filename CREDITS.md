# Credits & acknowledgements

HavvFrame — независимый некоммерческий проект сообщества. Он не связан с Digital Extremes,
Overwolf/AlecaFrame или Warframe.Market и не одобрен ими. Спасибо людям и проектам, чьи
открытые данные, документация и идеи сделали HavvFrame возможным.

## Идеи, форматы и данные

| Проект / автор | Что дал HavvFrame | Ссылка |
|---|---|---|
| **WFInfo** (WFCD) | Подход «EE.log + OCR + прозрачный HUD»; маркеры экрана наград; подтверждение DE[Aidan], что EE.log-инструменты не банятся; идея DBWIN-слушателя `OutputDebugString`; ориентиры по UI scale | https://github.com/WFCD/WFInfo |
| **Sainan / alecaframe-inventory-parser** | Формат `.dat`-кэша AlecaFrame, публичные AES-128-CBC ключ/IV и разбор `InventoryJson` — без этого не было бы пассивного чтения инвентаря | https://github.com/Sainan/alecaframe-inventory-parser |
| **Warframe.Market** | Публичный API v2 (заказы, минимальная онлайн-цена), RU-названия, slug'и, сеты, дукаты; сама площадка и её сообщество | https://warframe.market · https://docs.warframe.market |
| **WFCD/warframe-items** | `Relics.json`: таблицы наград реликвий и сопоставление `uniqueName` ↔ Market slug | https://github.com/WFCD/warframe-items |
| **calamity-inc/warframe-public-export-plus** | Рецепты, `recipe_products`, особые награды (Forma BP, Exilus, Kuva, Riven Sliver), недостающие реликвии | https://github.com/calamity-inc/warframe-public-export-plus |
| **OpenWF / FrameForge** (WyrmStudios) | Разведка и идеи по источникам инвентаря; в продукте не используются ни память игры, ни приватный API | https://openwf.io · https://github.com/WyrmStudios/FrameForge |
| **AlecaFrame** (Overwolf) | Локальный кэш `lastData.dat` — пассивный источник инвентаря; FAQ проекта про совместимость с политикой DE | https://alecaframe.com · https://docs.alecaframe.com/faq |
| **SpaceNinjaServer** | Модель инвентаря Warframe (эталон для нормализатора и тестовых снимков) | https://github.com/spaceninjaserver/SpaceNinjaServer |
| **Retinue** (ZeeWanderer) | Схемы player/inventory/relic-контекста, полезные для понимания полей | https://github.com/ZeeWanderer/retinue |
| **42bytes-team/wfm-items** | Альтернативный офлайн-справочник Market (проверялся как фолбэк, в сборку не вошёл) | https://github.com/42bytes-team/wfm-items |
| **Digital Extremes / Warframe** | Игра и её контент; EE.log — открытый лог, который пишет сама игра | https://www.warframe.com |

## Сообщество

- Всем, кто тестировал HavvFrame в живых разрывах бездны, присылал кадры и замечания.
- Авторам открытых разборов формата инвентаря Warframe и документации Warframe.Market.

## Инструменты

Python, Qt for Python (PySide6), RapidFuzz, Pillow, NumPy, Requests, PyCryptodome, mss,
Python/WinRT, PyInstaller, pytest, Inno Setup. Полный список с лицензиями — в
[THIRD_PARTY.md](THIRD_PARTY.md).

## Товарные знаки

Warframe и логотипы Digital Extremes являются товарными знаками Digital Extremes. AlecaFrame и
Overwolf — товарные знаки их владельцев. Warframe.Market — собственность его владельцев.
HavvFrame не использует их логотипы и не претендует на связанность с ними.


## Иконки предметов и реликвий

Иконки инвентаря и реликвий в пользовательском интерфейсе (0.3.1) — это игровое искусство
**Digital Extremes** (Warframe), которое отдаётся публичными статическими ассетами
**Warframe.Market** (`https://warframe.market/static/assets/...`). HavvFrame **не включает** их в
репозиторий и в сборку: приложение по мере показа строк скачивает 128px-превью в локальный кэш
пользователя (`%LOCALAPPDATA%\HavvFrame\icons\`) с тем же ограничением 3 запроса/сек, что и цены.
Права на арт принадлежат Digital Extremes; лицензия HavvFrame (MIT) на них не распространяется.
Иконки используются только для узнаваемости предметов в некоммерческом фан-инструменте.


## Иконки валют (Платина, Кредиты, Дукаты, Эндо)

Четыре маленькие иконки валют в профиле (`assets/ui/currency/*.png`, 64×64) взяты из медиа
**WARFRAME Wiki** (файлы `Platinum64.png`, `IconCredits.png`, `OrokinDucats.png`, `Endo64.png`;
wiki.warframe.com). Это оригинальный арт Digital Extremes; лицензия MIT HavvFrame на него не
распространяется, файлы помечены на вики как используемые с разрешения ({{Permission}}).
Используются только для наглядности в некоммерческом фан-инструменте.

## Аватар игрока (глиф Warframe)

Аватар в профиле — глиф, выбранный игроком в Warframe. Он загружается по официальному
**Public Export** Digital Extremes (`content.warframe.com/PublicExport`: `index_en.txt.lzma` →
`ExportManifest.json` → `textureLocation` → PNG) по внутреннему id из данных AlecaFrame
(`ActiveAvatarImageType`) и кэшируется локально в `%LOCALAPPDATA%\HavvFrame\avatar\`.
В репозиторий и сборку картинки аватаров не входят; права — Digital Extremes. Fallback —
WFCD `warframe-items` (`Glyphs.json` → `cdn.warframestat.us`).
