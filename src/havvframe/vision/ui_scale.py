"""Warframe UI scale (``Flash.FlashDrawScale``) from ``EE.cfg``.

The game stores the "User Interface / HUD Scale" slider in
``%LOCALAPPDATA%\\Warframe\\EE.cfg`` as a line::

    Flash.FlashDrawScale=1.25

Missing key = 100%.  The slider moves in 5% steps over 50%..125%.  WFInfo reads
the very same key (``Ocr.cs::ReadUiScaleFromConfig``) and applies the value on
top of its resolution scale, around the screen centre (see
``docs/dev/compat_011.md``).  We follow that model.

The env override ``HAVVFRAME_UI_SCALE`` (e.g. ``1.25`` or ``1.0``) wins over the
config file: handy for tests, ``tools/layout_probe.py --ui-scale`` and for users
whose ``EE.cfg`` is not readable (e.g. a game launched through a different
prefix).  Without an override a missing/unreadable config falls back to 1.0.
"""
from __future__ import annotations

import math
import os
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional, Union

from havvframe.core.paths import ee_cfg_path

__all__ = [
    "DEFAULT_UI_SCALE",
    "MIN_UI_SCALE",
    "MAX_UI_SCALE",
    "UI_SCALE_STEP",
    "UI_SCALE_KEY",
    "ENV_UI_SCALE",
    "UiScaleInfo",
    "normalize_ui_scale",
    "parse_ui_scale_text",
    "read_ui_scale",
    "resolve_ui_scale",
    "current_ui_scale",
    "clear_ui_scale_cache",
]

DEFAULT_UI_SCALE = 1.0
MIN_UI_SCALE = 0.5
MAX_UI_SCALE = 1.25
UI_SCALE_STEP = 0.05
UI_SCALE_KEY = "Flash.FlashDrawScale"
ENV_UI_SCALE = "HAVVFRAME_UI_SCALE"

_MIN_PERCENT = 50
_MAX_PERCENT = 125


@dataclass(frozen=True)
class UiScaleInfo:
    """Result of resolving the UI scale (always carries a usable ``scale``)."""

    scale: float = DEFAULT_UI_SCALE
    source: str = "default"  # config | env | explicit | default | invalid
    raw: str = ""
    ok: bool = True
    warning: str = ""
    path: str = ""

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def normalize_ui_scale(value: Union[float, int, str, None]) -> Optional[float]:
    """Round ``value`` to the nearest 5% step and clamp to 0.50..1.25.

    Returns ``None`` when the value is not a finite number.
    """
    if value is None:
        return None
    try:
        raw = float(str(value).strip().strip('"').strip("'").replace(",", "."))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(raw):
        return None
    percent = int(round(raw * 100.0 / 5.0)) * 5
    percent = max(_MIN_PERCENT, min(_MAX_PERCENT, percent))
    return round(percent / 100.0, 2)


def parse_ui_scale_text(text: str, key: str = UI_SCALE_KEY) -> Optional[str]:
    """Return the raw value of ``key`` from EE.cfg text (case-insensitive key)."""
    want = key.strip().lower()
    for line in str(text or "").splitlines():
        s = line.strip()
        if not s or "=" not in s:
            continue
        k, v = s.split("=", 1)
        if k.strip().lower() == want:
            return v.strip().strip('"').strip("'")
    return None


