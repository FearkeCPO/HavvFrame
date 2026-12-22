<h1 align="center">HavvFrame</h1>

<p align="center"><em>Ваш помощник в Warframe: платина, инвентарь и подсказки по наградам.</em></p>

<p align="center">
  <a href="https://github.com/FearkeCPO/HavvFrame/releases/tag/v0.9.0-beta.1"><img src="https://img.shields.io/badge/%D0%B2%D0%B5%D1%80%D1%81%D0%B8%D1%8F-0.9.0--beta.1-c9b57e?labelColor=0a0e14&amp;style=flat-square" alt="Версия 0.9.0-beta.1"></a>
  <img src="https://img.shields.io/badge/Windows-11%20x64-c9b57e?labelColor=0a0e14&amp;style=flat-square" alt="Windows 11 x64">
  <a href="LICENSE"><img src="https://img.shields.io/badge/%D0%BB%D0%B8%D1%86%D0%B5%D0%BD%D0%B7%D0%B8%D1%8F-MIT-c9b57e?labelColor=0a0e14&amp;style=flat-square" alt="Лицензия MIT"></a>
</p>

<p align="center">
  <a href="#скачать">Скачать</a> · <a href="#что-умеет">Что умеет</a> · <a href="#безопасность-и-соответствие-правилам-digital-extremes">Безопасность</a> · <a href="#разработка">Разработка</a>
</p>

<p align="center">
  <img src="docs/screenshots/readme_hud.png" width="960" alt="Демо-HUD HavvFrame на экране наград Warframe: четыре награды с ценами Warframe.Market, дукатами и пометками инвентаря">
</p>

<p align="center"><sub>Подсказки по наградам: цены Warframe.Market, дукаты и пометки инвентаря. Демо-HUD, цены условные.</sub></p>

**HavvFrame — ваш помощник в Warframe**: помогает считать платину, следит за инвентарём с помощью скриншотов и подсказывает, что стоит продать. Вместо ручных таблиц — цены, награды и продажи в одном спокойном интерфейсе.

**HavvFrame использует безопасные методы работы и создан в соответствии с правилами Digital Extremes для сторонних приложений**; как и любое стороннее ПО, используется на ваш риск. Подробнее — [о безопасности](#безопасность-и-соответствие-правилам-digital-extremes).

## Что умеет

- **HUD наград** — цены Warframe.Market, дукаты и пометки инвентаря прямо на экране наград.
- **Продажа из инвентаря и ордера WFM** — выберите предметы и количество, посмотрите итог и создайте, измените, скройте или отмените ордера.
- **Реликвии** — «Мои» и «Все реликвии», фильтры по эрам, поиск, сортировки и цены наград.
- **Платина** — доходы и расходы, цели, график за 14 дней, баланс и сверка с инвентарём.

## Как это выглядит

### Продажа из инвентаря

<p align="center">
  <img src="docs/screenshots/readme_sell_inventory.png" width="920" alt="Инвентарь HavvFrame: выбраны предметы для продажи, показаны итог и кнопка «ПРОДАТЬ»">
</p>

<p align="center">
  <img src="docs/screenshots/readme_sell_dialog.png" width="600" alt="Диалог HavvFrame «Продать выбранное»: количество, цена и итог продажи">
  <br>
  <sub>Количество, цена и итог — до подтверждения.</sub>
</p>

### Реликвии

<p align="center">
  <img src="docs/screenshots/readme_relics.png" width="920" alt="Реликвии HavvFrame: фильтры по эрам, поиск, сортировка и вид, выбранная реликвия Мезо Y2 и цены её наград">
</p>

### Платина

<p align="center">
  <img src="docs/screenshots/readme_platinum.png" width="920" alt="Статистика «Платина» в HavvFrame: баланс, доходы, график за 14 дней и цели">
</p>

### Warframe.Market

<p align="center">
  <img src="docs/screenshots/readme_market.png" width="920" alt="«Мои ордера» Warframe.Market в HavvFrame: ордера, фильтры по статусу, поиск и действия">
</p>

## Скачать

<p align="center">
  <a href="https://github.com/FearkeCPO/HavvFrame/releases/tag/v0.9.0-beta.1"><b>Скачать бету 0.9.0-beta.1 →</b></a>
</p>

Установщик — `HavvFrame-0.9.0-beta.1-setup.exe`; портативная сборка — `HavvFrame-0.9.0-beta.1-portable.zip` (распакуйте и запустите `HavvFrame.exe`). Нужна **Windows 11 x64**; Python и права администратора не нужны. Контрольные суммы — в [SHA256SUMS.txt](https://github.com/FearkeCPO/HavvFrame/releases/download/v0.9.0-beta.1/SHA256SUMS.txt).

## Безопасность и соответствие правилам Digital Extremes

**HavvFrame не читает память игры, не делает инъекций, не перехватывает трафик, не изменяет файлы игры и не автоматизирует ввод или клики.** Он использует локальный OCR скриншотов, лог `EE.log`, публичный API Warframe.Market, а для пометок инвентаря — локальный кэш AlecaFrame. Такой набор источников соответствует правилам Digital Extremes для сторонних приложений; использование стороннего ПО — на ваш риск. Подробнее — в [docs/SAFETY.md](docs/SAFETY.md).

## Ограничения и статус

- **Платформа** — Windows 11 x64, русский клиент Warframe и режим «Без рамки» (borderless).
- **Сборка** — релиз помечен на GitHub как Pre-release (не Latest), EXE не подписан (возможен SmartScreen), автообновления нет: новые версии ставятся вручную с GitHub Releases.
- **Проверка** — HUD проверен в демо-режиме и vision-тестах, но на живом экране наград ещё не переснимался; установщик не проверялся на чистой Windows 11 VM.
- **Скриншоты** — демонстрационные, с тестовыми данными: свежие кадры показывают текущий интерфейс 0.9.0-beta.1, верхний блок — композит демо-HUD из одного кадра, цены условные.
- **Warframe.Market** — живой POST `perTrade:1` не проверялся, для цен и операций WFM нужен интернет; детали — в [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md).

## Разработка

Нужны Python 3.11 x64 и интернет для установки зависимостей.

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\run_havvframe.cmd
.venv\Scripts\python.exe -m pytest
```

Архитектура — [docs/architecture.md](docs/architecture.md) · релизы — [docs/PUBLISHING.md](docs/PUBLISHING.md) · история изменений — [CHANGELOG.md](CHANGELOG.md) · безопасность — [docs/SAFETY.md](docs/SAFETY.md).

---

<p align="center"><sub>MIT © 2026 HavvFrame contributors · <a href="LICENSE">LICENSE</a> · <a href="CREDITS.md">CREDITS.md</a> · <a href="THIRD_PARTY.md">THIRD_PARTY.md</a> · <a href="CHANGELOG.md">CHANGELOG.md</a></sub></p>
