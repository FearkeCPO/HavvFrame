"""Fuzzy matching of RU OCR reward strings against the catalog reward pool.

Production port of ``research/data/matcher.py`` (see docs/research/market-data.md
§5).  For each reward item a set of normalized alias keys is built:

* ``normalize(ru_name)`` - lower-case, ``ё -> е``, Latin OCR homoglyphs folded to
  Cyrillic, punctuation dropped;
* ``canonicalize(ru_name)`` - the "core" name: the blueprint marker ``Чертёж:`` /
  ``(Чертеж)`` / ``чертеж`` removed anywhere;
* blueprints additionally get ``"чертеж " + core`` and ``core + " чертеж"``;
* the four non-market special rewards (Forma BP, Exilus Weapon Adapter BP, Kuva,
  Riven Sliver) get the same extra aliases the research matcher used.

Scoring: ``0.65 * rapidfuzz.fuzz.WRatio(query, key) + 0.35 * trigram_cosine * 100``
over the best alias per item, shortlisting the 24 best WRatio items first.  The
candidate pool can be narrowed to the rewards of the current relic(s) (from EE.log)
which makes degraded OCR unambiguous.  Thresholds: accept 78 / reject below 60 /
ambiguity margin 4 by default; clean card text can use the stricter 92/5 preset
(:data:`CARD_THRESHOLDS`, :meth:`RewardMatcher.match_card`).

Public API::

    matcher = RewardMatcher(catalog)                      # 618 reward items
    res = matcher.match("Чертёж: Джайра Прайм: Система")   # full scope
    res = matcher.match(text, pool=catalog.reward_pool([uid]))  # 6-item scope
    res = matcher.match(text, accept=(92.0, 5.0))          # clean-card preset
    matcher.canonicalize(text)                             # also a module function

``MatchResult.item`` is the full catalog item dict (or ``None`` for ``none``);
``MatchResult.candidates`` are item dicts extended with ``item_id``, ``score``,
``wratio`` and ``trigram`` (best first).
"""
from __future__ import annotations

import collections
import math
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from rapidfuzz import fuzz

from .catalog import normalize_game_ref

__all__ = [
    "RewardMatcher",
    "MatchResult",
    "Thresholds",
    "ACCEPT_SCORE",
    "MIN_SCORE",
    "AMBIGUITY_MARGIN",
    "DEFAULT_THRESHOLDS",
    "CARD_THRESHOLDS",
    "SPECIAL_ALIASES",
    "fold_homoglyphs",
    "normalize",
    "canonicalize",
    "core_name",
    "build_aliases",
    "trigram_counts",
    "cosine",
]

# Latin -> Cyrillic look-alikes (only applied for the RU reward scope).
_HOMOGLYPHS = str.maketrans({
    "A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "K": "К", "M": "М",
    "O": "О", "P": "Р", "T": "Т", "X": "Х", "Y": "У",
    "a": "а", "c": "с", "e": "е", "o": "о", "p": "р", "x": "х", "y": "у",
    "k": "к", "m": "м", "t": "т", "h": "н",
})

_PUNCT_RE = re.compile(r"[^\wа-яa-z0-9]+", re.UNICODE)
_BP_PAREN_RE = re.compile(r"\(\s*черт[её]ж\s*\)", re.IGNORECASE)
_BP_PREFIX_RE = re.compile(r"^\s*черт[её]ж\s*:?\s*", re.IGNORECASE)
_BP_ANY_RE = re.compile(r"(?<![а-яёa-z0-9])черт[её]ж(?![а-яёa-z0-9])", re.IGNORECASE)
_ASCII_BP_SUFFIX_RE = re.compile(r"\(\s*черт[её]ж\s*\)\s*$", re.IGNORECASE)
# Quantity prefix on special-reward cards: "1 200 X Кува", "200 X Кува", "1200x Kuva"
# (the game renders Kuva as "1 200 X Кува"; OCR may drop the leading 1).  Stripped in
# canonicalize() so the card matches the special item "Кува" exactly (live 2026-12-20).
_QTY_PREFIX_RE = re.compile(r"^\d+(?:\s+\d+)*\s*[xх×]\s+")

# Default thresholds (calibrated in research/data/test_matcher.py, see report §5.4)
ACCEPT_SCORE = 78.0      # confident single match
MIN_SCORE = 60.0         # below -> reject as "not a reward"
AMBIGUITY_MARGIN = 4.0   # top1-top2 closer than this -> ambiguous
WEIGHT_WRATIO = 0.65
WEIGHT_TRIGRAM = 0.35
TRIGRAM_N = 3
SHORTLIST_SIZE = 24