def _validate(raw: object, *, source: str, path: str = "") -> UiScaleInfo:
    s = str(raw).strip().strip('"').strip("'")
    if not s:
        return UiScaleInfo(
            source="invalid", raw=s, ok=False, path=path,
            warning=f"UI scale from {source} is empty; assuming 100% (layout may be wrong)",
        )
    try:
        val = float(s.replace(",", "."))
    except ValueError:
        return UiScaleInfo(
            source="invalid", raw=s, ok=False, path=path,
            warning=(
                f"UI scale {s!r} from {source} is not a number; assuming 100% "
                "(layout may be wrong)"
            ),
        )
    if not math.isfinite(val):
        return UiScaleInfo(
            source="invalid", raw=s, ok=False, path=path,
            warning=f"UI scale {s!r} from {source} is not finite; assuming 100% (layout may be wrong)",
        )
    percent = int(round(val * 100.0 / 5.0)) * 5
    in_range = _MIN_PERCENT <= percent <= _MAX_PERCENT
    clamped = max(_MIN_PERCENT, min(_MAX_PERCENT, percent))
    scale = round(clamped / 100.0, 2)
    if not in_range:
        return UiScaleInfo(
            scale=scale, source=source, raw=s, ok=False, path=path,
            warning=(
                f"UI scale {val:.2f} from {source} is outside the supported 0.50–1.25 range; "
                f"clamped to {scale:.2f} (layout may be wrong)"
            ),
        )
    warning = ""
    if abs(percent - val * 100.0) > 0.01:
        warning = f"UI scale {val:.3f} from {source} is not a 5% step; rounded to {scale:.2f}"
    return UiScaleInfo(scale=scale, source=source, raw=s, ok=True, warning=warning, path=path)


_CACHE_LOCK = threading.Lock()
#: path -> (mtime_ns, size, info)
_CFG_CACHE: dict[str, tuple[int, int, UiScaleInfo]] = {}


def clear_ui_scale_cache() -> None:
    """Forget cached EE.cfg reads (tests / after the user changes the slider)."""
    with _CACHE_LOCK:
        _CFG_CACHE.clear()


def _read_cfg_file(path: Path) -> UiScaleInfo:
    try:
        st = path.stat()
    except FileNotFoundError:
        return UiScaleInfo(
            scale=DEFAULT_UI_SCALE, source="default", ok=True, path=str(path),
        )
    except OSError as exc:
        return UiScaleInfo(
            scale=DEFAULT_UI_SCALE, source="invalid", ok=False, path=str(path),
            warning=(
                f"could not read Warframe config {path}: {type(exc).__name__}; assuming 100% "
                "(layout may be wrong)"
            ),
        )
    key = str(path)
    with _CACHE_LOCK:
        cached = _CFG_CACHE.get(key)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        return UiScaleInfo(
            scale=DEFAULT_UI_SCALE, source="invalid", ok=False, path=key,
            warning=(
                f"could not read Warframe config {path}: {type(exc).__name__}; assuming 100% "
                "(layout may be wrong)"
            ),
        )
    raw = parse_ui_scale_text(text)
    if raw is None:
        info = UiScaleInfo(scale=DEFAULT_UI_SCALE, source="default", ok=True, path=key)
    else:
        info = _validate(raw, source="config", path=key)
    with _CACHE_LOCK:
        _CFG_CACHE[key] = (st.st_mtime_ns, st.st_size, info)
    return info


def read_ui_scale(
    cfg_path: Optional[Union[str, Path]] = None,
    *,
    use_env: bool = True,
) -> UiScaleInfo:
    """Resolve UI scale: env override → EE.cfg → default 100%.

    ``cfg_path`` overrides ``%LOCALAPPDATA%\\Warframe\\EE.cfg`` (tests/probe).
    """
    if use_env:
        raw_env = os.environ.get(ENV_UI_SCALE)
        if raw_env is not None and raw_env.strip() != "":
            return _validate(raw_env, source="env")
    path = Path(cfg_path) if cfg_path is not None else ee_cfg_path()
    return _read_cfg_file(path)


def resolve_ui_scale(
    ui_scale: Optional[Union[float, str]] = None,
    *,
    cfg_path: Optional[Union[str, Path]] = None,
) -> UiScaleInfo:
    """Explicit value if given, otherwise :func:`read_ui_scale`."""
    if ui_scale is not None:
        return _validate(ui_scale, source="explicit")
    return read_ui_scale(cfg_path=cfg_path)


def current_ui_scale(cfg_path: Optional[Union[str, Path]] = None) -> float:
    """Shortcut: numeric UI scale in 0.50..1.25 (default 1.0)."""
    return resolve_ui_scale(None, cfg_path=cfg_path).scale
