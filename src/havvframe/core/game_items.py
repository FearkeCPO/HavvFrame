"""Read-only offline registry of all Warframe game items (WFCD warframe-items).

The registry is a small gzip-JSON projection of the public MIT dataset
(``WFCD/warframe-items``, pinned commit recorded in the asset metadata) built by
``scripts/build_game_items_registry.py``.  It complements, but never replaces, the
trade-oriented :class:`havvframe.core.catalog.Catalog` (WFM catalog): base
warframes/weapons, generic components, resources and all other WFCD items live
here, keyed by their in-game ``uniqueName``.

Nothing in this module touches the network or writes to the asset.  Loading is
lazy: :func:`get_game_items` builds the default registry on first use; construct
:class:`GameItemRegistry` directly to load an explicit file.  A missing or
corrupt asset raises :class:`GameItemsError`.

Search keys ("aliases") are pre-normalized:

* English names use :func:`normalize_en` (lowercase, punctuation dropped);
* Russian names use :func:`havvframe.core.matching.normalize` (OCR homoglyphs
  folded, ``ё -> е``);
* generic components get parent-qualified keys such as ``"эш каркас"`` /
  ``"ash chassis"`` plus blueprint forms (``"чертеж вирм прайм"`` /
  ``"вирм прайм чертеж"`` and their English counterparts).

Aliases are not guaranteed to be unique: e.g. ``"blueprint"`` or ``"каркас"``
match many parts.  :meth:`GameItemRegistry.lookup_by_alias` returns a record only
when the match is unambiguous; :meth:`find_by_alias` returns every match.
``StoreItems`` duplicates (same item under two ``uniqueName`` variants) collapse
to the canonical non-``StoreItems`` record for name lookups while
:meth:`GameItemRegistry.get` still honours an explicitly supplied raw ref.
"""
from __future__ import annotations

import gzip
import json
import re
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterator, Mapping

from .catalog import game_ref_basename, normalize_game_ref
from .matching import normalize
from .paths import game_items_asset_path

__all__ = [
    "GameItem",
    "GameItemRegistry",
    "GameItemsError",
    "get_game_items",
    "normalize_en",
]

_PUNCT_RE = re.compile(r"[^\w]+", re.UNICODE)


class GameItemsError(RuntimeError):
    """Raised when the offline game-item registry asset cannot be read or validated."""


def normalize_en(text: Any) -> str:
    """Normalize an English item name/search query (lowercase, punctuation -> space)."""
    s = "" if text is None else str(text)
    s = s.lower().replace("ё", "е")
    s = _PUNCT_RE.sub(" ", s)
    return " ".join(s.split())


def _query_keys(text: Any) -> tuple[str, ...]:
    """Normalized lookup keys for a user query (both EN and RU/OCR normalization)."""
    if not isinstance(text, str) or not text.strip():
        return ()
    keys: list[str] = []
    for key in (normalize(text), normalize_en(text)):
        if key and key not in keys:
            keys.append(key)
    return tuple(keys)


@dataclass(frozen=True, slots=True)
class GameItem:
    """One immutable game-item record from the offline registry.

    ``kind`` is the WFCD source collection (one of the 19 item JSON files),
    ``category``/``type`` are WFCD's own fields (``type`` may be empty),
    ``parent_refs`` are the raw ``parentUniqueNames`` and ``aliases`` are the
    pre-normalized search keys described in the module docstring.
    """

    game_ref: str
    en_name: str
    ru_name: str
    kind: str
    type: str
    category: str
    tradable: bool
    is_blueprint: bool
    parent_refs: tuple[str, ...]
    aliases: tuple[str, ...]

    @property
    def display_name(self) -> str:
        """Russian name when available, otherwise the English name."""
        return self.ru_name or self.en_name

    @property
    def normalized_ref(self) -> str:
        """Canonical lookup form of :attr:`game_ref` (``StoreItems`` stripped)."""
        return normalize_game_ref(self.game_ref)


def _metadata_mapping(value: Any) -> Mapping[str, str]:
    if not isinstance(value, dict):
        return MappingProxyType({})
    return MappingProxyType({str(k): str(v) for k, v in value.items()})


def _load_payload(path: Path) -> dict[str, Any]:
    try:
        blob = path.read_bytes()
    except OSError as exc:
        raise GameItemsError(f"cannot read game-item registry asset {path}: {exc}") from exc
    try:
        payload = json.loads(gzip.decompress(blob).decode("utf-8"))
    except (OSError, EOFError, zlib.error, UnicodeDecodeError, ValueError) as exc:
        raise GameItemsError(f"game-item registry asset {path} is corrupt: {exc}") from exc
    if not isinstance(payload, dict):
        raise GameItemsError(f"game-item registry asset {path} has no JSON object root")
    return payload


