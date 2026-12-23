"""Inventory-derived marks for one reward item (HUD hints).

``compute_marks(item, snapshot, catalog) -> ItemMarks`` implements the rules from
docs/research/market-data.md §6.3:

* **Уже есть** - *available* stacks (raw stack minus every ``PendingRecipes`` row
  reserving that blueprint) for parts/resources/blueprints; crafted warframe
  components from ``MiscItems`` via ``recipe_products``; ``Upgrades`` +
  ``RawUpgrades`` for mods (Requiem mods); ``relic_counts`` for relic items (summed
  over all refinement tiers).  Pending copies are not owned but still count as
  «В кузнице».
* **В кузнице** - ``PendingRecipes[].ItemType == item.game_ref`` (main *and*
  component blueprints); set-level pending parts are reported in ``set_label`` /
  ``summary_lines`` ("Сет почти собран; в кузнице: ..." / "В кузнице: ...").
* **Сет** - for items with ``set_id``: parts from ``set_parts``; a part is present
  when its blueprint/part stack (or crafted component, for component blueprints)
  covers ``qty_required``; a built set root in ``equipment`` completes the set;
  pending parts do not count as present but make the set "almost ready".
* **Освоено** - ``XPInfo`` of the set root (``sets.game_ref``): Warframes/Archwing/
  pets/sentinels get 200 mastery points per rank (divisor 1000), weapons 100
  (divisor 500); rank 30 == mastered.  Mastery is computed for the parent set, also
  when the reward itself is just a blueprint/part.

Labels are Russian, ready to render: ``owned_label`` ("Уже есть: 2 шт. (чертёж)"),
``foundry_label`` ("В кузнице"), ``set_label`` ("Не хватает для сета (2 из 4): ...",
"Сет собран: можно крафтить", ...), ``mastery_label`` ("Освоено (ранг 30/30)") and
``summary_lines`` (all applicable lines in display order).  The engine never raises
on unknown items/sets and does not touch the database directly (all reads go through
``Catalog`` caches and the plain ``InventorySnapshot``).
"""
from __future__ import annotations

import json
import math
from typing import Any, Iterable, Mapping

from ..core.models import InventorySnapshot, ItemMarks
from .rankable import is_rankable_item

__all__ = [
    "compute_marks",
    "aggregate_marks",
    "rank_from_xp",
    "WARFRAME_TAGS",
    "MOD_TAGS",
    "MAX_MASTERY_RANK",
]

#: Item tags that use 200 mastery points per rank (divisor 1000).
WARFRAME_TAGS = frozenset({"warframe", "sentinel", "archwing", "pet", "pets", "companion"})
#: Item tags that are owned through Upgrades/RawUpgrades rather than stacks.
MOD_TAGS = frozenset({"mod", "riven"})
MAX_MASTERY_RANK = 30
#: XP thresholds used by the reference implementation for "mastered".
_WARFRAME_MASTERED_XP = 450_000
_MASTERY_DIVISOR_WARFRAME = 1000   # 200 points/rank
_MASTERY_DIVISOR_WEAPON = 500      # 100 points/rank


def _tags(item: Mapping[str, Any] | None) -> set[str]:
    if not isinstance(item, Mapping):
        return set()
    tags = item.get("tags")
    if isinstance(tags, (list, tuple, set)):
        return {str(t) for t in tags}
    raw = item.get("tags_json")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return set()
        if isinstance(parsed, list):
            return {str(t) for t in parsed}
    return set()


