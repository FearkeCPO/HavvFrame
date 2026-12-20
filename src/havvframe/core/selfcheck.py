"""Readiness self-check for HavvFrame.

``run_selfcheck()`` runs a set of quick diagnostics and returns a list of plain
dicts::

    {"id": "catalog", "title": "Каталог предметов", "ok": True,
     "level": "ok" | "warn" | "fail", "detail": "...", "hint": "..."}

The checks answer one question: *if I start Warframe now, will HavvFrame work?*
They cover the catalog, the data directory, the primary screen layout, Windows
OCR (ru-RU), the Warframe install path, EE.log + its watcher, the DBWIN listener,
the AlecaFrame cache and the public Warframe.Market API.

Design rules
------------
* **No PII in the results.**  Details never contain user paths, account names or
  inventory contents — only generic wording, counts, sizes and error class names.
  The UI renders ``detail``/``hint`` verbatim, so this is also the privacy
  boundary for the self-check dialog.
* **Background-friendly.**  Nothing here touches Qt widgets; the only possibly
  slow operation is the Market probe (short HTTP request, ~5 s timeout).  Call
  :func:`run_selfcheck` from a worker thread (the app does that) so the UI never
  blocks.
* **Testable.**  Every external dependency (catalog, OCR languages, game
  discovery, Market probe, AlecaFrame reader, screen size, paths) can be
  injected; :func:`run_selfcheck` itself is a plain synchronous function.

Levels
------
* ``ok``   — everything needed for this part is in place;
* ``warn`` — degraded but usable (e.g. no AlecaFrame → no inventory marks);
* ``fail`` — a core piece is missing and the feature will not work until fixed.
"""
from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

from . import paths
from .config import AppConfig, load_config

log = logging.getLogger("havvframe.selfcheck")

__all__ = [
    "LEVEL_OK",
    "LEVEL_WARN",
    "LEVEL_FAIL",
    "MARKET_PROBE_TIMEOUT",
    "check_alecaframe",
    "check_catalog",
    "check_data_dir",
    "check_dbwin",
    "check_ee_log",
    "check_game_path",
    "check_market",
    "check_ocr",
    "check_screen",
    "error_result",
    "format_checks_text",
    "overall_level",
    "probe_market",
    "run_selfcheck",
    "summary_counts",
]

LEVEL_OK = "ok"
LEVEL_WARN = "warn"
LEVEL_FAIL = "fail"
_LEVELS = (LEVEL_OK, LEVEL_WARN, LEVEL_FAIL)

#: Exactly one short HTTP request is allowed for the readiness check.
MARKET_PROBE_TIMEOUT = 5.0
MARKET_PROBE_SLUG = "lex_prime_blueprint"
#: Accept any Russian OCR recognizer (ru, ru-RU, ...).
OCR_LANG_BASE = "ru"

_LEVEL_MARK = {LEVEL_OK: "✓", LEVEL_WARN: "⚠", LEVEL_FAIL: "✗"}

# Market constants mirror ``havvframe.market.client``; importing them from there
# keeps the probe headers in sync with the real client, with a local fallback so
# the self-check stays importable even if the market package is broken.
try:  # pragma: no cover - trivial import
    from ..market.client import API_BASE as _MARKET_API_BASE
    from ..market.client import TOP_PATH as _MARKET_TOP_PATH
    from ..market.client import USER_AGENT as _MARKET_USER_AGENT
except Exception:  # noqa: BLE001
    _MARKET_API_BASE = "https://api.warframe.market"
    _MARKET_TOP_PATH = "/v2/orders/item/{slug}/top"
    _MARKET_USER_AGENT = "HavvFrame (Warframe relic reward HUD)"


