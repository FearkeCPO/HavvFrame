"""0.6.3: рецепты крафта для LedgerX (WFCD/warframe-public-export-plus ExportRecipes).

``assets/recipes.json`` — компактный срез ``ExportRecipes``:
``{blueprint_game_ref: {"result": ref, "num": N, "ingredients": [[ref, count], ...]}}``.
Используется, чтобы при появлении рецепта в ``PendingRecipes`` понять, что именно
списались ингредиенты и чертёж (``craft_start``), а при исчезновении — что пришёл
результат (``craft_claim``, ``num`` штук).
"""
from __future__ import annotations

import json
import sqlite3
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from .paths import assets_dir, catalog_asset_path

__all__ = ["recipes_path", "load_recipes"]


def recipes_path() -> Path:
    return assets_dir() / "recipes.json"


def _catalog_item_index() -> dict[str, dict[str, Any]]:
    """Read-only catalog item metadata (category/tags) for recipe section hints.

    The shipped catalog is the same source the normalizer's item classification
    relies on.  Missing/unreadable catalog metadata is not fatal: the result-ref
    fallback in :func:`recipe_product_section` still classifies real recipes.
    """
    try:
        path = catalog_asset_path()
        if not path.is_file():
            return {}
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2.0)
        try:
            rows = conn.execute(
                "SELECT game_ref, category, tags_json FROM items"
            ).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - catalog metadata is an optional hint
        return {}
    index: dict[str, dict[str, Any]] = {}
    for game_ref, category, tags_json in rows:
        try:
            tags = json.loads(tags_json or "[]")
        except (TypeError, ValueError):
            tags = []
        index[str(game_ref)] = {
            "category": str(category or ""),
            "tags": tags if isinstance(tags, list) else [],
        }
    return index


@lru_cache(maxsize=2)
def _load_cached(path_str: str) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(Path(path_str).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - missing/corrupt asset = craft inference off
        return {}
    if not isinstance(data, dict):
        return {}
    # Backward-compatible metadata: the actual inventory/ledger section the product
    # belongs to (equip/upgrade/stack), derived from the same catalog item metadata
    # the normalizer uses (category/tags) with a result-ref fallback.  Callers that
    # strip/don't have this key still get the same classification at claim time.
    try:
        from ..inventory.normalizer import recipe_product_section
    except Exception:  # noqa: BLE001 - metadata is optional; raw recipe data stays usable
        return data
    catalog_items = _catalog_item_index()
    for entry in data.values():
        if isinstance(entry, dict) and "section" not in entry:
            result = entry.get("result")
            entry["section"] = recipe_product_section(
                result,
                catalog_items.get(result) if isinstance(result, str) else None,
            )
    return data


def load_recipes(path: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    """Рецепты (blueprint ref → result/num/ingredients); пустой dict при ошибке."""
    try:
        p = Path(path) if path is not None else recipes_path()
        return _load_cached(str(p))
    except Exception:  # noqa: BLE001
        return {}
