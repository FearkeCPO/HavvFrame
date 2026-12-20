"""Small helpers shared by the fallback catalog/matcher and the reward recognizer.

The core ``Catalog`` returns plain dicts (sqlite rows); the matcher's ``item`` /
candidates may be dicts or small dataclass-like objects.  These helpers normalise
both shapes without importing core (so the recognizer stays duck-typed).
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

__all__ = ["item_get", "normalize_item", "normalize_candidate", "item_key", "normalize_game_ref"]

_ITEM_FIELDS = (
    "id",
    "item_id",
    "slug",
    "ru_name",
    "en_name",
    "ducats",
    "game_ref",
    "is_blueprint",
    "is_reward",
    "tradable",
    "set_id",
    "category",
    "rarity",
)


def item_get(item: Any, *names: str, default: Any = None) -> Any:
    """Read the first present attribute / mapping key among ``names``."""
    if item is None:
        return default
    if isinstance(item, Mapping):
        for n in names:
            if n in item and item[n] is not None:
                return item[n]
        return default
    for n in names:
        if hasattr(item, n):
            v = getattr(item, n)
            if v is not None:
                return v
    return default


def normalize_game_ref(ref: Any) -> str:
    """Normalise an EE.log item path to the catalog ``game_ref`` form.

    ``/Lotus/StoreItems/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint``
    becomes ``/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint``.
    """
    if ref is None:
        return ""
    s = str(ref).strip().strip('"').strip("'")
    if not s:
        return ""
    s = s.split("?", 1)[0].split("#", 1)[0].replace("\\", "/")
    s = s.replace("/StoreItems/", "/")
    if s and not s.startswith("/"):
        s = "/" + s
    return s


def item_key(item: Any) -> Optional[str]:
    """Stable identifier of an item-like value (``id`` / ``item_id`` / ``slug``)."""
    if item is None:
        return None
    if isinstance(item, str):
        return item
    v = item_get(item, "id", "item_id", "slug")
    return str(v) if v is not None else None


def normalize_item(obj: Any) -> dict[str, Any]:
    """Return a plain dict with the catalog's item fields (``id`` and ``item_id`` set)."""
    if obj is None:
        return {}
    out: dict[str, Any] = {}
    for k in _ITEM_FIELDS:
        v = item_get(obj, k)
        if v is not None:
            out[k] = v
    if "id" not in out and "item_id" in out:
        out["id"] = out["item_id"]
    if "item_id" not in out and "id" in out:
        out["item_id"] = out["id"]
    out.setdefault("slug", None)
    out.setdefault("ru_name", "")
    out.setdefault("en_name", "")
    out.setdefault("ducats", None)
    out.setdefault("game_ref", "")
    return out


def normalize_candidate(cand: Any) -> dict[str, Any]:
    """Normalise one matcher candidate (dict or Match dataclass) to a plain dict."""
    d = normalize_item(cand)
    if isinstance(cand, Mapping):
        for k in ("score", "margin", "wratio", "trigram", "warning", "ocr_item_id", "ocr_ru_name"):
            if k in cand and cand[k] is not None:
                d[k] = cand[k]
    else:
        for k in ("score", "margin", "wratio", "trigram"):
            v = getattr(cand, k, None)
            if v is not None:
                d[k] = v
    return d