# ---------------------------------------------------------------------------
# Result helpers
# ---------------------------------------------------------------------------
def _result(
    check_id: str,
    title: str,
    level: str,
    detail: str = "",
    hint: str = "",
) -> dict[str, Any]:
    if level not in _LEVELS:
        raise ValueError(f"unknown selfcheck level: {level!r}")
    return {
        "id": str(check_id),
        "title": str(title),
        "ok": level == LEVEL_OK,
        "level": level,
        "detail": str(detail or ""),
        "hint": str(hint or ""),
    }


def overall_level(checks: Sequence[dict[str, Any]]) -> str:
    """Worst level across ``checks``: ``fail`` > ``warn`` > ``ok``."""
    levels = {str(c.get("level") or "") for c in checks or []}
    if LEVEL_FAIL in levels:
        return LEVEL_FAIL
    if LEVEL_WARN in levels or not checks:
        return LEVEL_WARN
    return LEVEL_OK


def summary_counts(checks: Sequence[dict[str, Any]]) -> dict[str, int]:
    """``{"ok": n, "warn": n, "fail": n, "total": n}`` for UI summaries."""
    counts = {LEVEL_OK: 0, LEVEL_WARN: 0, LEVEL_FAIL: 0}
    for check in checks or []:
        level = str(check.get("level") or "")
        if level in counts:
            counts[level] += 1
    counts["total"] = len(checks or [])
    return counts


def _short(text: Any, limit: int = 160) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def format_checks_text(checks: Sequence[dict[str, Any]]) -> str:
    """Plain-text rendering (logs / CLI diagnostics), PII-free by construction."""
    lines: list[str] = []
    for check in checks or []:
        level = str(check.get("level") or "")
        mark = _LEVEL_MARK.get(level, "?")
        line = f"{mark} {check.get('title', check.get('id', '?'))}"
        detail = str(check.get("detail") or "").strip()
        if detail:
            line += f" — {detail}"
        hint = str(check.get("hint") or "").strip()
        if hint and level != LEVEL_OK:
            line += f"\n    подсказка: {hint}"
        lines.append(line)
    return "\n".join(lines)


def error_result(exc: BaseException) -> dict[str, Any]:
    """Fallback result when the whole self-check crashed unexpectedly."""
    return _result(
        "selfcheck",
        "Самопроверка",
        LEVEL_FAIL,
        f"не удалось выполнить проверку ({type(exc).__name__})",
        "Открой папку логов кнопкой «Открыть папку логов» и посмотри havvframe.log.",
    )


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------
def _catalog_counts(catalog: Any) -> Optional[tuple[int, int]]:
    """``(items, reward_items)`` from a Catalog/Database-like object."""
    if catalog is None:
        return None
    db = getattr(catalog, "db", None)
    items: Optional[int] = None
    rewards: Optional[int] = None
    try:
        if db is not None and hasattr(db, "query_one"):
            row = db.query_one("SELECT COUNT(*) AS n FROM items")
            items = int(row["n"]) if row else 0
            row = db.query_one("SELECT COUNT(*) AS n FROM items WHERE is_reward = 1")
            rewards = int(row["n"]) if row else 0
            return items, rewards
        if db is not None and hasattr(db, "query"):
            rows = db.query("SELECT COUNT(*) AS n FROM items")
            items = int(rows[0]["n"]) if rows else 0
            rows = db.query("SELECT COUNT(*) AS n FROM items WHERE is_reward = 1")
            rewards = int(rows[0]["n"]) if rows else 0
            return items, rewards
        if hasattr(catalog, "all_rewards") and hasattr(catalog, "get_item"):
            rewards_list = list(catalog.all_rewards() or [])
            return len(rewards_list), len(rewards_list)
    except Exception as exc:  # noqa: BLE001
        log.debug("catalog selfcheck query failed (%s)", type(exc).__name__)
    return None