def _record_from_mapping(raw: Any, index: int) -> GameItem:
    if not isinstance(raw, dict):
        raise ValueError(f"item #{index} is not an object")

    def text(key: str) -> str:
        value = raw.get(key)
        if not isinstance(value, str):
            raise ValueError(f"item #{index} has no string {key!r}")
        return value

    def bool_field(key: str) -> bool:
        value = raw.get(key)
        if not isinstance(value, bool):
            raise ValueError(f"item #{index} has no boolean {key!r}")
        return value

    def string_list(key: str) -> tuple[str, ...]:
        value = raw.get(key)
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError(f"item #{index} has no list-of-strings {key!r}")
        return tuple(value)

    game_ref = text("game_ref")
    if not game_ref.strip():
        raise ValueError(f"item #{index} has an empty game_ref")
    aliases = string_list("aliases")
    if any(not alias for alias in aliases):
        raise ValueError(f"item #{index} has an empty alias")
    return GameItem(
        game_ref=game_ref,
        en_name=text("en_name"),
        ru_name=text("ru_name"),
        kind=text("kind"),
        type=text("type"),
        category=text("category"),
        tradable=bool_field("tradable"),
        is_blueprint=bool_field("is_blueprint"),
        parent_refs=string_list("parent_refs"),
        aliases=aliases,
    )


