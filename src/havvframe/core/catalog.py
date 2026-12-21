"""Read-only access to the HavvFrame catalog (items, sets, relics, recipes).

``Catalog`` wraps a :class:`havvframe.core.db.Database` (or any object exposing
``query(sql, params) -> list[dict]``; a raw ``sqlite3.Connection`` is accepted too).
Rows are returned as plain ``dict`` copies.  Every item dict carries the raw ``items``
columns plus two derived keys:

* ``tags`` - parsed ``tags_json`` list (``["prime", "warframe", ...]``);
* ``in_market`` - ``True`` when the item has a Warframe.Market ``slug``.

Frequent lookups (items, set parts, recipe products) are cached in memory; the catalog
is treated as immutable for the lifetime of a ``Catalog`` instance.  All public methods
are thread-safe.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable, Mapping

from .db import Database

__all__ = [
    "Catalog",
    "CatalogError",
    "normalize_game_ref",
    "game_ref_basename",
]

_MISSING = object()
_WS_RE = re.compile(r"\s+")
_MULTI_SLASH_RE = re.compile(r"/+")


class CatalogError(RuntimeError):
    """Raised when catalog tables are not available in the database."""


def normalize_game_ref(ref: Any) -> str:
    """Normalize a Warframe ``uniqueName`` / inventory ``ItemType`` path.

    * strips whitespace and surrounding quotes, normalizes backslashes to ``/``;
    * removes query/fragment suffixes and collapses repeated slashes;
    * removes the ``StoreItems`` path segment: ``/Lotus/StoreItems/Types/...`` becomes
      ``/Lotus/Types/...`` (the game uses both spellings for the same item);
    * ensures a single leading slash for multi-segment paths, no trailing slash.

    ``"GyrePrimeBlueprint"`` (a bare basename) is returned unchanged so callers can do
    basename lookups.  Returns ``""`` for non-strings / empty input.
    """
    if not isinstance(ref, str):
        return ""
    s = ref.strip().strip("\"'").strip()
    if not s:
        return ""
    s = s.split("?", 1)[0].split("#", 1)[0]
    s = s.replace("\\", "/")
    s = _MULTI_SLASH_RE.sub("/", s)
    s = s.replace("/StoreItems/", "/")
    if s.startswith("StoreItems/"):
        s = "/" + s[len("StoreItems/") :]
    if "/" in s and not s.startswith("/"):
        s = "/" + s
    if s != "/":
        s = s.rstrip("/")
    return s


def game_ref_basename(ref: Any) -> str:
    """Last path segment of a (normalized) game ref; ``""`` for empty input."""
    s = normalize_game_ref(ref) if isinstance(ref, str) and ("/" in ref or "\\" in ref) else (
        ref.strip() if isinstance(ref, str) else ""
    )
    if not s:
        return ""
    return s.rsplit("/", 1)[-1]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _decorate_item(row: Mapping[str, Any]) -> dict[str, Any]:
    item = dict(row)
    raw_tags = item.get("tags_json")
    tags: list[str] = []
    if isinstance(raw_tags, str) and raw_tags.strip():
        try:
            parsed = json.loads(raw_tags)
        except ValueError:
            parsed = []
        if isinstance(parsed, list):
            tags = [str(t) for t in parsed]
    item["tags"] = tags
    item["in_market"] = bool(item.get("slug"))
    return item


def _copy_item(item: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if item is None:
        return None
    out = dict(item)
    out["tags"] = list(item.get("tags") or [])
    return out


def _preference_key(item: Mapping[str, Any]) -> tuple[int, int, str]:
    """Sort key: non-set items first, then reward items, then a stable id."""
    is_set = 1 if int(item.get("is_set") or 0) else 0
    is_reward = 0 if int(item.get("is_reward") or 0) else 1
    return (is_set, is_reward, str(item.get("id") or ""))


class Catalog:
    """Catalog queries used by the matcher, inventory marks and the UI.

    Parameters
    ----------
    db:
        :class:`Database`, raw ``sqlite3.Connection`` or any object with
        ``query(sql, params) -> list[dict]``.
    """

    def __init__(self, db: Any) -> None:
        if isinstance(db, (str, Path)):
            db = Database(db)
        if isinstance(db, sqlite3.Connection):
            self._raw_conn: sqlite3.Connection | None = db
            self._database: Any = None
        elif hasattr(db, "query"):
            self._raw_conn = None
            self._database = db
        else:
            raise TypeError("Catalog(db) expects a Database, a sqlite3.Connection or a query()-capable object")
        self.db = db
        self._lock = threading.RLock()
        self._ready = False

        # caches (catalog is immutable while the app runs)
        self._items: dict[str, dict[str, Any] | None] = {}
        self._by_slug: dict[str, dict[str, Any] | None] = {}
        self._rewards: list[dict[str, Any]] | None = None
        self._sets: dict[str, dict[str, Any] | None] = {}
        self._set_parts: dict[str, list[dict[str, Any]]] = {}
        self._relic_hits: dict[str, dict[str, Any] | None] = {}
        self._relic_uids: set[str] | None = None
        self._recipe_rows: list[dict[str, Any]] | None = None
        self._recipe_index: dict[str, dict[str, Any]] | None = None
        self._pool_cache: dict[frozenset[str], list[dict[str, Any]]] = {}
        self._known_refs: set[str] | None = None
        self._known_basenames: set[str] | None = None

    # ------------------------------------------------------------------ plumbing
    def _query(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        if self._raw_conn is not None:
            cursor = self._raw_conn.execute(sql, params)
            cursor.row_factory = sqlite3.Row
            try:
                return [dict(row) for row in cursor.fetchall()]
            finally:
                cursor.close()
        return self._database.query(sql, params)

    def _query_one(self, sql: str, params: Any = ()) -> dict[str, Any] | None:
        if self._raw_conn is not None:
            cursor = self._raw_conn.execute(sql, params)
            cursor.row_factory = sqlite3.Row
            try:
                row = cursor.fetchone()
            finally:
                cursor.close()
            return dict(row) if row is not None else None
        return self._database.query_one(sql, params)

    def _ensure_ready(self) -> None:
        if self._ready:
            return
        ok = False
        try:
            if self._database is not None and hasattr(self._database, "has_table"):
                ok = bool(self._database.has_table("items"))
            else:
                ok = self._query_one("SELECT 1 AS ok FROM items LIMIT 1") is not None
        except sqlite3.Error:
            ok = False
        if not ok:
            raise CatalogError(
                "catalog tables are missing from the database: the copy of "
                "assets/havvframe_catalog.sqlite was not created (run Database.ensure_catalog())"
            )
        self._ready = True

    # ------------------------------------------------------------------ items
    def get_item(self, item_id: Any) -> dict[str, Any] | None:
        """Return an item dict by market/synthetic ``id`` or ``None``."""
        if not isinstance(item_id, str) or not item_id.strip():
            return None
        key = item_id.strip()
        with self._lock:
            self._ensure_ready()
            item = self._items.get(key, _MISSING)
            if item is _MISSING:
                row = self._query_one("SELECT * FROM items WHERE id = ?", (key,))
                item = _decorate_item(row) if row is not None else None
                self._items[key] = item
            return _copy_item(item)

    def get_item_by_slug(self, slug: Any) -> dict[str, Any] | None:
        """Return an item dict by Warframe.Market ``slug`` or ``None``."""
        if not isinstance(slug, str) or not slug.strip():
            return None
        key = slug.strip()
        with self._lock:
            self._ensure_ready()
            item = self._by_slug.get(key, _MISSING)
            if item is _MISSING:
                row = self._query_one("SELECT * FROM items WHERE slug = ?", (key,))
                item = _decorate_item(row) if row is not None else None
                self._by_slug[key] = item
            return _copy_item(item)

    def all_rewards(self) -> list[dict[str, Any]]:
        """All relic-reward items (``is_reward = 1``, 618 rows in the shipped catalog)."""
        with self._lock:
            self._ensure_ready()
            if self._rewards is None:
                rows = self._query("SELECT * FROM items WHERE is_reward = 1 ORDER BY ru_name, id")
                self._rewards = [_decorate_item(r) for r in rows]
            return [dict(item, tags=list(item["tags"])) for item in self._rewards]

    def find_items_by_game_ref(self, ref: Any) -> list[dict[str, Any]]:
        """All items whose ``game_ref`` matches an inventory/EE.log reference.

        Matching tiers: normalized exact ``game_ref``; basename match (case-sensitive,
        then case-insensitive).  ``/StoreItems`` segments are stripped by
        :func:`normalize_game_ref`.  Results are ordered with non-set items first
        (``game_ref`` is not unique - e.g. Prisma Shade and its set share one ref),
        then reward items.
        """
        norm = normalize_game_ref(ref)
        if not norm:
            return []
        with self._lock:
            self._ensure_ready()
            rows = self._query("SELECT * FROM items WHERE game_ref = ?", (norm,))
            if not rows:
                base = game_ref_basename(norm)
                if base:
                    escaped = _escape_like(base)
                    rows = self._query(
                        "SELECT * FROM items WHERE game_ref LIKE ? ESCAPE '\\' OR game_ref = ?",
                        ("%/" + escaped, base),
                    )
                    exact = [r for r in rows if game_ref_basename(r.get("game_ref")) == base]
                    if not exact:
                        low = base.lower()
                        exact = [
                            r for r in rows if game_ref_basename(r.get("game_ref")).lower() == low
                        ]
                    rows = exact
            if not rows:
                return []
            items = [_decorate_item(r) for r in rows]
            items.sort(key=_preference_key)
            return [_copy_item(i) for i in items]  # type: ignore[misc]

    def find_item_by_game_ref(self, ref: Any) -> dict[str, Any] | None:
        """Best catalog item for an inventory/EE.log game ref (non-set preferred)."""
        items = self.find_items_by_game_ref(ref)
        return items[0] if items else None

    def knows_ref(self, ref: Any) -> bool:
        """Whether a raw inventory ref is known to the catalog.

        Known = any ``items.game_ref``, ``sets.game_ref``, ``relics.uid`` or a
        ``recipe_products`` blueprint/product ref (normalized, exact or basename).
        Used for the ``InventorySnapshot.unmapped`` counter.
        """
        norm = normalize_game_ref(ref)
        if not norm:
            return False
        with self._lock:
            self._ensure_ready()
            if self._known_refs is None:
                refs: set[str] = set()
                basenames: set[str] = set()

                def _add(value: Any) -> None:
                    if not isinstance(value, str) or not value.strip():
                        return
                    n = normalize_game_ref(value)
                    if n:
                        refs.add(n)
                        refs.add(value.strip())
                        base = game_ref_basename(n)
                        if base:
                            basenames.add(base)

                for row in self._query("SELECT game_ref FROM items WHERE game_ref IS NOT NULL AND game_ref != ''"):
                    _add(row.get("game_ref"))
                for row in self._query("SELECT game_ref FROM sets WHERE game_ref IS NOT NULL AND game_ref != ''"):
                    _add(row.get("game_ref"))
                for row in self._query("SELECT uid FROM relics"):
                    _add(row.get("uid"))
                for row in self._query("SELECT blueprint_game_ref, product_game_ref FROM recipe_products"):
                    _add(row.get("blueprint_game_ref"))
                    _add(row.get("product_game_ref"))
                self._known_refs = refs
                self._known_basenames = basenames
            if norm in self._known_refs or ref.strip() in self._known_refs:
                return True
            base = game_ref_basename(norm)
            return bool(base) and base in self._known_basenames

    # ------------------------------------------------------------------ relics
    def relic_uids(self) -> set[str]:
        """Set of all known relic ``uid`` values (3361 in the shipped catalog)."""
        with self._lock:
            self._ensure_ready()
            if self._relic_uids is None:
                self._relic_uids = {r["uid"] for r in self._query("SELECT uid FROM relics") if r.get("uid")}
            return set(self._relic_uids)

    def relic_by_uid(self, uid: Any) -> dict[str, Any] | None:
        """Return a relic row by WFCD ``uniqueName`` (accepts ``/StoreItems`` paths and basenames)."""
        if not isinstance(uid, str) or not uid.strip():
            return None
        raw = uid.strip()
        with self._lock:
            self._ensure_ready()
            if raw in self._relic_hits:
                cached = self._relic_hits[raw]
                return dict(cached) if cached is not None else None
            norm = normalize_game_ref(raw)
            row = self._query_one("SELECT * FROM relics WHERE uid = ?", (raw,))
            if row is None and norm != raw:
                row = self._query_one("SELECT * FROM relics WHERE uid = ?", (norm,))
            if row is None:
                base = game_ref_basename(norm)
                if base:
                    rows = self._query(
                        "SELECT * FROM relics WHERE uid LIKE ? ESCAPE '\\'",
                        ("%/" + _escape_like(base),),
                    )
                    exact = [r for r in rows if game_ref_basename(r.get("uid")) == base]
                    if not exact:
                        low = base.lower()
                        exact = [r for r in rows if game_ref_basename(r.get("uid")).lower() == low]
                    exact.sort(key=lambda r: str(r.get("uid") or ""))
                    row = exact[0] if exact else None
            result = dict(row) if row is not None else None
            self._relic_hits[raw] = result
            return dict(result) if result is not None else None

    def _resolve_relic_uids(self, relic_uids: Iterable[Any]) -> list[str]:
        """Resolve uids / relic dicts / base names to distinct known relic uids."""
        if isinstance(relic_uids, (str, Mapping)):
            entries: list[Any] = [relic_uids]
        else:
            entries = list(relic_uids)
        resolved: list[str] = []
        seen: set[str] = set()
        for entry in entries:
            uid: Any = entry.get("uid") if isinstance(entry, Mapping) else entry
            if not isinstance(uid, str) or not uid.strip():
                continue
            rel = self.relic_by_uid(uid)
            candidates: list[str]
            if rel is not None:
                candidates = [rel["uid"]]
            else:
                # also accept a base name ("Meso Y2") -> all refinement tiers
                candidates = [
                    r["uid"]
                    for r in self._query(
                        "SELECT uid FROM relics WHERE base_name = ? ORDER BY uid", (uid.strip(),)
                    )
                ]
            for candidate in candidates:
                if candidate not in seen:
                    seen.add(candidate)
                    resolved.append(candidate)
        return resolved

    def reward_pool(self, relic_uids: Iterable[Any] | str | Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        """Union of relic drop tables for the given relic uids (or all rewards).

        Parameters
        ----------
        relic_uids:
            Iterable of relic ``uid`` strings (as found in EE.log), relic dicts with a
            ``uid`` key, or base names such as ``"Meso Y2"`` (all tiers).  ``None`` or
            an empty iterable returns :meth:`all_rewards` (618 items).  If nothing
            resolves, the full reward scope is returned as a fallback too.

        Each returned item additionally carries ``chance`` (best drop chance in % over
        the selected relics) and ``rarity`` (``Common``/``Uncommon``/``Rare``), which
        are not part of the ``items`` table itself.  Order: chance descending.
        """
        with self._lock:
            self._ensure_ready()
            if relic_uids is None:
                return self.all_rewards()
            uids = self._resolve_relic_uids(relic_uids)
            if not uids:
                return self.all_rewards()
            key = frozenset(uids)
            pool = self._pool_cache.get(key)
            if pool is None:
                placeholders = ",".join("?" for _ in uids)
                rows = self._query(
                    "SELECT i.*, rr.chance AS _chance, rr.rarity AS _rarity "
                    "FROM relic_rewards rr JOIN items i ON i.id = rr.item_id "
                    f"WHERE rr.relic_uid IN ({placeholders})",
                    tuple(uids),
                )
                best: dict[str, tuple[float, str | None, dict[str, Any]]] = {}
                for row in rows:
                    chance_val = row.pop("_chance", None)
                    rarity = row.pop("_rarity", None)
                    item = _decorate_item(row)
                    chance = float(chance_val) if chance_val is not None else -1.0
                    prev = best.get(item["id"])
                    if prev is None or chance > prev[0]:
                        best[item["id"]] = (chance, rarity, item)
                ordered = sorted(
                    best.values(),
                    key=lambda t: (-t[0], str(t[2].get("ru_name") or ""), str(t[2].get("id") or "")),
                )
                pool = []
                for chance, rarity, item in ordered:
                    it = _copy_item(item)
                    assert it is not None
                    it["chance"] = chance if chance >= 0 else None
                    it["rarity"] = rarity
                    pool.append(it)
                self._pool_cache[key] = pool
            if not pool:
                return self.all_rewards()
            return [dict(p, tags=list(p["tags"])) for p in pool]

    def relics_for_reward(self, game_ref: Any) -> list[str]:
        """0.7.0: uid реликвий, в дроп-таблице которых есть эта награда."""
        norm = normalize_game_ref(game_ref)
        if not norm:
            return []
        rows = self._query(
            "SELECT DISTINCT relic_uid FROM relic_rewards WHERE game_ref = ?", (norm,)
        )
        if not rows:
            base = game_ref_basename(norm)
            rows = self._query(
                "SELECT DISTINCT relic_uid FROM relic_rewards WHERE game_ref LIKE ?",
                (f"%/{base}",),
            )
        return [str(r["relic_uid"]) for r in rows if r.get("relic_uid")]

    def relic_uids_for_item(self, item: Mapping[str, Any]) -> list[str]:
        """Relic uids belonging to a relic *item* (e.g. ``meso_y2_relic`` -> 4 tiers).

        Used by the marks engine to sum owned relics across all refinement tiers.
        Returns ``[]`` for non-relic items.
        """
        if not isinstance(item, Mapping):
            return []
        slug = item.get("slug")
        game_ref = item.get("game_ref")
        with self._lock:
            self._ensure_ready()
            uids: list[str] = []
            if isinstance(slug, str) and slug:
                uids = [
                    r["uid"]
                    for r in self._query(
                        "SELECT uid FROM relics WHERE market_slug = ? ORDER BY uid", (slug,)
                    )
                ]
            if not uids and isinstance(game_ref, str) and game_ref:
                norm = normalize_game_ref(game_ref)
                uids = [
                    r["uid"]
                    for r in self._query(
                        "SELECT uid FROM relics WHERE uid = ? OR uid LIKE ? ESCAPE '\\' ORDER BY uid",
                        (norm, _escape_like(norm) + "%"),
                    )
                ]
            return uids

    # ------------------------------------------------------------------ sets
    def get_set(self, set_ref: Any) -> dict[str, Any] | None:
        """Return a ``sets`` row by set id or slug (``gyre_prime_set``) or ``None``."""
        if not isinstance(set_ref, str) or not set_ref.strip():
            return None
        key = set_ref.strip()
        with self._lock:
            self._ensure_ready()
            cached = self._sets.get(key, _MISSING)
            if cached is _MISSING:
                row = self._query_one("SELECT * FROM sets WHERE id = ? OR slug = ? LIMIT 1", (key, key))
                cached = dict(row) if row is not None else None
                self._sets[key] = cached
            return dict(cached) if cached is not None else None

    def set_parts(self, set_id: Any, *, include_root: bool = True) -> list[dict[str, Any]]:
        """Parts of a set (by set id or slug), root row included by default.

        Each returned item dict gets ``qty_required`` (>=1) and ``is_root`` (0/1) from
        ``set_parts``.  Root first, then parts sorted by Russian name.  Unknown sets
        return ``[]``.  The number of non-root parts equals ``sets.parts_total``.
        """
        if not isinstance(set_id, str) or not set_id.strip():
            return []
        with self._lock:
            self._ensure_ready()
            set_row = self.get_set(set_id)
            if set_row is None:
                return []
            sid = str(set_row["id"])
            parts = self._set_parts.get(sid)
            if parts is None:
                rows = self._query(
                    "SELECT i.*, sp.qty_required AS qty_required, sp.is_root AS is_root "
                    "FROM set_parts sp JOIN items i ON i.id = sp.item_id "
                    "WHERE sp.set_id = ? ORDER BY sp.is_root DESC, i.ru_name, i.id",
                    (sid,),
                )
                parts = []
                for row in rows:
                    item = _decorate_item(row)
                    item["qty_required"] = int(row.get("qty_required") or 1)
                    item["is_root"] = int(row.get("is_root") or 0)
                    parts.append(item)
                self._set_parts[sid] = parts
            out = [_copy_item(p) for p in parts]  # type: ignore[misc]
            if not include_root:
                out = [p for p in out if not p.get("is_root")]
            return out

    # ------------------------------------------------------------------ recipes
    def _recipes(self) -> list[dict[str, Any]]:
        if self._recipe_rows is None:
            self._recipe_rows = self._query("SELECT * FROM recipe_products")
        return self._recipe_rows

    def _recipe_idx(self) -> dict[str, dict[str, Any]]:
        if self._recipe_index is None:
            by_bp_ref: dict[str, dict[str, Any]] = {}
            by_bp_id: dict[str, dict[str, Any]] = {}
            by_bp_base: dict[str, list[dict[str, Any]]] = {}
            by_product_ref: dict[str, list[dict[str, Any]]] = {}
            by_product_base: dict[str, list[dict[str, Any]]] = {}
            for row in sorted(
                self._recipes(),
                key=lambda r: (str(r.get("blueprint_game_ref") or ""), str(r.get("blueprint_item_id") or "")),
            ):
                bp_ref = normalize_game_ref(row.get("blueprint_game_ref"))
                product_ref = normalize_game_ref(row.get("product_game_ref"))
                if bp_ref:
                    by_bp_ref.setdefault(bp_ref, row)
                    base = game_ref_basename(bp_ref).lower()
                    if base:
                        by_bp_base.setdefault(base, []).append(row)
                bp_id = row.get("blueprint_item_id")
                if isinstance(bp_id, str) and bp_id:
                    by_bp_id.setdefault(bp_id, row)
                if product_ref:
                    by_product_ref.setdefault(product_ref, []).append(row)
                    base = game_ref_basename(product_ref).lower()
                    if base:
                        by_product_base.setdefault(base, []).append(row)
            self._recipe_index = {
                "by_bp_ref": by_bp_ref,
                "by_bp_id": by_bp_id,
                "by_bp_base": by_bp_base,
                "by_product_ref": by_product_ref,
                "by_product_base": by_product_base,
            }
        return self._recipe_index

    def recipe_product(self, blueprint_ref: Any) -> dict[str, Any] | None:
        """Crafted product of a blueprint.

        ``blueprint_ref`` may be a blueprint ``game_ref`` (``/StoreItems`` paths and
        basenames accepted) or a blueprint item id.  Returns the
        ``recipe_products`` row ``{blueprint_item_id, blueprint_game_ref,
        product_game_ref, method}`` or ``None``.
        """
        if not isinstance(blueprint_ref, str) or not blueprint_ref.strip():
            return None
        raw = blueprint_ref.strip()
        norm = normalize_game_ref(raw)
        with self._lock:
            self._ensure_ready()
            idx = self._recipe_idx()
            row = (
                idx["by_bp_ref"].get(norm)
                or idx["by_bp_id"].get(raw)
                or idx["by_bp_id"].get(norm)
            )
            if row is None:
                base = game_ref_basename(norm).lower()
                candidates = idx["by_bp_base"].get(base) if base else None
                row = candidates[0] if candidates else None
            return dict(row) if row is not None else None

    def _recipe_rows_for_product(self, product_ref: Any) -> list[dict[str, Any]]:
        if not isinstance(product_ref, str) or not product_ref.strip():
            return []
        norm = normalize_game_ref(product_ref)
        idx = self._recipe_idx()
        rows = list(idx["by_product_ref"].get(norm) or [])
        if not rows:
            base = game_ref_basename(norm).lower()
            rows = list(idx["by_product_base"].get(base) or []) if base else []
        return rows

    def item_for_product(self, product_ref: Any) -> dict[str, Any] | None:
        """Blueprint item that crafts ``product_ref`` (e.g. Chroma chassis component)."""
        with self._lock:
            self._ensure_ready()
            for row in self._recipe_rows_for_product(product_ref):
                item = self.get_item(row.get("blueprint_item_id"))
                if item is not None:
                    return item
            return None

    def items_for_product(self, product_ref: Any) -> list[dict[str, Any]]:
        """All blueprint items that craft ``product_ref`` (usually zero or one)."""
        with self._lock:
            self._ensure_ready()
            out: list[dict[str, Any]] = []
            for row in self._recipe_rows_for_product(product_ref):
                item = self.get_item(row.get("blueprint_item_id"))
                if item is not None:
                    out.append(item)
            return out