def check_catalog(catalog: Any = None, *, counts: Optional[tuple[int, int]] = None) -> dict[str, Any]:
    """Catalog database: item / relic-reward counts."""
    if counts is None:
        counts = _catalog_counts(catalog)
    if counts is None:
        return _result(
            "catalog",
            "Каталог предметов",
            LEVEL_FAIL,
            "каталог недоступен или не читается",
            "Переустанови HavvFrame: не найден или повреждён каталог предметов "
            "(havvframe_catalog.sqlite).",
        )
    try:
        items, rewards = int(counts[0]), int(counts[1])
    except (TypeError, ValueError, IndexError):
        items, rewards = 0, 0
    if items <= 0 or rewards <= 0:
        return _result(
            "catalog",
            "Каталог предметов",
            LEVEL_FAIL,
            f"предметов: {items}, наград: {rewards}",
            "Каталог пуст или повреждён — переустанови HavvFrame.",
        )
    return _result(
        "catalog",
        "Каталог предметов",
        LEVEL_OK,
        f"предметов: {items}, наград реликвий: {rewards}",
    )


def check_data_dir(data_dir: Any = None) -> dict[str, Any]:
    """The per-user data directory is writable (config, DB, logs)."""
    try:
        directory = Path(data_dir) if data_dir is not None else paths.app_data_dir()
        directory.mkdir(parents=True, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".selfcheck_", dir=str(directory))
        try:
            os.write(fd, b"ok")
        finally:
            os.close(fd)
            try:
                os.unlink(probe)
            except OSError:
                pass
        (directory / "logs").mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _result(
            "data_dir",
            "Запись данных",
            LEVEL_FAIL,
            f"нет записи в папку данных ({type(exc).__name__})",
            "Проверь права на %LOCALAPPDATA%\\HavvFrame или добавь HavvFrame в "
            "исключения антивируса.",
        )
    return _result(
        "data_dir",
        "Запись данных",
        LEVEL_OK,
        "папка данных и логов доступна для записи",
    )


def _default_screen_size() -> tuple[int, int]:
    """Primary screen size in physical pixels (Qt first, then mss); ``(0, 0)`` unknown."""
    try:
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.instance() is not None:
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                geo = screen.geometry()
                try:
                    dpr = float(screen.devicePixelRatio() or 1.0)
                except Exception:  # noqa: BLE001
                    dpr = 1.0
                width = int(round(geo.width() * dpr))
                height = int(round(geo.height() * dpr))
                if width > 0 and height > 0:
                    return width, height
    except Exception:  # noqa: BLE001
        pass
    try:
        from ..vision.screen import primary_screen_size

        width, height = primary_screen_size()
        return int(width), int(height)
    except Exception:  # noqa: BLE001
        return (0, 0)


def check_screen(screen_size: Any = None) -> dict[str, Any]:
    """Primary screen / reward layout support (``ScreenLayout.for_size``)."""
    size = screen_size if screen_size is not None else _default_screen_size()
    try:
        width, height = int(size[0]), int(size[1])
    except (TypeError, ValueError, IndexError):
        width, height = 0, 0
    if width <= 0 or height <= 0:
        return _result(
            "screen",
            "Экран и раскладка HUD",
            LEVEL_WARN,
            "не удалось определить размер основного экрана",
            "Проверь, что экран активен. Если HUD рисуется не там — сообщи "
            "разработчику разрешение и масштаб интерфейса Windows.",
        )
    try:
        from ..vision.screen import ScreenLayout

        layout = ScreenLayout.for_size(width, height)
    except Exception as exc:  # noqa: BLE001
        return _result(
            "screen",
            "Экран и раскладка HUD",
            LEVEL_WARN,
            f"экран {width}×{height}: не удалось построить раскладку ({type(exc).__name__})",
            "HUD может работать некорректно. Сообщи разработчику разрешение экрана.",
        )
    if bool(getattr(layout, "supported", True)):
        ui = getattr(layout, "ui_scale", 1.0)
        try:
            ui = float(ui)
        except (TypeError, ValueError):
            ui = 1.0
        ui_part = f", UI ×{ui:g}" if abs(ui - 1.0) > 0.001 else ""
        extra = " — эталонное разрешение" if getattr(layout, "is_reference", False) else ""
        return _result(
            "screen",
            "Экран и раскладка HUD",
            LEVEL_OK,
            f"{width}×{height}{extra}{ui_part}, раскладка поддерживается",
        )
    warning = _short(getattr(layout, "warning", ""), 180)
    detail = f"{width}×{height} — раскладка вне поддерживаемых (16:9 / 16:10 / 21:9, UI 50–125%)"
    if warning:
        detail += f": {warning}"
    return _result(
        "screen",
        "Экран и раскладка HUD",
        LEVEL_WARN,
        detail,
        "HUD и OCR поддерживают 16:9, 16:10 и 21:9 при масштабе интерфейса "
        "50–125%. Для других пропорций или масштаба вне диапазона карточки "
        "могут распознаваться как «?». Сообщи разработчику разрешение и "
        "масштаб интерфейса.",
    )


