"""Autonomous fallback catalog + matcher for the reward HUD demo and tests.

The production path uses ``havvframe.core.catalog.Catalog`` and
``havvframe.core.matching.RewardMatcher``.  This module mirrors the documented
contract on top of the read-only ``assets/havvframe_catalog.sqlite`` so that
``tools/demo_hud.py`` and ``tests/vision`` work even before/without the core
package.  The fuzzy algorithm is the one calibrated in ``research/data/matcher.py``
(0.65 * WRatio + 0.35 * trigram cosine, thresholds 78 / 60 / margin 4); the names
are canonicalised the same way (ё→е, "Чертёж:" prefix and "(Чертеж)" suffix removed,
Latin/ Cyrillic homoglyphs folded).
"""
from __future__ import annotations

import collections
import math
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from rapidfuzz import fuzz

from .items import normalize_item

__all__ = [
    "FallbackCatalog",
    "FallbackMatcher",
    "FallbackMatchResult",
    "Components",
    "create_components",
    "catalog_path",
    "normalize_text",
    "core_name",
    "fold_homoglyphs",
]

# --------------------------------------------------------------------------- norms
_HOMOGLYPHS = str.maketrans(
    {
        "A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "K": "К", "M": "М",
        "O": "О", "P": "Р", "T": "Т", "X": "Х", "Y": "У",
        "a": "а", "c": "с", "e": "е", "o": "о", "p": "р", "x": "х", "y": "у",
        "k": "к", "m": "м", "t": "т", "h": "н",
    }
)
_PUNCT_RE = re.compile(r"[^\wа-яa-z0-9]+", re.UNICODE)
_PREFIX_RE = re.compile(r"^черт[её]ж\s*:?\s*", re.IGNORECASE)
_SUFFIX_RE = re.compile(r"\s*\(черт[её]ж\)\s*$", re.IGNORECASE)

ACCEPT_SCORE = 78.0
MIN_SCORE = 60.0
AMBIGUITY_MARGIN = 4.0
WEIGHT_WRATIO = 0.65
WEIGHT_TRIGRAM = 0.35


def fold_homoglyphs(text: str) -> str:
    return text.translate(_HOMOGLYPHS)


def normalize_text(text: str) -> str:
    s = fold_homoglyphs(text).lower().replace("ё", "е")
    s = _PUNCT_RE.sub(" ", s)
    return " ".join(s.split())


def core_name(text: str) -> str:
    s = _PREFIX_RE.sub("", text.strip())
    s = _SUFFIX_RE.sub("", s)
    return normalize_text(s)


def _trigrams(s: str) -> collections.Counter:
    s = " " + s + " "
    return collections.Counter(s[i : i + 3] for i in range(len(s) - 2))