@dataclass(frozen=True)
class Thresholds:
    """Score thresholds for :meth:`RewardMatcher.match`."""

    accept: float = ACCEPT_SCORE
    min_score: float = MIN_SCORE
    margin: float = AMBIGUITY_MARGIN


DEFAULT_THRESHOLDS = Thresholds()
#: Preset for clean, fully OCR'd reward cards (accept >= 92 and margin >= 5).
CARD_THRESHOLDS = Thresholds(accept=92.0, min_score=MIN_SCORE, margin=5.0)

#: Extra in-game aliases for the four non-market special rewards (keyed by game_ref).
SPECIAL_ALIASES: dict[str, tuple[str, ...]] = {
    "/Lotus/Types/Recipes/Components/FormaBlueprint": (
        "Форма (Чертеж)", "Чертеж Формы", "Форма",
    ),
    "/Lotus/Types/Recipes/Components/WeaponUtilityUnlockerBlueprint": (
        "Адаптер Эксилус для оружия (Чертеж)",
    ),
    "/Lotus/Types/Items/MiscItems/Kuva": (
        "1200X Kuva", "1200 Кува", "Кува 1200",
    ),
    "/Lotus/Types/Items/MiscItems/RivenFragment": (
        "Riven Sliver",
    ),
}


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return "" if value is None else str(value)


def fold_homoglyphs(text: str) -> str:
    """Fold Latin OCR look-alikes (A, B, C, E, ...) to Cyrillic."""
    return _text(text).translate(_HOMOGLYPHS)


def normalize(text: Any) -> str:
    """Lowercase, ``ё -> е``, fold homoglyphs, drop punctuation, collapse spaces."""
    s = fold_homoglyphs(_text(text)).lower().replace("ё", "е")
    s = _PUNCT_RE.sub(" ", s)
    return " ".join(s.split())


def canonicalize(text: Any) -> str:
    """Normalized "core" name with the blueprint marker removed anywhere.

    ``"Чертёж: Джайра Прайм: Система"``, ``"Джайра Прайм: Система (Чертеж)"`` and
    ``"чертеж джайра прайм система"`` all canonicalize to ``"джайра прайм система"``.
    Used both for alias keys and for the exact-match fast path.
    """
    s = fold_homoglyphs(_text(text)).lower().replace("ё", "е")
    s = _BP_PAREN_RE.sub(" ", s)
    s = _BP_PREFIX_RE.sub("", s)
    s = _BP_ANY_RE.sub(" ", s)
    s = _PUNCT_RE.sub(" ", s)
    s = " ".join(s.split())
    return _QTY_PREFIX_RE.sub("", s)


#: Alias kept for parity with the research prototype.
core_name = canonicalize


def _fold_й(text: str) -> str:
    """OCR tolerance: Tesseract reads «Прайм» as «Праим» (й -> и).

    Used only for *extra* exact-match alias keys (see ``_index_item``): the main
    normalize()/fuzzy path (and its research benchmark numbers) is unchanged.
    No two catalog names collide after the fold.
    """
    return text.replace("й", "и")


def trigram_counts(s: str) -> collections.Counter:
    """Character 3-gram counts of a space-padded string."""
    s = " " + s + " "
    return collections.Counter(s[i : i + TRIGRAM_N] for i in range(len(s) - TRIGRAM_N + 1))