def check_ocr(
    languages: Optional[Iterable[str]] = None,
    *,
    tesseract_available: Optional[bool] = None,
) -> dict[str, Any]:
    """Russian OCR: Windows OCR (ru-RU) or the bundled Tesseract fallback.

    A modified Windows may have no way to install the ru-RU OCR language pack;
    the release build bundles Tesseract 5 (rus) and uses it automatically, so
    the check passes when either engine is usable.
    """
    if languages is None:
        try:
            from ..vision.ocr import WindowsOcr

            langs = [str(x) for x in WindowsOcr.available_languages()]
        except Exception:  # noqa: BLE001
            langs = []
    else:
        try:
            langs = [str(x) for x in languages]
        except TypeError:
            langs = []
    found = any(
        tag.lower() == "ru-ru" or tag.lower().split("-")[0] == OCR_LANG_BASE for tag in langs
    )
    if found:
        return _result("ocr", "Windows OCR (ru-RU)", LEVEL_OK, "русский язык OCR доступен")
    if tesseract_available is None:
        try:
            from ..vision.ocr import TesseractOcr

            tesseract_available = TesseractOcr.is_available()
        except Exception:  # noqa: BLE001
            tesseract_available = False
    if tesseract_available:
        return _result(
            "ocr",
            "Windows OCR (ru-RU)",
            LEVEL_OK,
            "Windows OCR (ru-RU) не установлен — используется встроенный Tesseract (rus)",
        )
    available = ", ".join(langs[:6]) if langs else "нет"
    return _result(
        "ocr",
        "Windows OCR (ru-RU)",
        LEVEL_FAIL,
        f"язык ru-RU не найден (доступно: {available})",
        "Параметры Windows → Время и язык → Язык и регион → Добавить язык → "
        "Русский, с компонентом «Распознавание текста».",
    )


def check_game_path(
    game_info: Optional[dict[str, Any]] = None,
    *,
    config: Any = None,
) -> dict[str, Any]:
    """Warframe install found (config ``game_dir`` or auto-discovery)."""
    if game_info is None:
        try:
            from .. import launcher

            game_info = launcher.find_warframe(getattr(config, "game_dir", "") or None)
        except Exception as exc:  # noqa: BLE001
            return _result(
                "game_path",
                "Путь к Warframe",
                LEVEL_WARN,
                f"не удалось выполнить автопоиск ({type(exc).__name__})",
                "Укажи папку с Warframe.x64.exe в настройках вручную (кнопка «Обзор…»).",
            )
    if isinstance(game_info, dict) and game_info.get("found"):
        source = str(game_info.get("source") or "")
        source_ru = {
            "config": "указана в настройках",
            "extra": "указана в настройках",
            "registry": "найдена через реестр Steam",
            "steam_library": "найдена в библиотеке Steam",
            "known_path": "найдена автоматически",
        }.get(source, "найдена")
        return _result("game_path", "Путь к Warframe", LEVEL_OK, f"Warframe {source_ru}")
    return _result(
        "game_path",
        "Путь к Warframe",
        LEVEL_WARN,
        "Warframe не найдена автоматически",
        "Укажи папку с Warframe.x64.exe в поле «Папка Warframe» (кнопка «Обзор…»). "
        "Запускать игру можно и вручную через Steam — на HUD это не влияет.",
    )


