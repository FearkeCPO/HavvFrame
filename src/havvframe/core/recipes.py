"""0.6.3: рецепты крафта для LedgerX (WFCD/warframe-public-export-plus ExportRecipes).

``assets/recipes.json`` — компактный срез ``ExportRecipes``:
``{blueprint_game_ref: {"result": ref, "num": N, "ingredients": [[ref, count], ...]}}``.
Используется, чтобы при появлении рецепта в ``PendingRecipes`` понять, что именно
списались ингредиенты и чертёж (``craft_start``), а при исчезновении — что пришёл
результат (``craft_claim``, ``num`` штук).
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from .paths import assets_dir

__all__ = ["recipes_path", "load_recipes"]


def recipes_path() -> Path:
    return assets_dir() / "recipes.json"


@lru_cache(maxsize=2)
def _load_cached(path_str: str) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(Path(path_str).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - missing/corrupt asset = craft inference off
        return {}
    return data if isinstance(data, dict) else {}


def load_recipes(path: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    """Рецепты (blueprint ref → result/num/ingredients); пустой dict при ошибке."""
    try:
        p = Path(path) if path is not None else recipes_path()
        return _load_cached(str(p))
    except Exception:  # noqa: BLE001
        return {}
