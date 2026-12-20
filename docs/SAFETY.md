# HavvFrame — безопасность и соответствие правилам Warframe

Обновлено: 2026-12-20. Требование пользователя: **делать только то, за что античит не накажет**.

## Запрещено и в продукте не используется

- **MITM / перехват HTTPS-трафика игры**: локальный прокси, подмена CA, системный прокси,
  hosts-подмена, WinDivert/Proxifier и любые «прозрачные» перехваты.
  EULA Warframe (Player Conduct) прямо запрещает: «use, or provide, any unauthorized third-party
  programs that **intercept**, emulate, or redirect any communication between the Services and us
  or that collect information about the Game». Read-only не меняет сути — это перехват.
- **Память игры**: чтение/запись памяти процесса, инъекции, хуки, отладка, reverse engineering
  (memory-scan в духе FrameForge/warframe-api-helper — исключён).
- **Изменение файлов игры**, моды, патчи, изменение трафика, автоматизация ввода/кликов/макросы.
- **Логин в companion API** с паролем DE, хранение паролей/токенов.

## Что используется (низкий риск, есть прецеденты)

- **EE.log** — открытый текстовый лог, который игра пишет сама (`%LOCALAPPDATA%\Warframe\EE.log`),
  только чтение. Так работает WFInfo (DE[Aidan] подтверждал, что WFInfo не банят).
- **Скриншот экрана + OCR** (Windows OCR ru-RU) — только в момент экрана наград.
- **Прозрачный click-through HUD** — отдельное внешнее окно, без инжекта и без перехвата ввода.
- **Warframe.Market** — публичный API (чтение цен), ≤3 запросов/с.
- **Локальный кэш AlecaFrame** `%LOCALAPPDATA%\AlecaFrame\lastData.dat` — пассивное чтение файла,
  который пишет установленный AlecaFrame (Overwolf GEP, «explicitly fine in DE's Third Party
  Policy» по FAQ AlecaFrame). Наш процесс не взаимодействует с игрой; данные обновляются, когда
  AlecaFrame их пишет (логин/загрузочные экраны/миссии).
  Если AlecaFrame не установлен — HUD работает без пометок инвентаря (или импорт JSON вручную).

## Статус отката MITM-эксперимента (2026-12-20, ~03:45 MSK)

> Внутренние артефакты `research/` (архив MITM-эксперимента, живые логи) в публичный репозиторий
> не входят и в сборку не попадают; ниже — запись о том, что эксперимент был откатан.

- `mitmdump` остановлен, порт 8080 свободен;
- системный прокси WinINET выключен (`ProxyEnable=0`, ProxyServer/ProxyOverride удалены), WinHTTP — Direct;
- CA `O=mitmproxy, CN=mitmproxy` (SHA1 `52a0bda8…`) удалён из `Cert:\CurrentUser\Root`;
- CA-ключи `research/net/.mitmproxy/` удалены;
- Warframe перезапущен обычным способом без proxy-env.

## Источники

- EULA Warframe: https://www.warframe.com/en/eula (раздел Player Conduct)
- WFInfo (EE.log + OCR, подтверждение DE[Aidan]): https://github.com/WFCD/WFInfo
- AlecaFrame FAQ: https://docs.alecaframe.com/faq
- DE «Third Party Software and You»: https://support.warframe.com/hc/en-us/articles/360030014351
  («использование стороннего ПО — на ваш риск; 100% безопасно только не использовать его»)

> Дисклеймер для README: любое стороннее ПО в Warframe — «use at your own risk». HavvFrame не
> читает память игры, не перехватывает трафик, не изменяет файлы и не автоматизирует ввод;
> использует только EE.log, скриншоты/OCR, публичный API рынка и локальный кэш AlecaFrame.