def check_ee_log(
    *,
    ee_log_file: Any = None,
    status: Optional[dict[str, Any]] = None,
    config: Any = None,
) -> dict[str, Any]:
    """EE.log exists and the file watcher is running."""
    ee = (status or {}).get("ee_log") or {}
    running = bool(ee.get("running"))
    overlay_enabled = bool(getattr(config, "overlay_enabled", True))
    path = ee_log_file if ee_log_file is not None else paths.ee_log_path()
    try:
        exists = Path(path).is_file()
    except OSError:
        exists = False

    if not overlay_enabled:
        return _result(
            "ee_log",
            "EE.log и наблюдатель",
            LEVEL_WARN,
            "оверлей реликвий выключен в настройках",
            "Включи «Оверлей реликвий» в окне HavvFrame, чтобы HUD работал.",
        )
    if not exists and not running:
        return _result(
            "ee_log",
            "EE.log и наблюдатель",
            LEVEL_WARN,
            "EE.log ещё не найден",
            "Запусти Warframe — файл EE.log появится автоматически; затем нажми "
            "«Повторить».",
        )
    if not exists and running:
        return _result(
            "ee_log",
            "EE.log и наблюдатель",
            LEVEL_WARN,
            "наблюдатель запущен, но EE.log ещё не создан",
            "Запусти Warframe — файл EE.log появится автоматически.",
        )
    if exists and not running:
        last_error = ee.get("last_error")
        detail = "EE.log найден, но наблюдатель не запущен"
        if last_error:
            detail += f" ({_short(last_error, 60)})"
        return _result(
            "ee_log",
            "EE.log и наблюдатель",
            LEVEL_FAIL,
            detail,
            "Перезапусти HavvFrame. Если не поможет — открой папку логов кнопкой "
            "«Открыть папку логов» и посмотри havvframe.log.",
        )
    return _result("ee_log", "EE.log и наблюдатель", LEVEL_OK, "EE.log найден, наблюдатель активен")


def check_dbwin(
    *,
    status: Optional[dict[str, Any]] = None,
    config: Any = None,
) -> dict[str, Any]:
    """DBWIN listener (zero-delay EE.log lines); optional, never fails."""
    ee = (status or {}).get("ee_log") or {}
    if bool(ee.get("dbwin")):
        return _result(
            "dbwin",
            "DBWIN-слушатель",
            LEVEL_OK,
            "DBWIN активен — события приходят без задержки EE.log",
        )
    if not bool(getattr(config, "overlay_enabled", True)):
        return _result(
            "dbwin",
            "DBWIN-слушатель",
            LEVEL_WARN,
            "оверлей выключен — DBWIN-слушатель не запущен",
            "Включи «Оверлей реликвий», если нужен HUD.",
        )
    return _result(
        "dbwin",
        "DBWIN-слушатель",
        LEVEL_WARN,
        "DBWIN не активен — используется только EE.log (задержка до нескольких секунд)",
        "Обычно это не критично. Если рядом запущен другой debug-слушатель "
        "(например, tools/live_snapshot.py) — закрой его и перезапусти HavvFrame: "
        "DBWIN может слушать только одна программа.",
    )


