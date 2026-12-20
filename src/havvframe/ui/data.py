"""Read models for the 0.3.0 user UI: inventory tabs and relic lists (local DB only).

No network here: prices come from ``MarketClient.cached_quote()`` in the pages.
"""
from __future__ import annotations

import re
from typing import Any, Optional

#: Inventory tab key -> (Russian title, SQL WHERE for the joined ``items`` row).
INVENTORY_TABS: list[tuple[str, str]] = [
    ("prime", "Прайм хлам"),
    ("mods", "Моды"),
    ("arcanes", "Мистификаторы"),
    ("items", "Предметы"),
]
INVENTORY_TAB_TITLES = dict(INVENTORY_TABS)

ERA_ORDER = ["Axi", "Neo", "Meso", "Lith", "Requiem", "Vanguard"]
ERA_RU = {
    "Axi": "Акси",
    "Neo": "Нео",
    "Meso": "Мезо",
    "Lith": "Лит",
    "Requiem": "Реквием",
    "Vanguard": "Вангард",
}
RARITY_RU = {"Rare": "Золото", "Uncommon": "Серебро", "Common": "Бронза"}

_PRIME_WHERE = "i.category IN ('prime_blueprint','prime_part')"
_MODS_WHERE = "i.category = 'mod'"
_ARCANES_WHERE = "i.game_ref LIKE '%CosmeticEnhancers%'"
_ITEMS_WHERE = (
    "i.category NOT IN ('prime_blueprint','prime_part','relic','set','mod') "
    "AND i.game_ref NOT LIKE '%CosmeticEnhancers%'"
)


def _row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": r.get("id"),
        "ru_name": r.get("ru_name") or "",
        "slug": r.get("slug"),
        "ducats": r.get("ducats"),
        "category": r.get("category") or "",
        "game_ref": r.get("game_ref") or "",
        "count": int(r.get("cnt") or 0),
    }


def inventory_rows(db: Any, tab: str) -> list[dict[str, Any]]:
    """Owned rows for one Inventory tab (prime junk / mods / arcanes / items)."""
    if tab in ("mods", "arcanes"):
        where = _MODS_WHERE if tab == "mods" else _ARCANES_WHERE
        rows = db.query(
            "SELECT i.id, i.ru_name, i.slug, i.ducats, i.category, i.game_ref, "
            "MAX(u.item_count) AS cnt "
            "FROM inventory_upgrades u JOIN items i ON i.game_ref = u.game_ref "
            f"WHERE {where} GROUP BY i.id ORDER BY cnt DESC, i.ru_name"
        )
    else:
        where = _PRIME_WHERE if tab == "prime" else _ITEMS_WHERE
        rows = db.query(
            "SELECT i.id, i.ru_name, i.slug, i.ducats, i.category, i.game_ref, "
            "MAX(s.item_count) AS cnt "
            "FROM inventory_stacks s JOIN items i ON i.game_ref = s.game_ref "
            f"WHERE {where} GROUP BY i.id ORDER BY cnt DESC, i.ru_name"
        )
    return [_row(r) for r in rows]


def relic_data(db: Any) -> list[dict[str, Any]]:
    """All base relics (840) with their rewards (item id, rarity, chance).

    The reward table is per refinement tier; the Intact variant is used as the
    canonical reward set (all tiers share the same drop list).
    """
    bases = db.query(
        "SELECT base_name, era, code, MAX(vaulted) AS vaulted "
        "FROM relics GROUP BY base_name, era, code"
    )
    uid_by_base: dict[str, str] = {}
    uid_to_base: dict[str, str] = {}
    for r in db.query("SELECT base_name, uid, tier FROM relics"):
        uid_to_base[r["uid"]] = r["base_name"]
        if r.get("tier") == "Intact":
            uid_by_base.setdefault(r["base_name"], r["uid"])
    rewards_by_uid: dict[str, list[dict[str, Any]]] = {}
    for r in db.query(
        "SELECT rr.relic_uid, rr.item_id, rr.rarity, rr.chance, i.ru_name, i.slug "
        "FROM relic_rewards rr LEFT JOIN items i ON i.id = rr.item_id"
    ):
        rewards_by_uid.setdefault(r["relic_uid"], []).append(
            {
                "item_id": r["item_id"],
                "ru_name": r.get("ru_name") or "",
                "slug": r.get("slug"),
                "rarity": r.get("rarity") or "",
                "chance": r.get("chance"),
            }
        )
    out: list[dict[str, Any]] = []
    for b in bases:
        base = b["base_name"]
        uid = uid_by_base.get(base)
        out.append(
            {
                "base_name": base,
                "era": b.get("era") or "",
                "code": b.get("code") or "",
                "vaulted": bool(b.get("vaulted")),
                "uid": uid,
                "rewards": rewards_by_uid.get(uid or "", []),
                "owned": 0,
                "tiers": {},
            }
        )
    out.sort(key=lambda r: (ERA_ORDER.index(r["era"]) if r["era"] in ERA_ORDER else 99, r["base_name"]))
    return out


