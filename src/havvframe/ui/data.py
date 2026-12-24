"""Read models for the 0.3.0 user UI: inventory tabs and relic lists (local DB only).

No network here: prices come from ``MarketClient.cached_quote()`` in the pages.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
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
#: Mod rarity tags (WFM item tags), best first — the «По редкости» sort order.
MOD_RARITY_ORDER: dict[str, int] = {
    "legendary": 0,
    "rare": 1,
    "uncommon": 2,
    "common": 3,
}

_PRIME_WHERE = "i.category IN ('prime_blueprint','prime_part')"
_MODS_WHERE = "i.category IN ('mod','riven')"
# Arcanes (CosmeticEnhancers) — but «Peculiar» mods are real mods: exclude category 'mod'.
_ARCANES_WHERE = "i.game_ref LIKE '%CosmeticEnhancers%' AND i.category <> 'mod'"
_ITEMS_WHERE = (
    "i.category NOT IN ('prime_blueprint','prime_part','relic','set','mod') "
    "AND i.game_ref NOT LIKE '%CosmeticEnhancers%'"
)


def item_tags(row: Any) -> list[str]:
    """Catalog tags of an inventory row: reuse parsed ``tags`` or parse ``tags_json``."""
    if not isinstance(row, Mapping):
        return []
    tags = row.get("tags")
    if isinstance(tags, (list, tuple, set)):
        return [str(t) for t in tags]
    raw = row.get("tags_json")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return []
        if isinstance(parsed, (list, tuple)):
            return [str(t) for t in parsed]
    return []


def item_rarity(row: Any) -> str:
    """Mod rarity from catalog tags: legendary / rare / uncommon / common, else ``""``."""
    return _rarity_from_tags(item_tags(row))


def _rarity_from_tags(tags: list[str]) -> str:
    for tag in tags:
        low = str(tag).strip().lower()
        if low in MOD_RARITY_ORDER:
            return low
    return ""


def _row(r: dict[str, Any]) -> dict[str, Any]:
    tags = item_tags(r)
    return {
        "id": r.get("id"),
        "ru_name": r.get("ru_name") or "",
        "slug": r.get("slug"),
        "ducats": r.get("ducats"),
        "category": r.get("category") or "",
        "game_ref": r.get("game_ref") or "",
        "count": int(r.get("cnt") or 0),
        "icon": r.get("icon") or "",
        "thumb": r.get("thumb") or "",
        "sub_icon": r.get("sub_icon") or "",
        "tags": tags,
        "rarity": _rarity_from_tags(tags),
    }


def _table_exists(db: Any, name: str) -> bool:
    try:
        return (
            db.query_one(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
            )
            is not None
        )
    except Exception:  # noqa: BLE001 - legacy / test doubles may lack query_one
        return False


def _query_with_tags(db: Any, sql: str) -> list[dict[str, Any]]:
    """Run an inventory query, tolerating old/test DBs whose ``items`` lack ``tags_json``."""
    try:
        return db.query(sql)
    except Exception as exc:  # noqa: BLE001 - sqlite3.OperationalError or a test double
        if "tags_json" not in str(exc).lower():
            raise
        return db.query(sql.replace(" i.tags_json,", "", 1))


def inventory_rows(db: Any, tab: str, *, mode: str = "alecaframe") -> list[dict[str, Any]]:
    """Owned rows for one Inventory tab (prime junk / mods / arcanes / items).

    ``mode="ledgerx"`` reads the live LedgerX book (``ledger_state``) instead of the
    AlecaFrame/import archive in ``inventory_*``.  Upgrade ranks come only from
    ``ledger_upgrade_ranks`` (the archive's ``inventory_upgrade_levels`` must never
    leak into this view).  A ref with an aggregate count but no rank rows has an
    unknown breakdown (``ranks_known=False``), never an assumed rank 0.
    """
    ledgerx = str(mode or "").lower() == "ledgerx"
    if ledgerx and not _table_exists(db, "ledger_state"):
        return []
    if tab in ("mods", "arcanes"):
        where = _MODS_WHERE if tab == "mods" else _ARCANES_WHERE
        if ledgerx:
            rows = _query_with_tags(
                db,
                "SELECT i.id, i.ru_name, i.slug, i.ducats, i.category, i.game_ref, i.icon, i.thumb, i.sub_icon, i.tags_json, "
                "SUM(u.qty) AS cnt "
                "FROM ledger_state u JOIN items i ON i.game_ref = u.ref "
                f"WHERE u.section = 'upgrade' AND {where} "
                "GROUP BY i.id ORDER BY cnt DESC, i.ru_name"
            )
        else:
            rows = _query_with_tags(
                db,
                "SELECT i.id, i.ru_name, i.slug, i.ducats, i.category, i.game_ref, i.icon, i.thumb, i.sub_icon, i.tags_json, "
                "SUM(u.item_count) AS cnt "
                "FROM inventory_upgrades u JOIN items i ON i.game_ref = u.game_ref "
                f"WHERE {where} GROUP BY i.id ORDER BY cnt DESC, i.ru_name"
            )
    else:
        where = _PRIME_WHERE if tab == "prime" else _ITEMS_WHERE
        # Available copies = raw stack minus the foundry rows reserving that ref.
        # inventory_pending_counts is the multiplicity-aware source; an old DB (or a
        # test double) without it falls back to counting inventory_pending rows.
        if ledgerx:
            stack_src = (
                "(SELECT ref AS game_ref, qty AS item_count FROM ledger_state "
                "WHERE section = 'stack')"
            )
            counts_src = (
                "(SELECT ref AS recipe_game_ref, qty AS item_count FROM ledger_state "
                "WHERE section = 'pending_count')"
            )
            pending_src = (
                "(SELECT ref AS recipe_game_ref FROM ledger_state WHERE section = 'pending')"
            )
            has_counts = has_pending = True
        else:
            stack_src = "inventory_stacks"
            counts_src = "inventory_pending_counts"
            pending_src = "inventory_pending"
            has_counts = _table_exists(db, "inventory_pending_counts")
            has_pending = _table_exists(db, "inventory_pending")
        joins: list[str] = []
        reserved = "0"
        if has_counts:
            joins.append(f"LEFT JOIN {counts_src} p ON p.recipe_game_ref = s.game_ref")
            reserved = "COALESCE(p.item_count, 0)"
        if has_pending:
            joins.append(
                f"LEFT JOIN (SELECT recipe_game_ref, COUNT(*) AS n FROM {pending_src} "
                "GROUP BY recipe_game_ref) lp ON lp.recipe_game_ref = s.game_ref"
            )
            if reserved == "0":
                reserved = "COALESCE(lp.n, 0)"
            else:
                reserved = f"COALESCE(NULLIF({reserved}, 0), lp.n, 0)"
        rows = db.query(
            "SELECT i.id, i.ru_name, i.slug, i.ducats, i.category, i.game_ref, i.icon, i.thumb, i.sub_icon, "
            f"SUM(MAX(s.item_count - {reserved}, 0)) AS cnt "
            f"FROM {stack_src} s JOIN items i ON i.game_ref = s.game_ref "
            + " ".join(joins)
            + f" WHERE {where} GROUP BY i.id HAVING cnt > 0 ORDER BY cnt DESC, i.ru_name"
        )
    out = [_row(r) for r in rows]
    if tab == "items":
        # leftovers held in the upgrades tables (e.g. an augment blueprint that
        # AlecaFrame stores in Upgrades, category 'prime_part') — merge by id.
        if ledgerx:
            extra = db.query(
                "SELECT i.id, i.ru_name, i.slug, i.ducats, i.category, i.game_ref, i.icon, i.thumb, i.sub_icon, "
                "SUM(u.qty) AS cnt "
                "FROM ledger_state u JOIN items i ON i.game_ref = u.ref "
                "WHERE u.section = 'upgrade' AND i.category NOT IN ('mod','riven') "
                "AND i.game_ref NOT LIKE '%CosmeticEnhancers%' GROUP BY i.id"
            )
        else:
            extra = db.query(
                "SELECT i.id, i.ru_name, i.slug, i.ducats, i.category, i.game_ref, i.icon, i.thumb, i.sub_icon, "
                "SUM(u.item_count) AS cnt "
                "FROM inventory_upgrades u JOIN items i ON i.game_ref = u.game_ref "
                "WHERE i.category NOT IN ('mod','riven') "
                "AND i.game_ref NOT LIKE '%CosmeticEnhancers%' GROUP BY i.id"
            )
        by_id = {r["id"]: r for r in out}
        for r in extra:
            row = _row(r)
            old = by_id.get(row["id"])
            if old is not None:
                old["count"] += row["count"]
            else:
                by_id[row["id"]] = row
                out.append(row)
        out.sort(key=lambda r: (-int(r.get("count") or 0), r.get("ru_name") or ""))
    if tab == "arcanes" or (ledgerx and tab == "mods"):
        _attach_arcane_ranks(db, out, levels=not ledgerx, ledgerx=ledgerx)
    return out


def _attach_arcane_ranks(
    db: Any, rows: list[dict[str, Any]], *, levels: bool = True, ledgerx: bool = False
) -> None:
    """0.3.14: per-level copy counts for arcane rows (``ranks`` / ``rank`` / ``max_rank``).

    ``inventory_upgrade_levels`` is filled from ``Upgrades[].UpgradeFingerprint``
    (``{"lvl": N}`` = arcane rank, 0..5; ``RawUpgrades`` stacks are level 0).
    Archive mode tolerates a DB that predates the table (no levels → no badge,
    rank 0 — the historical contract).  In ``ledgerx`` mode the levels come ONLY
    from ``ledger_upgrade_ranks``; an aggregate ref without rank rows is marked
    ``ranks_known=False`` with ``rank=None`` (never shown/sold as rank 0).
    """
    level_rows: list[dict[str, Any]] = []
    if ledgerx:
        try:
            level_rows = db.query(
                "SELECT ref, rank, qty AS cnt FROM ledger_upgrade_ranks"
            )
        except Exception:  # noqa: BLE001 - old ledger without the rank table = unknown
            level_rows = []
    elif levels:
        try:
            level_rows = db.query(
                "SELECT game_ref, level, SUM(item_count) AS cnt FROM inventory_upgrade_levels "
                "GROUP BY game_ref, level"
            )
        except Exception:
            level_rows = []
    by_ref: dict[str, dict[int, int]] = {}
    for r in level_rows:
        ref = str((r.get("ref") if ledgerx else r.get("game_ref")) or "")
        if not ref:
            continue
        raw_lvl = r.get("rank") if ledgerx else r.get("level")
        try:
            lvl = int(raw_lvl if raw_lvl is not None else 0)
        except (TypeError, ValueError):
            lvl = 0
        cnt = int(r.get("cnt") or 0)
        if ledgerx and cnt <= 0:
            continue
        by_ref.setdefault(ref, {})[lvl] = by_ref.setdefault(ref, {}).get(lvl, 0) + cnt
    max_rank: dict[str, int] = {}
    try:
        for r in db.query(
            "SELECT game_ref, MAX(max_rank) AS mr FROM items "
            "WHERE max_rank IS NOT NULL GROUP BY game_ref"
        ):
            if r.get("game_ref") and r.get("mr") is not None:
                max_rank[str(r["game_ref"])] = int(r["mr"])
    except Exception:
        max_rank = {}
    for row in rows:
        ref = str(row.get("game_ref") or "")
        levels = by_ref.get(ref) or {}
        if ledgerx:
            total = int(row.get("count") or 0)
            known = bool(levels) and sum(levels.values()) == total
            row["ranks"] = {int(k): int(v) for k, v in levels.items()} if known else {}
            row["rank"] = max(levels) if known else None
            row["ranks_known"] = known
        else:
            row["ranks"] = {int(k): int(v) for k, v in levels.items()}
            row["rank"] = max(levels) if levels else 0
        mr = max_rank.get(ref)
        row["max_rank"] = int(mr) if mr is not None else None


# --------------------------------------------------------------------------- 0.8.3: arcane cells
def arcane_cell_key(item_id: Any, rank: int) -> str:
    """Identity of one (item, rank) cell: ``"{id}:{rank}"`` (0.8.3)."""
    return f"{item_id}:{int(rank)}"


def arcane_cells(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """0.8.3: turn aggregated arcane rows «item» into cells «(item, rank)».

    ``inventory_rows("arcanes")`` keeps its contract (one row per item with
    ``ranks={lvl: copies}``); the page expands it into separate cells so that the
    maxed copy and the unmaxed copies are priced/labelled independently:

    * one cell per rank with ``count > 0``; ``count`` = copies of exactly that rank;
    * ``max_rank`` comes from ``items.max_rank``; ``None`` → 5 (same default the
      pricing layer uses); ``rank >= max_rank`` → ``is_maxed``;
     * ``ranks`` empty (old DB without upgrade levels) → one cell: ``rank=0``,
       ``is_maxed=False``, ``key=id``, ``count=row["count"]`` (archive legacy
       contract);
     * ``ranks_known=False`` (LedgerX aggregate without rank rows) → one cell
       with ``rank=None``, ``ranks={}``, ``ranks_known=False``, ``key=id`` and
       ``count=total``.  It is never priced, selected, or sold as rank 0;
    * ``total_count`` = copies of the whole item (for «По количеству» grouping);
    * ``all_ranks`` = the original ``{rank: copies}`` (for the «Копии: …» tooltip);
    * every other field of the source row (``ru_name``, ``id``, ``slug``, ``icon``,
      ``category``, ``game_ref`` …) is copied as is.

    Idempotent: a row that already carries ``is_maxed`` is returned unchanged.
    """
    out: list[dict[str, Any]] = []
    for row in rows or []:
        if "is_maxed" in row and "key" in row:
            out.append(row)
            continue
        mr_raw = row.get("max_rank")
        try:
            mr = int(mr_raw) if mr_raw is not None else 5
        except (TypeError, ValueError):
            mr = 5
        ranks: dict[int, int] = {}
        try:
            for k, v in (row.get("ranks") or {}).items():
                try:
                    cnt = int(v)
                    lvl = int(k)
                except (TypeError, ValueError):
                    continue
                if cnt > 0:
                    ranks[lvl] = ranks.get(lvl, 0) + cnt
        except Exception:  # noqa: BLE001
            ranks = {}
        total = int(row.get("count") or 0)
        if not ranks:
            cell = dict(row)
            if row.get("ranks_known") is False or (
                "is_maxed" in row and row.get("rank") is None
            ):
                cell.update(
                    {
                        "key": str(row.get("id") or ""),
                        "rank": None,
                        "is_maxed": False,
                        "ranks_known": False,
                        "max_rank": mr,
                        "total_count": total,
                        "all_ranks": {},
                        "ranks": {},
                    }
                )
                out.append(cell)
                continue
            cell.update(
                {
                    "key": str(row.get("id") or ""),
                    "rank": 0,
                    "is_maxed": False,
                    "max_rank": mr,
                    "total_count": total,
                    "all_ranks": {},
                    "ranks": {},
                }
            )
            out.append(cell)
            continue
        if total <= 0:
            total = sum(ranks.values())
        all_ranks = dict(sorted(ranks.items(), reverse=True))
        for lvl in sorted(ranks, reverse=True):  # maxed first, then descending rank
            cell = dict(row)
            cell.update(
                {
                    "key": arcane_cell_key(row.get("id"), lvl),
                    "rank": int(lvl),
                    "is_maxed": int(lvl) >= mr,
                    "max_rank": mr,
                    "count": int(ranks[lvl]),
                    "total_count": int(total),
                    "ranks": {int(lvl): int(ranks[lvl])},
                    "all_ranks": dict(all_ranks),
                }
            )
            out.append(cell)
    return out


def relic_data(db: Any) -> list[dict[str, Any]]:
    """All base relics (840) with their rewards (item id, rarity, chance).

    The reward table is per refinement tier; the Intact variant is used as the
    canonical reward set (all tiers share the same drop list).
    """
    bases = db.query(
        "SELECT base_name, era, code, MAX(vaulted) AS vaulted, MAX(market_slug) AS market_slug "
        "FROM relics GROUP BY base_name, era, code"
    )
    icon_by_slug: dict[str, tuple[str, str]] = {}
    try:
        for r in db.query("SELECT slug, icon, thumb FROM items WHERE category = 'relic'"):
            if r.get("slug"):
                icon_by_slug[r["slug"]] = (r.get("icon") or "", r.get("thumb") or "")
    except Exception:
        pass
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
        _ic, _th = icon_by_slug.get(b.get("market_slug") or "", ("", ""))
        out.append(
            {
                "base_name": base,
                "era": b.get("era") or "",
                "code": b.get("code") or "",
                "vaulted": bool(b.get("vaulted")),
                "market_slug": b.get("market_slug") or "",
                "icon": _ic,
                "thumb": _th,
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
_NAME_RE = re.compile(r"Have player and loadout! Player name is ([^\s]+)")
_NAME_ANY_RE = re.compile(r"Player name is ([^\s]+)")
_NAME_CACHE: dict[str, Any] = {"key": None, "name": ""}


def _name_from_text(text: str) -> str:
    found = _NAME_RE.findall(text)
    if not found:
        # Fallback: any "Player name is" line that is NOT a squad-mate replica
        # ("…replicated. Player name is X" lines appear for every player in the squad).
        for line in text.splitlines():
            if "Player name is" in line and "replicated" not in line:
                m = _NAME_ANY_RE.search(line)
                if m:
                    found.append(m.group(1))
    if not found:
        return ""
    name = found[-1].strip()
    return re.sub(r"[^0-9A-Za-z_\-.]+$", "", name) or name


def _read_tail_name(path: Any, tail: int = 262144) -> str:
    """Read only the last 256 KB of EE.log (it can be several MB & grows live)."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            if size > tail:
                f.seek(size - tail)
            data = f.read()
        name = _name_from_text(data.decode("utf-8", "replace"))
        if name:
            return name
    except Exception:
        return ""
    # the line may be older than the tail: full scan once, only if no name yet
    if not _NAME_CACHE.get("name"):
        try:
            return _name_from_text(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return ""
    return ""


def player_name() -> str:
    """Nickname from the local EE.log (``Have player and loadout! Player name is X``).

    Only the log tail is read when mtime changes; the found name is remembered
    (a tail without the line keeps the previous value).  Cached by (path, mtime).
    Returns "" when the game has not written the line yet.
    """
    try:
        from ..core.paths import ee_log_path

        path = ee_log_path()
        try:
            key = (str(path), path.stat().st_mtime)
        except OSError:
            return str(_NAME_CACHE.get("name") or "")
        if _NAME_CACHE.get("key") != key:
            name = _read_tail_name(path)
            if not name:
                name = str(_NAME_CACHE.get("name") or "")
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