def check_alecaframe(
    aleca_file: Any = None,
    *,
    reader: Optional[Callable[[Path], Any]] = None,
    status: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """AlecaFrame cache exists and decrypts; warns (never fails) otherwise."""
    title = "Кэш AlecaFrame (пометки инвентаря)"
    path = Path(aleca_file) if aleca_file is not None else paths.alecaframe_data_path()
    try:
        exists = path.is_file()
    except OSError:
        exists = False
    if not exists:
        return _result(
            "alecaframe",
            title,
            LEVEL_WARN,
            "кэш AlecaFrame не найден — пометок по инвентарю не будет",
            "Установи и запусти AlecaFrame, войди в игру (он обновит lastData.dat), "
            "либо импортируй инвентарь вручную кнопкой «Импорт JSON…».",
        )
    read = reader
    if read is None:
        try:
            from ..inventory.alecaframe import read_alecaframe

            def read(p: Path) -> Any:  # type: ignore[misc]
                return read_alecaframe(p, retries=2, retry_delay=0.15)
        except Exception as exc:  # noqa: BLE001
            return _result(
                "alecaframe",
                title,
                LEVEL_WARN,
                f"модуль чтения кэша недоступен ({type(exc).__name__}) — пометок не будет",
                "Переустанови HavvFrame или импортируй инвентарь вручную.",
            )
    try:
        payload = read(path)
    except Exception as exc:  # noqa: BLE001
        log.info("alecaframe selfcheck: read failed (%s)", type(exc).__name__)
        return _result(
            "alecaframe",
            title,
            LEVEL_WARN,
            f"файл кэша найден, но не читается ({type(exc).__name__}) — пометок не будет",
            "Подожди, пока AlecaFrame обновит кэш после входа в игру, или импортируй "
            "инвентарь вручную. Проверь, что AlecaFrame запущен и залогинен.",
        )
    if not isinstance(payload, dict) or not payload:
        return _result(
            "alecaframe",
            title,
            LEVEL_WARN,
            "кэш AlecaFrame пуст или в неожиданном формате — пометок не будет",
            "Подожди, пока AlecaFrame обновит кэш после входа в игру, или импортируй "
            "инвентарь вручную.",
        )
    watcher_running = bool(((status or {}).get("aleca") or {}).get("running"))
    if not watcher_running:
        return _result(
            "alecaframe",
            title,
            LEVEL_WARN,
            "кэш читается, но наблюдатель за ним не запущен",
            "Проверь, что в настройках включён автоисточник инвентаря, и перезапусти "
            "HavvFrame.",
        )
    return _result(
        "alecaframe",
        title,
        LEVEL_OK,
        "кэш AlecaFrame прочитан — пометки инвентаря доступны",
    )


def probe_market(
    timeout: float = MARKET_PROBE_TIMEOUT,
    *,
    session: Any = None,
) -> tuple[bool, str]:
    """One short public Market API request; returns ``(ok, generic detail)``.

    Never raises and never includes URLs/response bodies in the detail (the
    result is shown in the UI).  Uses only the public, unauthenticated endpoint
    the real client uses.
    """
    url = f"{_MARKET_API_BASE}{_MARKET_TOP_PATH.format(slug=MARKET_PROBE_SLUG)}"
    headers = {
        "User-Agent": _MARKET_USER_AGENT,
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "Language": "ru",
        "Platform": "pc",
        "Crossplay": "false",
    }
    sess = session
    own = False
    try:
        if sess is None:
            import requests

            sess = requests.Session()
            own = True
        response = sess.get(url, headers=headers, timeout=float(timeout))
        status = int(getattr(response, "status_code", 0) or 0)
        if status == 200:
            try:
                payload = response.json()
            except Exception:  # noqa: BLE001
                return False, "API вернул некорректный ответ"
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict) and isinstance(data.get("sell"), list):
                return True, "API отвечает (HTTP 200)"
            return False, "API вернул неожиданный формат ответа"
        if status == 429:
            return False, "API временно ограничил запросы (HTTP 429)"
        if status == 403:
            return False, "API отклонил запрос (HTTP 403)"
        if status == 0:
            return False, "нет ответа от API"
        return False, f"API ответил HTTP {status}"
    except Exception as exc:  # noqa: BLE001 - network errors, bad session, ...
        name = type(exc).__name__
        if "Timeout" in name:
            return False, f"таймаут {float(timeout):g} с"
        return False, f"нет соединения ({name})"
    finally:
        if own and sess is not None:
            try:
                sess.close()
            except Exception:  # noqa: BLE001
                pass


