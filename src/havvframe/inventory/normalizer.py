"""Normalize a raw Warframe inventory payload into an :class:`InventorySnapshot`.

The payload is the JSON returned by ``inventory.php`` / stored by AlecaFrame (and
also re-exported by importers).  Two shapes are accepted:

* a raw inventory object (192 top-level keys: ``Suits``, ``MiscItems``, ``Recipes``,
  ``XPInfo``, ``PendingRecipes``, ...);
* an AlecaFrame envelope ``{"InventoryJson": "<nested raw JSON string>", ...}``
  (also tolerates ``InventoryJson`` already being a dict).

``normalize_payload(obj, source, *, catalog=None, now=None)`` returns
``(InventorySnapshot, raw_inventory_dict)``.  The normalizer never mutates its input
and never logs payload data.  Unknown sections, unknown ``ItemType`` refs and
malformed rows are ignored; nothing raises except a structurally invalid payload
(:class:`InventoryFormatError`).

Mapping rules (docs/research/market-data.md §6.1-6.2):

* ``MiscItems``, ``Recipes``, ``Consumables``, ``LevelKeys``, ``FlavourItems``,
  ``FusionTreasures``, ``CrewShipAmmo`` -> ``stacks`` (``game_ref -> count``);
* 25 built-item sections (``Suits``, ``LongGuns``, ``Pistols``, ``Melee``, ...) ->
  ``equipment`` (``game_ref -> instance count``);
* ``XPInfo`` -> ``mastery`` (``game_ref -> xp``);
* ``PendingRecipes`` -> ``pending`` (blueprint ``game_ref -> completion_ms``) and
  ``pending_counts`` (blueprint ``game_ref -> number of rows``: every foundry row
  reserves one copy, regardless of whether its completion date has passed);
* ``Upgrades`` (instances) + ``RawUpgrades`` (stacks) -> ``upgrades``
  (``game_ref -> total count``);
* relic refs in any stack section (``.../Projections/...``) are also mirrored into
  ``relic_counts`` (``relic uid -> count``, all refinement tiers);
* ``RegularCredits`` -> ``credits``; ``PremiumCredits`` + ``PremiumCreditsFree`` ->
  ``platinum``; the ``PrimeBucks`` stack -> ``ducats``;
* ``LastInventorySync.$oid`` -> ``last_sync``.

``unmapped`` is the number of distinct inventory refs unknown to the catalog; it is
filled in only when a ``catalog`` is passed (the service always passes one).
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from typing import Any, Iterator, Mapping, NamedTuple

from ..core.models import InventorySnapshot
from ..core.catalog import normalize_game_ref

__all__ = [
    "InventoryFormatError",
    "STACK_SECTIONS",
    "EQUIPMENT_SECTIONS",
    "FULL_INVENTORY_SECTIONS",
    "PRIME_BUCKS_REF",
    "StackRow",
    "EquipmentRow",
    "PendingRow",
    "normalize_payload",
    "unwrap_inventory",
    "is_inventory_payload",
    "is_relic_ref",
    "is_upgrade_ref",
    "parse_completion_ms",
    "iter_stack_rows",
    "aggregate_stacks",
    "stack_sections",
    "iter_equipment_rows",
    "aggregate_equipment",
    "iter_pending_rows",
    "aggregate_upgrades",
    "upgrade_level",
    "aggregate_upgrade_levels",
    "count_unmapped",
    "missing_inventory_sections",
    "is_complete_inventory_payload",
]

#: Stack-like sections (``{ItemType, ItemCount}`` rows).  Matches the research
#: audit: 586 + 258 + 53 + 2 + 124 + 0 + 3 = 1026 unique refs on the real snapshot.
STACK_SECTIONS: tuple[str, ...] = (
    "MiscItems",
    "Recipes",
    "Consumables",
    "LevelKeys",
    "FlavourItems",
    "FusionTreasures",
    "CrewShipAmmo",
)

#: Built / equipped item sections (``{ItemType, ItemId, XP, ...}`` rows).
EQUIPMENT_SECTIONS: tuple[str, ...] = (
    "Suits",
    "LongGuns",
    "Pistols",
    "Melee",
    "Sentinels",
    "SentinelWeapons",
    "SpaceSuits",
    "SpaceGuns",
    "SpaceMelee",
    "MechSuits",
    "SpecialItems",
    "OperatorAmps",
    "OperatorSuits",
    "CrewShips",
    "CrewShipHarnesses",
    "CrewShipWeapons",
    "CrewShipSalvagedWeapons",
    "DataKnives",
    "DrifterMelee",
    "Horses",
    "KubrowPets",
    "MoaPets",
    "Scoops",
    "Ships",
    "Motorcycles",
)

#: Stack ref of the ducat currency.
PRIME_BUCKS_REF = "/Lotus/Types/Items/MiscItems/PrimeBucks"

#: Keys that identify a payload as a Warframe inventory (used by :func:`is_inventory_payload`).
_INVENTORY_MARKER_KEYS = frozenset(
    {"LastInventorySync", "Suits", "LongGuns", "MiscItems", "Recipes", "XPInfo",
     "PendingRecipes", "Upgrades", "RawUpgrades", "InventoryJson"}
)

#: Sections a full AlecaFrame inventory always carries (present even when empty).
#: A payload missing any of them is treated as partial: it may seed an empty
#: inventory but must never replace existing sections with "absent = empty".
FULL_INVENTORY_SECTIONS: tuple[str, ...] = (
    STACK_SECTIONS + EQUIPMENT_SECTIONS
    + ("XPInfo", "PendingRecipes", "Upgrades", "RawUpgrades")
)


def missing_inventory_sections(raw: Mapping[str, Any]) -> list[str]:
    """Names of the :data:`FULL_INVENTORY_SECTIONS` absent from ``raw``."""
    return [section for section in FULL_INVENTORY_SECTIONS if section not in raw]


def is_complete_inventory_payload(raw: Mapping[str, Any]) -> bool:
    """True when ``raw`` carries every canonical inventory section."""
    return not missing_inventory_sections(raw)


class InventoryFormatError(ValueError):
    """The payload is not a recognizable inventory object (safe to show: no PII)."""


class StackRow(NamedTuple):
    game_ref: str
    section: str
    count: int


class EquipmentRow(NamedTuple):
    game_ref: str
    instance_id: str
    section: str
    xp: int


class PendingRow(NamedTuple):
    recipe_game_ref: str
    instance_id: str
    completion_ms: int | None


# ---------------------------------------------------------------------------
# primitive coercion helpers (tolerant: never raise on weird values)
# ---------------------------------------------------------------------------
def _optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return int(value) if isinstance(value, bool) else None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            return int(s)
        except ValueError:
            try:
                f = float(s)
            except ValueError:
                return None
            return int(f) if math.isfinite(f) else None
    return None


def _as_int(value: Any, default: int = 0) -> int:
    parsed = _optional_int(value)
    return default if parsed is None else parsed


def _clean_ref(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    s = value.strip()
    return s or None


def _extract_oid(value: Any) -> str:
    """Extract a Mongo-style ``{"$oid": "..."}`` id (tolerates a plain string)."""
    if isinstance(value, Mapping):
        oid = value.get("$oid")
        return oid.strip() if isinstance(oid, str) and oid.strip() else ""
    if isinstance(value, str):
        return value.strip()
    return ""


def _extract_last_sync(raw: Mapping[str, Any]) -> str | None:
    value = raw.get("LastInventorySync")
    if isinstance(value, Mapping):
        oid = value.get("$oid")
        if isinstance(oid, str) and oid.strip():
            return oid.strip()
        return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def is_relic_ref(ref: Any) -> bool:
    """True for relic inventory refs (``/Lotus/Types/Game/Projections/...``)."""
    return isinstance(ref, str) and "/projections/" in ref.lower()


def is_upgrade_ref(ref: Any, item: Mapping[str, Any] | None = None) -> bool:
    """True when a ref normalizes into the ``upgrades`` snapshot section.

    ``Upgrades`` (instances) and ``RawUpgrades`` (stacks) hold mods, arcanes and
    lenses; their ``ItemType`` paths live under ``/Lotus/Upgrades/`` after
    :func:`normalize_game_ref` (which also strips ``/StoreItems/``).  A catalog
    item tagged/categorised as a mod or riven is also an upgrade even when its
    historical ref uses another tree (e.g. ``...AugmentCard``).  Every other
    inventory tree (``/Lotus/Types/...`` resources, blueprints, parts) is a stack.
    In the shipped catalog the only ``relic_rewards`` refs under this prefix are
    the 8 Requiem mods; the remaining reward refs are prime parts/blueprints,
    Forma blueprints and resources (all stack), none normalize to equipment.
    """
    if normalize_game_ref(ref).startswith("/Lotus/Upgrades/"):
        return True
    if not isinstance(item, Mapping):
        return False
    if str(item.get("category") or "") in ("mod", "riven"):
        return True
    tags = item.get("tags")
    if isinstance(tags, (list, tuple, set)):
        return any(str(t) in ("mod", "riven") for t in tags)
    return False


def parse_completion_ms(value: Any) -> int | None:
    """Parse ``PendingRecipes[].CompletionDate`` into epoch milliseconds.

    Handles the BSON-ish shapes ``{"$date": {"$numberLong": "1700000000000"}}``,
    ``{"$date": 1700000000000}``, a plain number/string, and ISO-8601 strings
    (``2026-12-20T03:15:39.123Z`` -> epoch ms, naive timestamps treated as UTC).
    Returns ``None`` when the value cannot be interpreted.
    """
    if value is None:
        return None
    if isinstance(value, Mapping):
        date = value.get("$date", value)
        if isinstance(date, Mapping):
            number = date.get("$numberLong")
            if number is not None:
                return _optional_int(number)
            return None
        if isinstance(date, (int, float)) and not isinstance(date, bool):
            return int(date) if math.isfinite(float(date)) else None
        if isinstance(date, str):
            return parse_completion_ms(date)
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if math.isfinite(float(value)) else None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            return int(s)
        except ValueError:
            pass
        try:
            parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1000)
    return None


# ---------------------------------------------------------------------------
# JSON envelope handling
# ---------------------------------------------------------------------------
def _coerce_json(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        try:
            value = bytes(value).decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise InventoryFormatError("inventory payload is not valid UTF-8") from exc
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, ValueError) as exc:
            raise InventoryFormatError("inventory payload is not valid JSON") from exc
    return value


def unwrap_inventory(obj: Any) -> dict[str, Any]:
    """Return the raw inventory dict, unwrapping an ``InventoryJson`` envelope.

    Raises :class:`InventoryFormatError` for non-object payloads and for envelopes
    whose ``InventoryJson`` is not valid JSON / not an object.  Error messages never
    include payload content.
    """
    value = _coerce_json(obj)
    if not isinstance(value, Mapping):
        raise InventoryFormatError("inventory payload must be a JSON object")
    if "InventoryJson" in value:
        inner = value["InventoryJson"]
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except (json.JSONDecodeError, ValueError) as exc:
                raise InventoryFormatError("InventoryJson field is not valid JSON") from exc
        if not isinstance(inner, Mapping):
            raise InventoryFormatError("InventoryJson must decode to a JSON object")
        return dict(inner)
    return dict(value)


def is_inventory_payload(obj: Any) -> bool:
    """Best-effort check that ``obj`` is a Warframe inventory payload (never raises)."""
    try:
        raw = unwrap_inventory(obj)
    except InventoryFormatError:
        return False
    return bool(set(raw.keys()) & _INVENTORY_MARKER_KEYS)


# ---------------------------------------------------------------------------
# section iterators (shared by the normalizer and InventoryService)
# ---------------------------------------------------------------------------
def iter_stack_rows(raw: Mapping[str, Any]) -> Iterator[StackRow]:
    """Yield ``(game_ref, section, count)`` for every valid stack row."""
    for section in STACK_SECTIONS:
        rows = raw.get(section)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            ref = _clean_ref(row.get("ItemType"))
            if not ref:
                continue
            if "ItemCount" in row:
                count = _as_int(row.get("ItemCount"), 1)
            else:
                count = 1
            if count < 0:
                count = 0
            yield StackRow(ref, section, count)


def aggregate_stacks(raw: Mapping[str, Any]) -> dict[str, int]:
    """Sum stack counts per game ref across all stack sections (zero counts kept)."""
    out: dict[str, int] = {}
    for row in iter_stack_rows(raw):
        out[row.game_ref] = out.get(row.game_ref, 0) + row.count
    return out


def stack_sections(raw: Mapping[str, Any]) -> dict[str, list[str]]:
    """Map each stack game ref to the sorted list of sections it came from."""
    out: dict[str, set[str]] = {}
    for row in iter_stack_rows(raw):
        out.setdefault(row.game_ref, set()).add(row.section)
    return {ref: sorted(sections) for ref, sections in out.items()}


def iter_equipment_rows(raw: Mapping[str, Any]) -> Iterator[EquipmentRow]:
    """Yield built-item rows; ``instance_id`` is unique per ``(game_ref, row)``."""
    seen: set[tuple[str, str]] = set()
    for section in EQUIPMENT_SECTIONS:
        rows = raw.get(section)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            ref = _clean_ref(row.get("ItemType"))
            if not ref:
                continue
            iid = _extract_oid(row.get("ItemId"))
            if not iid:
                iid = "__row"
            if (ref, iid) in seen:
                n = 1
                while (ref, f"{iid}#{n}") in seen:
                    n += 1
                iid = f"{iid}#{n}"
            seen.add((ref, iid))
            yield EquipmentRow(ref, iid, section, _as_int(row.get("XP", 0), 0))


def aggregate_equipment(raw: Mapping[str, Any]) -> dict[str, int]:
    """Count built instances per game ref (sum = number of equipment rows)."""
    out: dict[str, int] = {}
    for row in iter_equipment_rows(raw):
        out[row.game_ref] = out.get(row.game_ref, 0) + 1
    return out


def iter_pending_rows(raw: Mapping[str, Any]) -> Iterator[PendingRow]:
    """Yield foundry queue rows (``ItemType`` is the blueprint game ref)."""
    rows = raw.get("PendingRecipes")
    if not isinstance(rows, list):
        return
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        ref = _clean_ref(row.get("ItemType"))
        if not ref:
            continue
        yield PendingRow(ref, _extract_oid(row.get("ItemId")), parse_completion_ms(row.get("CompletionDate")))


def aggregate_upgrades(raw: Mapping[str, Any]) -> dict[tuple[str, str], int]:
    """Aggregate upgrade instances per ``(game_ref, source)``.

    ``Upgrades`` rows are single instances (+1 each); ``RawUpgrades`` rows are stacks
    (``ItemCount``, default 1).  Both sources are kept separate for the
    ``inventory_upgrades`` table; the snapshot sums them per ref.
    """
    out: dict[tuple[str, str], int] = {}
    upgrades = raw.get("Upgrades")
    if isinstance(upgrades, list):
        for row in upgrades:
            if not isinstance(row, Mapping):
                continue
            ref = _clean_ref(row.get("ItemType"))
            if not ref:
                continue
            key = (ref, "Upgrades")
            out[key] = out.get(key, 0) + 1
    raw_upgrades = raw.get("RawUpgrades")
    if isinstance(raw_upgrades, list):
        for row in raw_upgrades:
            if not isinstance(row, Mapping):
                continue
            ref = _clean_ref(row.get("ItemType"))
            if not ref:
                continue
            count = _as_int(row.get("ItemCount"), 1) if "ItemCount" in row else 1
            if count <= 0:
                continue
            key = (ref, "RawUpgrades")
            out[key] = out.get(key, 0) + count
    return out


def upgrade_level(row: Mapping[str, Any]) -> int:
    """Rank/level of an ``Upgrades`` instance from ``UpgradeFingerprint`` (0.3.14).

    Observed shape: ``'{"lvl":5}'`` (a JSON string; an already-decoded dict is
    accepted too).  Missing/unreadable fingerprint = 0 (unranked).  Arcanes use
    lvl 0..5, mods 0..10 — used for the arcane rank badge and «По уровню прокачки».
    """
    fp = row.get("UpgradeFingerprint")
    if isinstance(fp, str):
        try:
            fp = json.loads(fp)
        except (TypeError, ValueError):
            return 0
    if not isinstance(fp, Mapping):
        return 0
    try:
        lvl = int(fp.get("lvl"))
    except (TypeError, ValueError):
        return 0
    return max(0, lvl)


def aggregate_upgrade_levels(raw: Mapping[str, Any]) -> dict[tuple[str, str, int], int]:
    """Aggregate upgrade instances per ``(game_ref, source, level)`` (0.3.14).

    ``Upgrades`` rows are single instances with an ``UpgradeFingerprint`` level
    (arcane/mod rank); ``RawUpgrades`` are stacks of unranked (level 0) copies.
    Counts add up to :func:`aggregate_upgrades` per ``(game_ref, source)``.
    """
    out: dict[tuple[str, str, int], int] = {}
    upgrades = raw.get("Upgrades")
    if isinstance(upgrades, list):
        for row in upgrades:
            if not isinstance(row, Mapping):
                continue
            ref = _clean_ref(row.get("ItemType"))
            if not ref:
                continue
            key = (ref, "Upgrades", upgrade_level(row))
            out[key] = out.get(key, 0) + 1
    raw_upgrades = raw.get("RawUpgrades")
    if isinstance(raw_upgrades, list):
        for row in raw_upgrades:
            if not isinstance(row, Mapping):
                continue
            ref = _clean_ref(row.get("ItemType"))
            if not ref:
                continue
            count = _as_int(row.get("ItemCount"), 1) if "ItemCount" in row else 1
            if count <= 0:
                continue
            key = (ref, "RawUpgrades", 0)
            out[key] = out.get(key, 0) + count
    return out


_MASTERY_FRAME_MARKERS = (
    "/Powersuits/",
    "/Types/Sentinels/",
    "/Types/Friendly/",
    "/Types/Game/",
    "/Types/Vehicles/",
    "/Types/NeutralCreatures/",
)


def estimate_mastery_xp(raw: Mapping[str, Any]) -> int | None:
    """Estimate total Mastery points from the raw save (0.3.6 profile progress).

    Warframe has no "mastery XP" field: it is derived from item ranks (100 per rank
    for weapons, 200 for Warframes/companions; rank from XP) plus 1,500 per
    Railjack/Drifter Intrinsics rank.  Star-chart nodes and junctions are not in
    the AlecaFrame payload, so this is an estimate (the UI shows "≈").
    """
    xp_info = raw.get("XPInfo") or []
    skills = raw.get("PlayerSkills") or {}
    if not isinstance(xp_info, (list, tuple)) and not isinstance(skills, Mapping):
        return None
    if not xp_info and not skills:
        return None
    total = 0
    if isinstance(xp_info, (list, tuple)):
        for row in xp_info:
            if not isinstance(row, Mapping):
                continue
            path = str(row.get("ItemType") or "")
            try:
                xp = int(row.get("XP") or 0)
            except (TypeError, ValueError):
                xp = 0
            if xp <= 0:
                continue
            frame_like = any(marker in path for marker in _MASTERY_FRAME_MARKERS)
            per_rank = 200 if frame_like else 100
            divisor = 1000 if frame_like else 500
            rank = min(30, math.isqrt(xp // divisor))
            total += rank * per_rank
    intrinsics = 0
    if isinstance(skills, Mapping):
        for key, value in skills.items():
            if (
                str(key).startswith("LPS_")
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            ):
                intrinsics += int(value)
    total += intrinsics * 1500
    return int(total)


def count_unmapped(snapshot: InventorySnapshot, catalog: Any) -> int:
    """Number of distinct inventory refs unknown to the catalog (needs ``Catalog``)."""
    refs = (
        set(snapshot.stacks)
        | set(snapshot.equipment)
        | set(snapshot.pending)
        | set(snapshot.upgrades)
        | set(snapshot.relic_counts)
    )
    unmapped = 0
    for ref in refs:
        try:
            known = bool(catalog.knows_ref(ref))
        except Exception:
            known = False
        if not known:
            unmapped += 1
    return unmapped


# ---------------------------------------------------------------------------
# main entry point
# ---------------------------------------------------------------------------
def normalize_payload(
    obj: Any,
    source: str = "unknown",
    *,
    catalog: Any = None,
    now: int | None = None,
    complete: bool | None = None,
) -> tuple[InventorySnapshot, dict[str, Any]]:
    """Normalize a raw inventory payload or ``InventoryJson`` envelope.

    Parameters
    ----------
    obj:
        ``dict`` raw inventory, ``dict`` envelope with ``InventoryJson`` (string or
        dict), or JSON text / UTF-8 bytes of either.
    source:
        Origin label stored in ``InventorySnapshot.source`` (e.g. ``"alecaframe"``,
        ``"proxy"``, ``"import"``, ``"json"``).  Purely informational.
    catalog:
        Optional :class:`havvframe.core.catalog.Catalog`; when given, the snapshot's
        ``unmapped`` counter is filled in (number of distinct refs unknown to the
        catalog).
    now:
        Unix seconds for ``fetched_at`` (defaults to the current time; tests may pin
        it).
    complete:
        Explicit completeness flag.  When omitted the snapshot is complete only if
        ``raw`` carries every :data:`FULL_INVENTORY_SECTIONS` key (so a fragment
        with just ``MiscItems`` is flagged partial and cannot replace inventory).

    Returns
    -------
    (snapshot, raw_inventory_dict)
        ``raw_inventory_dict`` is the inner raw inventory mapping (envelope unwrapped),
        suitable for :meth:`InventoryService.apply_payload`-style table writes via the
        section iterators above.
    """
    raw = unwrap_inventory(obj)
    snapshot = InventorySnapshot()
    snapshot.complete = (
        is_complete_inventory_payload(raw) if complete is None else bool(complete)
    )
    snapshot.source = str(source) if source else "unknown"
    snapshot.fetched_at = int(now) if now is not None else int(time.time())
    snapshot.last_sync = _extract_last_sync(raw)

    snapshot.stacks = aggregate_stacks(raw)
    snapshot.equipment = aggregate_equipment(raw)

    mastery: dict[str, int] = {}
    xp_rows = raw.get("XPInfo")
    if isinstance(xp_rows, list):
        for row in xp_rows:
            if not isinstance(row, Mapping):
                continue
            ref = _clean_ref(row.get("ItemType"))
            if not ref:
                continue
            xp = _as_int(row.get("XP", 0), 0)
            previous = mastery.get(ref)
            if previous is None or xp > previous:
                mastery[ref] = xp
    snapshot.mastery = mastery

    pending: dict[str, int] = {}
    pending_counts: dict[str, int] = {}
    for row in iter_pending_rows(raw):
        pending[row.recipe_game_ref] = int(row.completion_ms) if row.completion_ms is not None else 0
        pending_counts[row.recipe_game_ref] = pending_counts.get(row.recipe_game_ref, 0) + 1
    snapshot.pending = pending
    snapshot.pending_counts = pending_counts

    upgrades: dict[str, int] = {}
    for (ref, _source), count in aggregate_upgrades(raw).items():
        upgrades[ref] = upgrades.get(ref, 0) + count
    snapshot.upgrades = upgrades
    # Exact per-rank breakdown (UpgradeFingerprint lvl; RawUpgrades are rank 0).
    # Same rule as aggregate_upgrade_levels: missing/broken fingerprint = level 0.
    levels: dict[str, dict[int, int]] = {}
    for (ref, _source, level), count in aggregate_upgrade_levels(raw).items():
        if count <= 0:
            continue
        by_level = levels.setdefault(ref, {})
        by_rank = int(level)
        by_level[by_rank] = by_level.get(by_rank, 0) + int(count)
    snapshot.upgrade_levels = levels

    snapshot.relic_counts = {ref: count for ref, count in snapshot.stacks.items() if is_relic_ref(ref)}

    snapshot.credits = _optional_int(raw.get("RegularCredits"))
    premium = _optional_int(raw.get("PremiumCredits"))
    premium_free = _optional_int(raw.get("PremiumCreditsFree"))
    premium_parts = [v for v in (premium, premium_free) if v is not None]
    snapshot.platinum = sum(premium_parts) if premium_parts else None
    if any(section in raw for section in STACK_SECTIONS):
        snapshot.ducats = int(snapshot.stacks.get(PRIME_BUCKS_REF, 0))
    else:
        snapshot.ducats = None
    snapshot.player_level = _optional_int(raw.get("PlayerLevel"))
    snapshot.endo = _optional_int(raw.get("FusionPoints"))
    snapshot.mastery_xp = estimate_mastery_xp(raw)
    snapshot.avatar_id = str(raw.get("ActiveAvatarImageType") or "").strip() or None

    if catalog is not None:
        snapshot.unmapped = count_unmapped(snapshot, catalog)
    return snapshot, raw
