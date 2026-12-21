"""Persistent application settings."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Optional

from .paths import config_path

#: HUD offset is expressed in reference pixels (2560x1440 screen); the overlay
#: scales it to the actual screen size.  A generous but sane clamp protects the
#: UI from a corrupt config value.
HUD_OFFSET_MIN = -1000
HUD_OFFSET_MAX = 1000


def clamp_hud_offset(value: Any, default: int = 0) -> int:
    """Coerce ``value`` to an int HUD offset, clamped to the allowed range."""
    if isinstance(value, bool):
        return int(default)
    try:
        number = int(value)
    except (TypeError, ValueError):
        return int(default)
    return max(HUD_OFFSET_MIN, min(HUD_OFFSET_MAX, number))


@dataclass
class AppConfig:
    crossplay: bool = False
    overlay_enabled: bool = True
    launch_mode: str = "direct"            # direct | steam
    inventory_source: str = "auto"         # auto | alecaframe (MITM/proxy excluded, see docs/SAFETY.md)
    market_ttl_seconds: int = 45
    game_dir: str = ""                     # empty = auto-detect
    ee_log_path: str = ""                  # empty = default %LOCALAPPDATA%\Warframe\EE.log
    auto_launch: bool = False
    demo_on_start: bool = False
    #: HUD plate shift in reference pixels (2560x1440), scaled by the overlay.
    hud_offset_x: int = 0
    hud_offset_y: int = 0
    #: User UI item block size: small (list) | medium (2 columns) | large (3 columns).
    item_view_size: str = "small"
    #: 0.3.8 «Прайм хлам»: min ducats-per-platinum ratio (1..100; 10 = community benchmark).
    ducat_min_ratio: int = 10
    #: 0.5.0: launch HavvFrame on Windows sign-in (HKCU Run key).
    autostart: bool = False
    #: 0.5.0: informational sidebar notices (errors are always shown).
    notifications_enabled: bool = True
    #: 0.5.0: use the bundled Tesseract fallback OCR (when Windows OCR ru-RU is missing).
    tesseract_enabled: bool = True
    #: 0.6.0 LedgerX: источник инвентаря — «alecaframe» (по умолчанию) или «ledgerx».
    inventory_mode: str = "alecaframe"
    #: 0.6.0: вести собственный учёт LedgerX в фоне (shadow ledger).
    ledger_enabled: bool = True
    #: 0.6.0: снимок AlecaFrame старше N дней считается неактуальным.
    alecaframe_max_age_days: int = 10
    #: 0.6.7: цели по платине для «Отчётности» и уведомлений (0 = выкл).
    platinum_goal_day: int = 0
    platinum_goal_week: int = 0
    platinum_goal_month: int = 0
    #: 0.7.0: приветствие/быстрый старт уже показано (один раз).
    welcome_seen: bool = False
    #: 0.6.0 LedgerX: источник инвентаря — «alecaframe» (по умолчанию) или «ledgerx».
    inventory_mode: str = "alecaframe"
    #: 0.6.0: вести собственный учёт LedgerX в фоне (shadow ledger).
    ledger_enabled: bool = True
    #: 0.6.0: снимок AlecaFrame старше N дней считается неактуальным.
    alecaframe_max_age_days: int = 10


def _coerce_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on", "да"):
            return True
        if text in ("0", "false", "no", "off", "нет"):
            return False
    return default


def _coerce_int(value: Any, default: int, *, lo: Optional[int] = None, hi: Optional[int] = None) -> int:
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    if lo is not None:
        number = max(lo, number)
    if hi is not None:
        number = min(hi, number)
    return number


def load_config(path: Optional[Path] = None) -> AppConfig:
    """Load ``config.json`` tolerantly; unknown/invalid values keep defaults.

    Files written by older versions (no ``hud_offset_x``/``hud_offset_y``) load
    with the defaults (0, 0).  A broken or unreadable file never raises.
    """
    p = Path(path) if path else config_path()
    cfg = AppConfig()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return cfg
    if not isinstance(data, dict):
        return cfg
    known = {f.name for f in fields(AppConfig)}
    for k, v in data.items():
        if k not in known:
            continue
        default = getattr(cfg, k)
        if k in ("hud_offset_x", "hud_offset_y"):
            setattr(cfg, k, clamp_hud_offset(v, default))
        elif isinstance(default, bool):
            setattr(cfg, k, _coerce_bool(v, default))
        elif isinstance(default, int):
            setattr(cfg, k, _coerce_int(v, default))
        elif isinstance(default, str) and isinstance(v, str):
            if k in ("game_dir", "ee_log_path"):
                v = v.strip()
            setattr(cfg, k, v)
    return cfg


def save_config(cfg: AppConfig, path: Optional[Path] = None) -> None:
    p = Path(path) if path else config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(cfg), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
