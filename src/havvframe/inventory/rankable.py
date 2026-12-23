"""Shared classification of rankable upgrade items (mods/rivens, arcanes).

LedgerX's ``upgrade`` section also stores lenses, helmets, skins and other
``category='other'`` entries (the ``/Lotus/Upgrades/`` tree).  Those are NOT
ranked upgrade items and must keep their historical aggregate semantics.  The
UI tabs already use the same split: mods/rivens by category, arcanes by the
``CosmeticEnhancers`` path (or the ``arcane_enhancement`` catalogue tag).

The helper accepts both catalogue row shapes used by the app: the parsed
``tags`` list (``Catalog.get_item``) and the raw SQL row with ``tags_json``.
It never invents a ``max_rank``: an unknown/NULL/zero value is returned as
``None`` so callers can keep such items read-only instead of guessing rank 0.
"""
from __future__ import annotations

import json
from typing import Any, Mapping, Optional

__all__ = ["is_rankable_item", "item_max_rank"]


def _tags_of(item: Mapping[str, Any]) -> Any:
    tags = item.get("tags")
    if isinstance(tags, (list, tuple, set)):
        return tags
    raw = item.get("tags_json")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return ()
        if isinstance(parsed, (list, tuple)):
            return parsed
    return ()


def is_rankable_item(item: Any) -> bool:
    """True only for really ranked upgrade items: mods/rivens and arcanes."""
    if not isinstance(item, Mapping):
        return False
    ref = str(item.get("game_ref") or "")
    if not ref:
        return False
    category = str(item.get("category") or "").strip().lower()
    if category in ("mod", "riven"):
        return True
    tags = _tags_of(item)
    if isinstance(tags, (list, tuple, set)) and any(
        str(tag).strip().lower() == "arcane_enhancement" for tag in tags
    ):
        return True
    return "cosmeticenhancers" in ref.replace("\\", "/").lower()


def item_max_rank(item: Any) -> Optional[int]:
    """Catalog ``max_rank`` for a rankable item, or ``None`` when unknown/invalid.

    A ``NULL``/zero/boolean/non-integer ``max_rank`` (and any non-rankable item,
    e.g. a riven or a prime part with a meaningless stored value) has no usable
    rank cap: never default it to 0/5 here.
    """
    if not isinstance(item, Mapping) or not is_rankable_item(item):
        return None
    raw = item.get("max_rank")
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return int(raw) if raw > 0 else None