def apply_owned(relics: list[dict[str, Any]], relic_counts: dict[str, int], db: Any = None) -> None:
    """Fill ``owned`` / ``tiers`` from the inventory snapshot's uid -> count map."""
    if not relic_counts:
        return
    uid_to_base: dict[str, str] = {}
    uid_to_tier: dict[str, str] = {}
    if db is not None:
        try:
            for r in db.query("SELECT uid, base_name, tier FROM relics"):
                uid_to_base[r["uid"]] = r["base_name"]
                uid_to_tier[r["uid"]] = r.get("tier") or ""
        except Exception:
            pass
    by_base = {r["base_name"]: r for r in relics}
    for uid, cnt in relic_counts.items():
        base = uid_to_base.get(uid)
        if base is None or base not in by_base:
            continue
        row = by_base[base]
        row["owned"] = int(row["owned"]) + int(cnt)
        tier = uid_to_tier.get(uid, "")
        if tier:
            row["tiers"][tier] = int(row["tiers"].get(tier, 0)) + int(cnt)


def relic_prices(relic: dict[str, Any], cached_quote: Any) -> dict[str, Optional[float]]:
    """gold / silver / bronze (max price of that rarity) and the average over rewards."""
    gold: Optional[float] = None
    silver: Optional[float] = None
    bronze: Optional[float] = None
    prices: list[float] = []
    for rw in relic.get("rewards") or []:
        iid = rw.get("item_id")
        if not iid:
            continue
        try:
            q = cached_quote(iid)
        except Exception:
            q = None
        if q is None or getattr(q, "platinum", None) is None:
            continue
        p = float(q.platinum)
        prices.append(p)
        rar = rw.get("rarity")
        if rar == "Rare":
            gold = p if gold is None else max(gold, p)
        elif rar == "Uncommon":
            silver = p if silver is None else max(silver, p)
        elif rar == "Common":
            bronze = p if bronze is None else max(bronze, p)
    avg = round(sum(prices) / len(prices), 1) if prices else None
    return {"gold": gold, "silver": silver, "bronze": bronze, "avg": avg, "have": len(prices)}


# --------------------------------------------------------------------------- player
_NAME_RE = re.compile(r"Player name is ([^\s]+)")
_NAME_CACHE: dict[str, Any] = {"key": None, "name": ""}


def player_name() -> str:
    """Nickname from the local EE.log (``Have player and loadout! Player name is X``).

    Cached by (path, mtime) — the log can be several MB.  Returns "" when the
    game has not written the line yet.
    """
    try:
        from ..core.paths import ee_log_path

        path = ee_log_path()
        key = (str(path), path.stat().st_mtime)
        if _NAME_CACHE.get("key") != key:
            text = path.read_text(encoding="utf-8", errors="replace")
            found = _NAME_RE.findall(text)
            name = ""
            if found:
                name = found[-1].strip()
                name = re.sub(r"[^0-9A-Za-z_\-.]+$", "", name) or name
            _NAME_CACHE["key"] = key
            _NAME_CACHE["name"] = name
        return str(_NAME_CACHE.get("name") or "")
    except Exception:
        return ""


def prime_collection(db: Any, summary: dict[str, Any]) -> tuple[int, int]:
    """(собрано сетов, всего сетов) — for the profile popover progress bar."""
    total = 0
    try:
        row = db.query_one("SELECT COUNT(*) AS c FROM sets")
        total = int(row.get("c") or 0) if row else 0
    except Exception:
        total = 0
    done = int((summary.get("rewards") or {}).get("set_complete") or 0)
    return done, total