def _cosine(a: collections.Counter, b: collections.Counter) -> float:
    if not a or not b:
        return 0.0
    dot = sum(v * b.get(k, 0) for k, v in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def catalog_path() -> Path:
    """Read-only catalog asset path (works in dev and in a frozen build)."""
    try:
        from havvframe.core.paths import catalog_asset_path

        p = catalog_asset_path()
        if p.exists():
            return p
    except Exception:  # noqa: BLE001
        pass
    root = Path(__file__).resolve().parents[3]
    return root / "assets" / "havvframe_catalog.sqlite"


# --------------------------------------------------------------------------- catalog
class FallbackCatalog:
    """Minimal read-only Catalog over ``assets/havvframe_catalog.sqlite``."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else catalog_path()
        if not self.db_path.exists():
            raise FileNotFoundError(f"catalog database not found: {self.db_path}")
        uri = self.db_path.resolve().as_uri() + "?mode=ro"
        self._con = sqlite3.connect(uri, uri=True, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._rewards: Optional[list[dict[str, Any]]] = None
        self._by_id: dict[str, dict[str, Any]] = {}

    def close(self) -> None:
        try:
            self._con.close()
        except Exception:  # noqa: BLE001
            pass

    def _row(self, row: sqlite3.Row) -> dict[str, Any]:
        return normalize_item(dict(row))

    # -- contract methods ---------------------------------------------------
    def all_rewards(self) -> list[dict[str, Any]]:
        if self._rewards is None:
            rows = self._con.execute(
                "SELECT * FROM items WHERE is_reward=1 ORDER BY ru_name"
            ).fetchall()
            self._rewards = [self._row(r) for r in rows]
            self._by_id = {it["id"]: it for it in self._rewards}
        return list(self._rewards)

    def get_item(self, item_id: str) -> Optional[dict[str, Any]]:
        if not item_id:
            return None
        if not self._by_id:
            self.all_rewards()
        if item_id in self._by_id:
            return self._by_id[item_id]
        row = self._con.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        return self._row(row) if row else None

    def get_item_by_slug(self, slug: str) -> Optional[dict[str, Any]]:
        if not slug:
            return None
        row = self._con.execute("SELECT * FROM items WHERE slug=?", (slug,)).fetchone()
        return self._row(row) if row else None

    def relic_by_uid(self, uid: str) -> Optional[dict[str, Any]]:
        row = self._con.execute("SELECT * FROM relics WHERE uid=?", (uid,)).fetchone()
        if row is None:
            base = uid.rsplit("/", 1)[-1]
            row = self._con.execute(
                "SELECT * FROM relics WHERE uid LIKE ?", (f"%/{base}",)
            ).fetchone()
        return dict(row) if row else None

    def reward_pool(self, relic_uids: Optional[Iterable[str]] = None) -> list[dict[str, Any]]:
        uids = [u for u in (relic_uids or []) if u]
        if not uids:
            return self.all_rewards()
        marks = ",".join("?" for _ in uids)
        rows = self._con.execute(
            f"SELECT DISTINCT i.* FROM relic_rewards rr JOIN items i ON i.id = rr.item_id "
            f"WHERE rr.relic_uid IN ({marks}) ORDER BY i.ru_name",
            tuple(uids),
        ).fetchall()
        out = [self._row(r) for r in rows]
        if not out:
            return self.all_rewards()
        return out

    def find_item_by_game_ref(self, ref: str) -> Optional[dict[str, Any]]:
        if not ref:
            return None
        norm = _normalize_game_ref(ref)
        if not norm:
            return None
        row = self._con.execute(
            "SELECT * FROM items WHERE game_ref=? ORDER BY is_reward DESC LIMIT 1", (norm,)
        ).fetchone()
        if row is not None:
            return self._row(row)
        base = norm.rsplit("/", 1)[-1]
        if not base:
            return None
        rows = self._con.execute(
            "SELECT * FROM items WHERE game_ref LIKE ? ORDER BY is_reward DESC, tradable DESC LIMIT 2",
            (f"%/{base}",),
        ).fetchall()
        if len(rows) == 1 or (rows and rows[0]["is_reward"]):
            return self._row(rows[0])
        return None


def _normalize_game_ref(ref: str) -> str:
    """Normalise an EE.log item path to catalog ``game_ref`` form."""
    s = str(ref).strip().strip('"').strip("'")
    if not s:
        return ""
    s = s.split("?", 1)[0].split("#", 1)[0]
    s = s.replace("\\", "/")
    s = s.replace("/StoreItems/", "/")
    if s and not s.startswith("/"):
        s = "/" + s
    return s


# --------------------------------------------------------------------------- matcher
@dataclass
class FallbackMatchResult:
    """Matches the shape used by ``core.matching.MatchResult`` (duck-typed)."""

    query: str
    normalized: str
    status: str  # exact | match | ambiguous | none
    item: Optional[dict[str, Any]]
    score: float = 0.0
    margin: float = 0.0
    candidates: list[dict[str, Any]] = field(default_factory=list)

    @property
    def best(self) -> Optional[dict[str, Any]]:
        return self.item


class FallbackMatcher:
    """Fuzzy RU OCR-name → reward item matcher (same algorithm as research matcher)."""

    def __init__(self, catalog: FallbackCatalog) -> None:
        self.catalog = catalog
        items = catalog.all_rewards()
        self.items: dict[str, dict[str, Any]] = {it["id"]: it for it in items}
        self._by_slug: dict[str, str] = {it["slug"]: it["id"] for it in items if it.get("slug")}
        self._aliases: dict[str, list[str]] = {}
        self._grams: dict[str, list[collections.Counter]] = {}
        self._core_to_id: dict[str, str] = {}
        self._alias_to_id: dict[str, str] = {}
        self._choices: list[tuple[str, str]] = []
        for it in items:
            iid = it["id"]
            keys: set[str] = {normalize_text(it["ru_name"]), core_name(it["ru_name"])}
            c = core_name(it["ru_name"])
            if it.get("is_blueprint") or it["ru_name"].strip().endswith("(Чертеж)"):
                keys.add("чертеж " + c)
                keys.add(c + " чертеж")
            keys.discard("")
            ordered = sorted(keys, key=len, reverse=True)
            self._aliases[iid] = ordered
            self._grams[iid] = [_trigrams(k) for k in ordered]
            for k in ordered:
                self._choices.append((k, iid))
                self._alias_to_id.setdefault(k, iid)
                # OCR tolerance: Tesseract reads «Прайм» as «Праим» (й -> и).
                # Extra exact-match keys only; the fuzzy choice list is unchanged.
                folded = k.replace("й", "и")
                if folded != k:
                    self._alias_to_id.setdefault(folded, iid)
            self._core_to_id.setdefault(c, iid)
            self._core_to_id.setdefault(c.replace("й", "и"), iid)

    # -- public API ---------------------------------------------------------
    def canonicalize(self, text: str) -> str:
        return core_name(text)

    def _allowed(self, pool: Optional[Iterable[Any]]) -> Optional[set[str]]:
        if pool is None:
            return None
        allowed: set[str] = set()
        for p in pool:
            if isinstance(p, Mapping):
                key = p.get("id") or p.get("item_id")
                if key is None and p.get("slug"):
                    key = self._by_slug.get(str(p.get("slug")))
                if key is None and p.get("ru_name"):
                    key = self._core_to_id.get(core_name(str(p["ru_name"])))
                if key is not None:
                    allowed.add(str(key))
            elif isinstance(p, str):
                if p in self.items:
                    allowed.add(p)
                elif p in self._by_slug:
                    allowed.add(self._by_slug[p])
                elif core_name(p) in self._core_to_id:
                    allowed.add(self._core_to_id[core_name(p)])
        return allowed

    def match(
        self,
        text: str,
        pool: Optional[Iterable[Any]] = None,
        accept: Any = None,
        limit: int = 5,
    ) -> FallbackMatchResult:
        q = normalize_text(text)
        if not q:
            return FallbackMatchResult(text, q, "none", None)
        allowed = self._allowed(pool)
        if allowed is not None and not allowed:
            allowed = None  # unknown pool => fall back to the full reward catalog

        # 1) exact alias / exact core lookup (score 100)
        hit = self._exact(q, allowed)
        if hit is not None:
            it = self.items[hit]
            cand = self._cand(it, 100.0, 100.0, 100.0)
            return FallbackMatchResult(text, q, "exact", it, 100.0, 100.0, [cand])

        # 2) fuzzy: WRatio over aliases -> top-24 items -> trigram cossine
        qg = _trigrams(q)
        best_w: dict[str, float] = {}
        for key, iid in self._choices:
            if allowed is not None and iid not in allowed:
                continue
            w = fuzz.WRatio(q, key)
            if w > best_w.get(iid, -1.0):
                best_w[iid] = w
        shortlist = sorted(best_w.items(), key=lambda kv: kv[1], reverse=True)[:24]
        scored: list[tuple[float, float, float, dict[str, Any]]] = []
        for iid, w in shortlist:
            trig = max(_cosine(qg, g) for g in self._grams[iid]) * 100.0
            score = WEIGHT_WRATIO * w + WEIGHT_TRIGRAM * trig
            scored.append((score, w, trig, self.items[iid]))
        scored.sort(key=lambda x: x[0], reverse=True)
        top = scored[:limit]
        cands = [self._cand(it, round(s, 2), round(w, 2), round(t, 2)) for s, w, t, it in top]
        if not top or top[0][0] < MIN_SCORE:
            return FallbackMatchResult(
                text, q, "none", None, round(top[0][0], 2) if top else 0.0,
                round(top[0][0] - top[1][0], 2) if len(top) > 1 else 0.0, cands,
            )
        margin = top[0][0] - top[1][0] if len(top) > 1 else 100.0
        status = "match" if (top[0][0] >= ACCEPT_SCORE and margin >= AMBIGUITY_MARGIN) else "ambiguous"
        return FallbackMatchResult(
            text, q, status, top[0][3], round(top[0][0], 2), round(margin, 2), cands
        )

    def _exact(self, q: str, allowed: Optional[set[str]]) -> Optional[str]:
        iid = self._alias_to_id.get(q)
        if iid and (allowed is None or iid in allowed):
            return iid
        iid = self._core_to_id.get(core_name(q))
        if iid and (allowed is None or iid in allowed):
            return iid
        return None

    @staticmethod
    def _cand(it: dict[str, Any], score: float, wratio: float, trigram: float) -> dict[str, Any]:
        return {
            "item_id": it["id"],
            "id": it["id"],
            "slug": it.get("slug"),
            "ru_name": it["ru_name"],
            "en_name": it.get("en_name", ""),
            "ducats": it.get("ducats"),
            "game_ref": it.get("game_ref", ""),
            "score": score,
            "wratio": wratio,
            "trigram": trigram,
        }


# --------------------------------------------------------------------------- factory
@dataclass
class Components:
    """Catalog + matcher pair plus the backend that produced it."""

    catalog: Any
    matcher: Any
    backend: str  # "core" | "fallback"
    notes: list[str] = field(default_factory=list)

    def close(self) -> None:
        for obj in (self.matcher, self.catalog):
            close = getattr(obj, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass


def _try_core_components() -> Components:
    """Build the real core Catalog/RewardMatcher (per docs/architecture.md §5.1)."""
    from havvframe.core.catalog import Catalog
    from havvframe.core.db import Database
    from havvframe.core.matching import RewardMatcher

    db = Database()
    ensure = getattr(db, "ensure_catalog", None)
    if callable(ensure):
        ensure()
    catalog = Catalog(db)
    matcher = RewardMatcher(catalog)
    return Components(catalog=catalog, matcher=matcher, backend="core")


def create_components(backend: str = "auto") -> Components:
    """Return catalog + matcher for the reward pipeline.

    ``backend``: ``"auto"`` prefers the core implementation and falls back to the
    bundled catalog/matcher; ``"core"`` requires core; ``"fallback"`` forces the
    autonomous path.
    """
    if backend not in ("auto", "core", "fallback"):
        raise ValueError(f"unknown backend: {backend!r}")
    notes: list[str] = []
    if backend in ("auto", "core"):
        try:
            comp = _try_core_components()
            if backend == "core" or hasattr(comp.matcher, "match"):
                return comp
        except Exception as exc:  # noqa: BLE001 - core may still be in development
            if backend == "core":
                raise
            notes.append(f"core unavailable ({type(exc).__name__}: {exc}); using fallback")
    try:
        catalog = FallbackCatalog()
        matcher = FallbackMatcher(catalog)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"cannot load fallback catalog/matcher: {type(exc).__name__}: {exc}") from exc
    return Components(catalog=catalog, matcher=matcher, backend="fallback", notes=notes)