def cosine(a: collections.Counter, b: collections.Counter) -> float:
    """Cosine similarity of two count vectors (0.0 for empty input)."""
    if not a or not b:
        return 0.0
    dot = sum(v * b.get(k, 0) for k, v in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def _is_blueprint(item: Mapping[str, Any]) -> bool:
    if item.get("is_blueprint"):
        return True
    ru = _text(item.get("ru_name")).strip()
    return bool(_ASCII_BP_SUFFIX_RE.search(ru))


def build_aliases(item: Mapping[str, Any]) -> list[str]:
    """Normalized search keys for one item (deduplicated, longest first)."""
    ru = _text(item.get("ru_name"))
    keys: set[str] = {normalize(ru), canonicalize(ru)}
    core = canonicalize(ru)
    if _is_blueprint(item) and core:
        keys.add("чертеж " + core)       # in-game: "Чертёж: <core>"
        keys.add(core + " чертеж")       # market:  "<core> (Чертеж)"
    game_ref = normalize_game_ref(item.get("game_ref") or "")
    for alias in SPECIAL_ALIASES.get(game_ref, ()):
        keys.add(normalize(alias))
        keys.add(canonicalize(alias))
    keys.discard("")
    return sorted(keys, key=len, reverse=True)


@dataclass
class MatchResult:
    """Result of :meth:`RewardMatcher.match`.

    Attributes
    ----------
    item:
        Catalog item dict for the best candidate (also for ``ambiguous``); ``None``
        when ``status == "none"``.
    status:
        ``"exact"`` (alias/core hit, score 100), ``"match"`` (confident),
        ``"ambiguous"`` (weak or tied), ``"none"`` (below the reject threshold).
    score:
        Score of the best candidate (0..100); 0.0 when there are no candidates.
    margin:
        ``top1 - top2`` score gap (100.0 when only one candidate exists).
    candidates:
        Up to ``limit`` candidate item dicts extended with ``item_id``, ``score``,
        ``wratio`` and ``trigram``; best first.
    text, normalized:
        The original query and its :func:`normalize` form.
    """

    item: dict[str, Any] | None = None
    status: str = "none"
    score: float = 0.0
    margin: float = 0.0
    candidates: list[dict[str, Any]] = field(default_factory=list)
    text: str = ""
    normalized: str = ""

    @property
    def best(self) -> dict[str, Any] | None:
        """Alias for :attr:`item` (research prototype naming)."""
        return self.item

    @property
    def item_id(self) -> str | None:
        return str(self.item.get("id")) if self.item is not None and self.item.get("id") else None

    @property
    def ok(self) -> bool:
        """True for confident results (``exact`` or ``match``)."""
        return self.status in ("exact", "match")


class RewardMatcher:
    """WRatio + trigram matcher over the catalog's relic-reward items.

    Parameters
    ----------
    catalog:
        :class:`havvframe.core.catalog.Catalog` (anything with ``all_rewards()`` and
        optional ``get_item``/``get_item_by_slug``/``find_item_by_game_ref`` for
        string pools).
    accept_score, min_score, ambiguity_margin:
        Default thresholds; override per call via ``accept=``.
    thresholds:
        A :class:`Thresholds` preset replacing the three defaults above.
    limit:
        Default number of candidates kept in :attr:`MatchResult.candidates`.
    """

    def __init__(
        self,
        catalog: Any,
        *,
        accept_score: float = ACCEPT_SCORE,
        min_score: float = MIN_SCORE,
        ambiguity_margin: float = AMBIGUITY_MARGIN,
        thresholds: Thresholds | None = None,
        limit: int = 5,
        weight_wratio: float = WEIGHT_WRATIO,
        weight_trigram: float = WEIGHT_TRIGRAM,
    ) -> None:
        if thresholds is not None:
            accept_score, min_score, ambiguity_margin = (
                thresholds.accept,
                thresholds.min_score,
                thresholds.margin,
            )
        self.catalog = catalog
        self.accept_score = float(accept_score)
        self.min_score = float(min_score)
        self.ambiguity_margin = float(ambiguity_margin)
        self.limit = max(1, int(limit))
        self.weight_wratio = float(weight_wratio)
        self.weight_trigram = float(weight_trigram)

        self._lock = threading.RLock()
        self._items: dict[str, dict[str, Any]] = {}
        self._alias_grams: dict[str, list[collections.Counter]] = {}
        self._alias_to_id: dict[str, str] = {}
        self._core_to_id: dict[str, str] = {}
        self._choices_keys: list[str] = []
        self._choices_ids: list[str] = []

        for item in catalog.all_rewards():
            self._index_item(item)

    # ------------------------------------------------------------------ indexing
    def _index_item(self, item: Mapping[str, Any]) -> str | None:
        """Add/ensure an item in the alias index; return its id (or ``None``)."""
        with self._lock:
            iid_raw = item.get("id") or item.get("item_id") or item.get("slug") or item.get("ru_name")
            if not iid_raw:
                return None
            iid = str(iid_raw)
            if iid in self._items:
                return iid
            entry = dict(item)
            entry["id"] = iid
            entry["tags"] = list(item.get("tags") or [])
            keys = build_aliases(entry)
            if not keys:
                return None
            self._items[iid] = entry
            self._alias_grams[iid] = [trigram_counts(k) for k in keys]
            for key in keys:
                self._choices_keys.append(key)
                self._choices_ids.append(iid)
                self._alias_to_id.setdefault(key, iid)
                folded = _fold_й(key)
                if folded != key:
                    self._alias_to_id.setdefault(folded, iid)
            core = canonicalize(entry.get("ru_name"))
            if core:
                self._core_to_id.setdefault(core, iid)
                self._core_to_id.setdefault(_fold_й(core), iid)
            return iid

    def _candidate(self, iid: str, score: float, wratio: float, trigram: float) -> dict[str, Any]:
        item = self._items[iid]
        cand = dict(item)
        cand["tags"] = list(item.get("tags") or [])
        cand["item_id"] = iid
        cand["score"] = score
        cand["wratio"] = wratio
        cand["trigram"] = trigram
        return cand

    # ------------------------------------------------------------------ public API
    @property
    def indexed_reward_ids(self) -> list[str]:
        """Ids of the reward items currently in the alias index (618 at init)."""
        with self._lock:
            return list(self._items)

    def canonicalize(self, text: Any) -> str:
        """Instance alias of the module-level :func:`canonicalize`."""
        return canonicalize(text)

    def normalize(self, text: Any) -> str:
        """Instance alias of the module-level :func:`normalize`."""
        return normalize(text)

    def _lookup_pool_string(self, value: str) -> dict[str, Any] | None:
        catalog = self.catalog
        if catalog is None:
            return None
        for getter in ("get_item", "get_item_by_slug", "find_item_by_game_ref"):
            func = getattr(catalog, getter, None)
            if func is None:
                continue
            try:
                item = func(value)
            except Exception:
                item = None
            if item:
                return item
        return None

    def _relic_pool_items(self, uid: str) -> list[dict[str, Any]]:
        """Rewards of a relic uid as a convenience pool (``pool=[relic_uid]``)."""
        catalog = self.catalog
        if catalog is None:
            return []
        try:
            relic = catalog.relic_by_uid(uid)
            if relic is None:
                return []
            return list(catalog.reward_pool([relic["uid"]]))
        except Exception:
            return []

    def _resolve_pool(self, pool: Any) -> set[str] | None:
        """Turn a ``pool`` argument into a set of allowed item ids (``None`` = all).

        Accepted entries: item dicts (``Catalog.reward_pool`` / ``all_rewards``
        rows), item ids, slugs, game refs, and - as a convenience for callers that
        only have EE.log data - relic ``uid`` strings / relic dicts (their drop table
        becomes the pool).  Unknown entries are ignored; if nothing resolves the full
        reward scope is used.
        """
        if pool is None:
            return None
        if isinstance(pool, (str, Mapping)):
            entries: list[Any] = [pool]
        else:
            try:
                entries = list(pool)
            except TypeError:
                entries = [pool]
        if not entries:
            return None
        allowed: set[str] = set()

        def _add_relic(uid: str) -> None:
            for extra in self._relic_pool_items(uid):
                extra_id = self._index_item(extra)
                if extra_id:
                    allowed.add(extra_id)

        for entry in entries:
            iid: str | None = None
            if isinstance(entry, Mapping):
                raw_id = entry.get("id") or entry.get("item_id")
                if raw_id and str(raw_id) in self._items:
                    iid = str(raw_id)
                elif raw_id:
                    item = self._lookup_pool_string(str(raw_id)) if self.catalog is not None else None
                    if item is not None:
                        iid = self._index_item(item)
                elif entry.get("ru_name"):
                    iid = self._index_item(entry)
                elif entry.get("uid"):
                    _add_relic(str(entry["uid"]))
            elif isinstance(entry, str):
                if entry in self._items:
                    iid = entry
                else:
                    item = self._lookup_pool_string(entry)
                    if item is not None:
                        iid = self._index_item(item)
                    else:
                        _add_relic(entry)
            if iid:
                allowed.add(iid)
        return allowed or None

    def _exact(self, q: str, allowed: set[str] | None) -> dict[str, Any] | None:
        iid = self._alias_to_id.get(q)
        if iid and (allowed is None or iid in allowed):
            return self._items[iid]
        core = canonicalize(q)
        if core:
            iid = self._core_to_id.get(core)
            if iid and (allowed is None or iid in allowed):
                return self._items[iid]
        return None

    def match(
        self,
        text: Any,
        pool: Iterable[Any] | str | Mapping[str, Any] | None = None,
        accept: float | tuple[float, ...] | Mapping[str, Any] | Thresholds | None = None,
        *,
        min_score: float | None = None,
        margin: float | None = None,
        limit: int | None = None,
    ) -> MatchResult:
        """Match an OCR string to a reward item.

        Parameters
        ----------
        text:
            OCR text (any case, with or without ``Чертёж:`` / ``(Чертеж)``).
        pool:
            Optional candidate restriction.  Accepts an iterable of item dicts (as
            returned by ``Catalog.reward_pool``), item ids / slugs / game refs, or a
            single such value.  ``None`` or an empty pool means the full 618-item
            reward scope.  Unknown pool entries are ignored.
        accept:
            Per-call threshold override: ``float`` (accept score), ``(accept, margin)``
            tuple, ``Thresholds`` preset, or mapping with ``accept``/``min_score``/
            ``margin`` keys.  ``None`` uses the matcher defaults (78/60/4).
            Clean cards: ``accept=(92.0, 5.0)`` or :meth:`match_card`.
        min_score, margin, limit:
            Optional per-call overrides of the reject threshold, ambiguity margin and
            candidate count.
        """
        raw_text = _text(text)
        accept_score, min_thr, margin_thr = self._thresholds(accept, min_score=min_score, margin=margin)
        n_limit = self.limit if limit is None else max(1, int(limit))

        q = normalize(raw_text)
        if not q:
            return MatchResult(None, "none", 0.0, 0.0, [], raw_text, q)

        allowed = self._resolve_pool(pool)

        # 1) exact alias / canonical core lookup (fast path, score 100)
        exact = self._exact(q, allowed)
        if exact is not None:
            iid = str(exact["id"])
            cand = self._candidate(iid, 100.0, 100.0, 100.0)
            item = dict(exact)
            item["tags"] = list(exact.get("tags") or [])
            return MatchResult(item, "exact", 100.0, 100.0, [cand], raw_text, q)

        # 2) fuzzy: WRatio over all aliases -> best 24 items; trigram over those
        with self._lock:
            keys = list(self._choices_keys)
            ids = list(self._choices_ids)
            grams = self._alias_grams
            items = self._items
        qg = trigram_counts(q)
        best_w: dict[str, float] = {}
        for key, iid in zip(keys, ids):
            if allowed is not None and iid not in allowed:
                continue
            w = float(fuzz.WRatio(q, key))
            if w > best_w.get(iid, -1.0):
                best_w[iid] = w
        shortlist = sorted(best_w.items(), key=lambda kv: kv[1], reverse=True)[:SHORTLIST_SIZE]

        scored: list[tuple[str, float, float, float]] = []
        for iid, w in shortlist:
            c = max((cosine(qg, g) for g in grams[iid]), default=0.0) * 100.0
            score = self.weight_wratio * w + self.weight_trigram * c
            scored.append((iid, round(score, 2), round(w, 2), round(c, 2)))
        scored.sort(key=lambda row: row[1], reverse=True)
        if not scored:
            return MatchResult(None, "none", 0.0, 0.0, [], raw_text, q)

        top = scored[:n_limit]
        candidates = [self._candidate(iid, score, w, c) for iid, score, w, c in top]
        top_score = scored[0][1]
        margin_val = round(scored[0][1] - scored[1][1], 2) if len(scored) > 1 else 100.0

        if top_score < min_thr:
            return MatchResult(None, "none", top_score, margin_val, candidates, raw_text, q)

        best_item = items[scored[0][0]]
        if top_score >= accept_score and margin_val >= margin_thr:
            status = "match"
        else:
            status = "ambiguous"
        item = dict(best_item)
        item["tags"] = list(best_item.get("tags") or [])
        return MatchResult(item, status, top_score, margin_val, candidates, raw_text, q)

    def match_card(
        self,
        text: Any,
        pool: Iterable[Any] | str | Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> MatchResult:
        """Match a clean reward-card line with the strict 92/5 preset."""
        kwargs.setdefault("accept", CARD_THRESHOLDS)
        return self.match(text, pool=pool, **kwargs)

    def _thresholds(
        self,
        accept: Any,
        *,
        min_score: float | None = None,
        margin: float | None = None,
    ) -> tuple[float, float, float]:
        a, mn, mg = self.accept_score, self.min_score, self.ambiguity_margin
        if accept is not None:
            if isinstance(accept, Thresholds):
                a, mn, mg = accept.accept, accept.min_score, accept.margin
            elif isinstance(accept, Mapping):
                a = float(accept.get("accept", a))
                mn = float(accept.get("min_score", accept.get("min", mn)))
                mg = float(accept.get("margin", accept.get("ambiguity_margin", mg)))
            elif isinstance(accept, (tuple, list)):
                values = [float(v) for v in accept]
                if len(values) == 1:
                    a = values[0]
                elif len(values) == 2:
                    a, mg = values
                elif len(values) >= 3:
                    a, mn, mg = values[0], values[1], values[2]
                else:
                    raise ValueError("accept tuple must contain 1-3 numbers")
            else:
                a = float(accept)
        if min_score is not None:
            mn = float(min_score)
        if margin is not None:
            mg = float(margin)
        return a, mn, mg