def check_market(
    probe: Optional[Callable[[], tuple[bool, str]]] = None,
    *,
    timeout: float = MARKET_PROBE_TIMEOUT,
) -> dict[str, Any]:
    """Public Warframe.Market API reachability (short request, warn on failure)."""
    title = "Доступ к Warframe.Market"
    try:
        if probe is not None:
            outcome = probe()
        else:
            outcome = probe_market(timeout=timeout)
        ok = bool(outcome[0])
        detail = str(outcome[1]) if len(outcome) > 1 else ""
    except Exception as exc:  # noqa: BLE001
        ok, detail = False, f"ошибка проверки ({type(exc).__name__})"
    if ok:
        return _result("market", title, LEVEL_OK, detail or "API отвечает")
    return _result(
        "market",
        title,
        LEVEL_WARN,
        f"Market недоступен: {_short(detail or 'нет ответа', 120)}",
        "Проверь интернет, VPN и фаервол. Без Market цены не загрузятся, но HUD, "
        "OCR и инвентарь продолжат работать.",
    )


# ---------------------------------------------------------------------------
# Full run
# ---------------------------------------------------------------------------
def run_selfcheck(
    app: Any = None,
    *,
    config: Any = None,
    catalog: Any = None,
    status: Optional[dict[str, Any]] = None,
    ee_log_file: Any = None,
    aleca_file: Any = None,
    data_dir: Any = None,
    screen_size: Optional[tuple[int, int]] = None,
    ocr_languages: Optional[Iterable[str]] = None,
    ocr_fallback_available: Optional[bool] = None,
    game_info: Optional[dict[str, Any]] = None,
    market_probe: Optional[Callable[[], tuple[bool, str]]] = None,
    aleca_reader: Optional[Callable[[Path], Any]] = None,
    check_market_enabled: bool = True,
    market_timeout: float = MARKET_PROBE_TIMEOUT,
) -> list[dict[str, Any]]:
    """Run all readiness checks and return the list of result dicts.

    Parameters
    ----------
    app:
        Optional :class:`havvframe.app.HavvFrameApp`-like object; when given,
        ``config``, ``catalog``, ``status()``, ``_ee_log_file`` and
        ``_aleca_file`` are taken from it unless passed explicitly.
    check_market_enabled:
        Set to ``False`` to skip the network probe entirely (offline tests).
    All other keyword arguments override the corresponding dependency and exist
    for tests and for reusing the checks in other tools.
    """
    if app is not None:
        if config is None:
            config = getattr(app, "config", None)
        if catalog is None:
            catalog = getattr(app, "catalog", None)
        if status is None:
            try:
                status = app.status()
            except Exception:  # noqa: BLE001
                status = {}
        if ee_log_file is None:
            ee_log_file = getattr(app, "_ee_log_file", None)
        if aleca_file is None:
            aleca_file = getattr(app, "_aleca_file", None)
    if config is None:
        try:
            config = load_config()
        except Exception:  # noqa: BLE001
            config = AppConfig()
    if status is None:
        status = {}
    if ee_log_file is None:
        ee_log_file = paths.ee_log_path()
    if aleca_file is None:
        aleca_file = paths.alecaframe_data_path()
    if data_dir is None:
        data_dir = paths.app_data_dir()

    checks: list[dict[str, Any]] = [
        check_catalog(catalog),
        check_data_dir(data_dir),
        check_screen(screen_size),
        check_ocr(ocr_languages, tesseract_available=ocr_fallback_available),
        check_game_path(game_info, config=config),
        check_ee_log(ee_log_file=ee_log_file, status=status, config=config),
        check_dbwin(status=status, config=config),
        check_alecaframe(aleca_file, reader=aleca_reader, status=status),
    ]
    if check_market_enabled:
        checks.append(check_market(market_probe, timeout=market_timeout))
    return checks