def rank_from_xp(xp: int, per_rank: int = 100) -> int:
    """Mastery rank from XP: ``min(30, isqrt(xp // divisor))``.

    ``per_rank`` is 200 for Warframes/Archwing/pets/sentinels (divisor 1000) and 100
    for weapons (divisor 500).  ``xp <= 0`` gives rank 0.
    """
    if xp <= 0:
        return 0
    divisor = _MASTERY_DIVISOR_WARFRAME if per_rank >= 200 else _MASTERY_DIVISOR_WEAPON
    return min(MAX_MASTERY_RANK, math.isqrt(int(xp) // divisor))


def _resolve_item(catalog: Any, item_or_id: Any) -> dict[str, Any] | None:
    if isinstance(item_or_id, Mapping):
        return dict(item_or_id)
    if not isinstance(item_or_id, str) or not item_or_id.strip():
        return None
    for getter in ("get_item", "get_item_by_slug", "find_item_by_game_ref"):
        func = getattr(catalog, getter, None)
        if func is None:
            continue
        try:
            item = func(item_or_id)
        except Exception:
            item = None
        if item:
            return dict(item)
    return None


def _mastery_state(
    root_ref: str,
    root_tags: set[str],
    snapshot: InventorySnapshot,
) -> tuple[int, int, int, bool]:
    """Return ``(built_count, xp, rank, mastered)`` for a mastery root ref."""
    built = int(snapshot.equipment.get(root_ref, 0)) if root_ref else 0
    xp = int(snapshot.mastery.get(root_ref, 0)) if root_ref else 0
    per_rank = 200 if (root_tags & WARFRAME_TAGS) else 100
    rank = rank_from_xp(xp, per_rank)
    mastered = (built > 0 or xp >= _WARFRAME_MASTERED_XP) and rank >= MAX_MASTERY_RANK
    return built, xp, rank, mastered


def compute_marks(
    item: Mapping[str, Any] | str | None,
    snapshot: InventorySnapshot | None,
    catalog: Any,
) -> ItemMarks:
    """Compute HUD marks for one catalog item against an inventory snapshot.

    ``item`` may be a catalog item dict (from ``Catalog``), an item id, a slug or a
    game ref; a string is resolved through ``catalog``.  Unknown items, a missing
    snapshot or a missing catalog yield an empty ``ItemMarks`` (never raises).
    """
    marks = ItemMarks()
    if catalog is None or snapshot is None:
        return marks
    try:
        resolved = _resolve_item(catalog, item)
    except Exception:
        resolved = None
    if not isinstance(resolved, Mapping):
        return marks
    item_dict: dict[str, Any] = dict(resolved)
    # A partial dict (e.g. a RewardCard-like mapping with only an id) -> full item.
    if (not item_dict.get("ru_name") or "is_blueprint" not in item_dict or "game_ref" not in item_dict) and item_dict.get("id"):
        try:
            full = catalog.get_item(str(item_dict["id"]))
        except Exception:
            full = None
        if full:
            item_dict = dict(full)

    tags = _tags(item_dict)
    game_ref = str(item_dict.get("game_ref") or "")
    is_blueprint = bool(item_dict.get("is_blueprint"))
    is_mod = bool(tags & MOD_TAGS) or str(item_dict.get("category") or "") in ("mod", "riven")

    # -- relics: sum owned copies across all refinement tiers (by relic uid) ------
    if int(item_dict.get("is_relic") or 0):
        try:
            uids = catalog.relic_uids_for_item(item_dict)
        except Exception:
            uids = []
        count = sum(int(snapshot.relic_counts.get(uid, 0)) for uid in uids)
        if count > 0:
            marks.owned = True
            marks.owned_count = count
            marks.owned_label = f"Уже есть: {count} шт."
            marks.summary_lines = [marks.owned_label]
        return marks

    pending = snapshot.pending
    equipment = snapshot.equipment

    # -- set metadata -------------------------------------------------------------
    set_row: dict[str, Any] | None = None
    set_id = item_dict.get("set_id")
    if set_id:
        try:
            set_row = catalog.get_set(set_id)
        except Exception:
            set_row = None
    root_ref = str(set_row.get("game_ref") or "") if set_row else ""

    # -- owned counts --------------------------------------------------------------
    # Available copies (raw stack minus every foundry row reserving that ref).  The
    # snapshot's raw ``stacks`` stay untouched for LedgerX; pending copies are not
    # owned but still make the item «В кузнице».
    bp_count = int(snapshot.available_count(game_ref)) if is_blueprint else 0
    comp_built = 0
    if is_blueprint and game_ref:
        try:
            product = catalog.recipe_product(game_ref)
        except Exception:
            product = None
        # Crafted components exist for set parts (e.g. ChromaPrimeChassisBlueprint
        # -> ChromaPrimeChassisComponent in MiscItems).  The main blueprint's product
        # is the built set root and is handled by the "set built" rule instead.
        if product is not None and set_row is not None:
            product_ref = str(product.get("product_game_ref") or "")
            if product_ref and product_ref != game_ref and product_ref != root_ref:
                comp_built = int(snapshot.available_count(product_ref))
    # Mods/rivens AND arcanes live in the upgrades section: owned copies come
    # from the aggregate total regardless of a known/unknown rank breakdown.
    counts_upgrades = is_mod or is_rankable_item(item_dict)
    upgrade_count = int(snapshot.upgrades.get(game_ref, 0)) if counts_upgrades else 0
    if is_blueprint:
        owned_total = bp_count + comp_built
    else:
        owned_total = int(snapshot.available_count(game_ref)) + upgrade_count
    pending_own = bool(game_ref) and game_ref in pending

    # -- item-level labels ---------------------------------------------------------
    lines: list[str] = []
    marks.owned = owned_total > 0
    marks.owned_count = owned_total
    marks.in_foundry = pending_own
    marks.foundry_label = "В кузнице" if pending_own else ""

    if owned_total > 0:
        if is_blueprint:
            if bp_count and comp_built:
                owned_label = f"Уже есть: чертежей {bp_count}, собранных компонентов {comp_built}"
            elif bp_count:
                owned_label = f"Уже есть: {bp_count} шт. (чертёж)"
            else:
                owned_label = f"Уже есть: {comp_built} шт. (собранный компонент)"
        else:
            owned_label = f"Уже есть: {owned_total} шт."
        marks.owned_label = owned_label
        lines.append(owned_label)
    if pending_own:
        lines.append("В кузнице")

    # -- mastery -------------------------------------------------------------------
    if set_row is not None:
        root_item: dict[str, Any] | None = None
        if set_row.get("id"):
            try:
                root_item = catalog.get_item(str(set_row["id"]))
            except Exception:
                root_item = None
        root_tags = _tags(root_item)
        _built, _xp, rank, mastered = _mastery_state(root_ref, root_tags, snapshot)
    else:
        # No set: a reward could still be a built/mastered item itself (future-proof;
        # current no-set rewards are mods, resources and specials -> never mastered).
        _built = 0
        _xp = 0
        rank = 0
        if game_ref and not is_mod and game_ref in snapshot.mastery:
            _built, _xp, rank, mastered = _mastery_state(game_ref, tags, snapshot)
        else:
            mastered = False
    marks.mastered = bool(mastered)
    if mastered:
        marks.mastery_label = f"Освоено (ранг {rank}/{MAX_MASTERY_RANK})"
        lines.append(marks.mastery_label)

    # -- set progress --------------------------------------------------------------
    if set_row is not None:
        set_name = str(set_row.get("ru_name") or "")
        set_slug = str(set_row.get("slug") or "")
        try:
            parts = [p for p in catalog.set_parts(str(set_row["id"]), include_root=False) if not p.get("is_root")]
        except Exception:
            parts = []
        set_total = int(set_row.get("parts_total") or 0) or len(parts)
        built = int(equipment.get(root_ref, 0)) if root_ref else 0

        missing: list[tuple[dict[str, Any], int, int]] = []
        pending_parts: list[dict[str, Any]] = []
        present = 0
        for part in parts:
            part_ref = str(part.get("game_ref") or "")
            part_have = int(snapshot.available_count(part_ref)) if part_ref else 0
            if part_ref and bool(part.get("is_blueprint")):
                try:
                    part_product = catalog.recipe_product(part_ref)
                except Exception:
                    part_product = None
                if part_product is not None:
                    prod_ref = str(part_product.get("product_game_ref") or "")
                    if prod_ref and prod_ref != part_ref and prod_ref != root_ref:
                        part_have += int(snapshot.available_count(prod_ref))
            need = int(part.get("qty_required") or 1)
            part_pending = bool(part_ref) and part_ref in pending
            have_enough = part_have >= need
            if built > 0 or have_enough:
                present += 1
            if built == 0 and not have_enough and not part_pending:
                missing.append((part, need, part_have))
            if built == 0 and not have_enough and part_pending:
                pending_parts.append(part)

        ready_to_craft = built == 0 and not missing and not pending_parts
        set_complete = built > 0 or ready_to_craft
        set_have = set_total if built > 0 else min(present, set_total)

        pending_names = ", ".join(str(p.get("ru_name") or "") for p in pending_parts)
        set_label = ""
        extra_lines: list[str] = []
        if built > 0:
            set_label = "Сет собран (предмет в инвентаре)"
        elif ready_to_craft:
            set_label = "Сет собран: можно крафтить"
        elif not missing and pending_parts:
            set_label = "Сет почти собран; в кузнице: " + pending_names
        else:
            names: list[str] = []
            for part, need, _have in missing:
                name = str(part.get("ru_name") or "")
                if need > 1:
                    name += f" ×{need}"
                names.append(name)
            set_label = f"Не хватает для сета ({len(missing)} из {set_total}): " + ", ".join(names)
            if pending_parts:
                extra_lines.append("В кузнице: " + pending_names)

        marks.set_name = set_name or None
        marks.set_have = int(set_have)
        marks.set_total = int(set_total)
        marks.set_complete = bool(set_complete)
        marks.set_label = set_label
        lines.append(set_label)
        lines.extend(extra_lines)

    marks.summary_lines = lines
    return marks


def aggregate_marks(
    snapshot: InventorySnapshot | None,
    catalog: Any,
    items: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, int]:
    """Aggregate marks over the reward pool (618 items by default).

    Returns counts compatible with the research audit: ``owned`` (items with at
    least one copy), ``in_foundry`` (item itself pending), ``set_complete``,
    ``set_incomplete`` (set has missing parts, nothing pending), ``set_almost``
    (only pending parts missing), ``no_set`` (set_id is NULL), ``mastered``.
    """
    counts = {
        "owned": 0,
        "in_foundry": 0,
        "set_complete": 0,
        "set_incomplete": 0,
        "set_almost": 0,
        "no_set": 0,
        "mastered": 0,
    }
    if catalog is None or snapshot is None:
        return counts
    if items is None:
        try:
            items = catalog.all_rewards()
        except Exception:
            return counts
    for item in items:
        marks = compute_marks(item, snapshot, catalog)
        if marks.owned:
            counts["owned"] += 1
        if marks.in_foundry:
            counts["in_foundry"] += 1
        if marks.mastered:
            counts["mastered"] += 1
        if marks.set_name is None:
            counts["no_set"] += 1
        elif marks.set_complete:
            counts["set_complete"] += 1
        elif marks.set_label.startswith("Не хватает для сета"):
            counts["set_incomplete"] += 1
        else:
            counts["set_almost"] += 1
    return counts