class GameItemRegistry:
    """Immutable, thread-safe-by-construction index over the game-item asset.

    Parameters
    ----------
    path:
        Explicit ``.json.gz`` asset path.  ``None`` loads the shipped
        ``assets/havvframe_game_items.json.gz`` (dev tree or PyInstaller bundle).
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else game_items_asset_path()
        payload = _load_payload(self.path)
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise GameItemsError(f"game-item registry asset {self.path} has no 'items' list")
        count = payload.get("count")
        if isinstance(count, bool) or not isinstance(count, int):
            raise GameItemsError(f"game-item registry asset {self.path} has no integer 'count'")
        if count != len(raw_items):
            raise GameItemsError(
                f"game-item registry asset {self.path} is inconsistent: "
                f"count={count}, items={len(raw_items)}"
            )
        try:
            records = tuple(_record_from_mapping(raw, i) for i, raw in enumerate(raw_items))
        except ValueError as exc:
            raise GameItemsError(f"game-item registry asset {self.path} is invalid: {exc}") from exc
        if len({record.game_ref for record in records}) != len(records):
            raise GameItemsError(
                f"game-item registry asset {self.path} contains duplicate game_ref values"
            )

        self._records: tuple[GameItem, ...] = records
        self.count = len(records)
        self.schema_version = payload.get("schema_version")
        self.source = str(payload.get("source", ""))
        self.source_url = str(payload.get("source_url", ""))
        self.commit = str(payload.get("commit", ""))
        self.generated_at = str(payload.get("generated_at", ""))
        self.license = str(payload.get("license", ""))
        self.copyright = str(payload.get("copyright", ""))
        self.attribution = str(payload.get("attribution", ""))
        self.source_sha256: Mapping[str, str] = _metadata_mapping(payload.get("source_sha256"))

        self._by_ref: dict[str, GameItem] = {record.game_ref: record for record in records}
        self._order: dict[str, int] = {record.game_ref: i for i, record in enumerate(records)}
        by_norm: dict[str, list[GameItem]] = {}
        by_basename: dict[str, list[GameItem]] = {}
        for record in records:
            norm_ref = record.normalized_ref
            by_norm.setdefault(norm_ref, []).append(record)
            by_basename.setdefault(game_ref_basename(record.game_ref).lower(), []).append(record)
        self._by_norm: dict[str, tuple[GameItem, ...]] = {
            key: tuple(group) for key, group in by_norm.items()
        }
        self._canonical_by_norm: dict[str, GameItem] = {
            key: next((r for r in group if r.game_ref == key), min(group, key=lambda r: r.game_ref))
            for key, group in self._by_norm.items()
        }
        self._by_basename: dict[str, tuple[GameItem, ...]] = {
            key: tuple(group) for key, group in by_basename.items()
        }
        by_alias: dict[str, list[GameItem]] = {}
        for record in records:
            for alias in record.aliases:
                by_alias.setdefault(alias, []).append(record)
        self._by_alias: dict[str, tuple[GameItem, ...]] = {
            key: tuple(group) for key, group in by_alias.items()
        }
        self._ru_name_count = sum(1 for record in records if record.ru_name)

    # ------------------------------------------------------------------ container API
    def __len__(self) -> int:
        return len(self._records)

    def __iter__(self) -> Iterator[GameItem]:
        return iter(self._records)

    def __contains__(self, game_ref: object) -> bool:
        return isinstance(game_ref, str) and self.get(game_ref) is not None

    @property
    def records(self) -> tuple[GameItem, ...]:
        """All 10,567 records, in stable ``game_ref`` order."""
        return self._records

    @property
    def ru_name_count(self) -> int:
        """Number of records with a non-empty Russian name."""
        return self._ru_name_count

    @property
    def alias_count(self) -> int:
        """Number of distinct normalized alias keys."""
        return len(self._by_alias)

    # ------------------------------------------------------------------ game refs
    def get(self, game_ref: Any) -> GameItem | None:
        """Return a record by game ref (raw ``uniqueName`` or a normalized variant).

        A raw exact ref wins (so a ``StoreItems`` duplicate can be addressed
        explicitly).  Otherwise the input goes through
        :func:`havvframe.core.catalog.normalize_game_ref`; a unique normalized
        ref or basename resolves to the canonical non-``StoreItems`` record when
        several raw spellings share it.  Ambiguous basenames return ``None``.
        """
        if not isinstance(game_ref, str):
            return None
        raw = game_ref.strip()
        if not raw:
            return None
        record = self._by_ref.get(raw)
        if record is not None:
            return record
        norm = normalize_game_ref(raw)
        if not norm:
            return None
        group = self._by_norm.get(norm)
        if group is not None:
            return self._canonical_by_norm[norm]
        basename = game_ref_basename(norm).lower()
        if not basename:
            return None
        candidates = self._by_basename.get(basename, ())
        groups = {candidate.normalized_ref for candidate in candidates}
        if len(groups) != 1:
            return None
        return self._canonical_by_norm[next(iter(groups))]

    def parents(self, item: GameItem | str) -> tuple[GameItem, ...]:
        """Resolve an item's raw parent refs against the registry (unresolved refs skipped)."""
        record = item if isinstance(item, GameItem) else self.get(item)
        if record is None:
            return ()
        return tuple(
            parent for ref in record.parent_refs if (parent := self.get(ref)) is not None
        )

    # ------------------------------------------------------------------ names and aliases
    def find_by_alias(self, text: Any) -> list[GameItem]:
        """Every record matching ``text`` exactly by a normalized alias (ordered by ``game_ref``)."""
        wanted: dict[str, None] = {}
        for key in _query_keys(text):
            for record in self._by_alias.get(key, ()):
                wanted[record.game_ref] = None
        return sorted((self._by_ref[ref] for ref in wanted), key=lambda r: self._order[r.game_ref])

    def lookup_by_alias(self, text: Any) -> GameItem | None:
        """Return the unique record for a normalized alias, or ``None`` if unknown/ambiguous.

        Records that share one normalized game ref (``StoreItems`` duplicates)
        count as one item and resolve to the canonical record.
        """
        matches = self.find_by_alias(text)
        if not matches:
            return None
        groups = {record.normalized_ref for record in matches}
        if len(groups) != 1:
            return None
        return self._canonical_by_norm[next(iter(groups))]

    def search(self, text: Any, *, limit: int = 50) -> list[GameItem]:
        """Case/punctuation-insensitive substring search over raw-name aliases.

        Exact alias hits come first, then prefix hits, then substring hits;
        ties are ordered by normalized English name and ``game_ref``.  Equivalent
        ``StoreItems`` records are collapsed to the canonical record.
        """
        keys = _query_keys(text)
        if not keys or limit <= 0:
            return []
        # norm_ref -> (best rank, canonical record); rank 0 exact, 1 prefix, 2 substring
        found: dict[str, tuple[int, GameItem]] = {}
        for record in self._records:
            best = 3
            for alias in record.aliases:
                for key in keys:
                    if alias == key:
                        best = 0
                    elif best > 1 and alias.startswith(key):
                        best = 1
                    elif best > 2 and key in alias:
                        best = 2
                    if best == 0:
                        break
                if best == 0:
                    break
            if best == 3:
                continue
            norm_ref = record.normalized_ref
            current = found.get(norm_ref)
            if current is None or best < current[0]:
                found[norm_ref] = (best, self._canonical_by_norm[norm_ref])
        ordered = sorted(
            found.values(),
            key=lambda row: (row[0], normalize_en(row[1].en_name), row[1].game_ref),
        )
        return [record for _rank, record in ordered[:limit]]


@lru_cache(maxsize=1)
def get_game_items() -> GameItemRegistry:
    """Lazily load and cache the shipped offline registry (no network)."""
    return GameItemRegistry()
