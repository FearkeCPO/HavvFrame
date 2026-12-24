#!/usr/bin/env python3
"""Build the offline full-game item registry from the public WFCD dataset.

Source: https://github.com/WFCD/warframe-items (MIT, Copyright (c) 2017 Kaptard),
pinned to :data:`WFCD_COMMIT`.  Only the 19 item JSON collections and
``data/json/i18n/ru.json`` are read; no images or other source files are fetched
or bundled.  Warframe game data belongs to Digital Extremes.

Usage (network download from the pinned commit into a temporary directory)::

    .venv\\Scripts\\python.exe scripts\\build_game_items_registry.py

Or from an already downloaded ``data/json`` directory (no network)::

    .venv\\Scripts\\python.exe scripts\\build_game_items_registry.py ^
        --source-dir path\\to\\data\\json

The output is ``assets/havvframe_game_items.json.gz`` (tracked, read-only at
runtime).  Gzip headers use mtime=0 and JSON is key-sorted, so reruns are
byte-identical when ``--generated-at`` is pinned to the same UTC timestamp.  A
normal run records the current UTC time in ``generated_at``.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.request
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
_SRC = ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from havvframe.core.catalog import normalize_game_ref  # noqa: E402
from havvframe.core.game_items import normalize_en  # noqa: E402
from havvframe.core.matching import build_aliases, normalize  # noqa: E402

WFCD_REPO = "WFCD/warframe-items"
WFCD_COMMIT = "a4ee6215fd471469ecf33df14d62a720bea37d61"
WFCD_SOURCE_URL = f"https://github.com/{WFCD_REPO}"
WFCD_RAW_BASE = f"https://raw.githubusercontent.com/{WFCD_REPO}/{WFCD_COMMIT}/data/json"
WFCD_LICENSE = "MIT"
WFCD_LICENSE_URL = f"https://github.com/{WFCD_REPO}/blob/{WFCD_COMMIT}/LICENSE"
WFCD_COPYRIGHT = "Copyright (c) 2017 Kaptard"
WFCD_ATTRIBUTION = (
    "Game item data from WFCD/warframe-items (MIT License, Copyright (c) 2017 Kaptard). "
    "Warframe game data and names belong to Digital Extremes; this project is not "
    "affiliated with or endorsed by Digital Extremes."
)

SCHEMA_VERSION = 1
ITEM_FILES = (
    "Warframes.json",
    "Components.json",
    "Mods.json",
    "Relics.json",
    "Misc.json",
    "Melee.json",
    "Resources.json",
    "Primary.json",
    "Arcanes.json",
    "Gear.json",
    "Secondary.json",
    "Railjack.json",
    "Fish.json",
    "Pets.json",
    "SentinelWeapons.json",
    "Arch-Gun.json",
    "Sentinels.json",
    "Arch-Melee.json",
    "Archwing.json",
)
RU_I18N_FILE = "i18n/ru.json"
SOURCE_FILES = ITEM_FILES + (RU_I18N_FILE,)
ASSET_PATH = ROOT / "assets" / "havvframe_game_items.json.gz"

_EN_BLUEPRINT_SUFFIX_RE = re.compile(r"\s*blueprint\s*$", re.IGNORECASE)


def normalize_generated_at(value: str | None) -> str:
    """Return an ISO-8601 UTC timestamp (``YYYY-MM-DDTHH:MM:SSZ``)."""
    if value is None:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"--generated-at is not an ISO-8601 timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _raw_items(source_items: Sequence[tuple[str, Mapping[str, Any]]]) -> list[dict[str, Any]]:
    """Project source objects to compact raw records (still without aliases)."""
    records: list[dict[str, Any]] = []
    seen_refs: set[str] = set()
    for kind, obj in source_items:
        if not isinstance(obj, Mapping):
            raise ValueError(f"{kind}: item is not a JSON object")
        ref = obj.get("uniqueName")
        if not isinstance(ref, str) or not ref.strip():
            raise ValueError(f"{kind}: item has no uniqueName")
        ref = ref.strip()
        if ref in seen_refs:
            raise ValueError(f"duplicate uniqueName: {ref}")
        seen_refs.add(ref)
        en_name = obj.get("name")
        if not isinstance(en_name, str) or not en_name.strip():
            raise ValueError(f"{ref}: item has no English name")
        raw_parents = obj.get("parentUniqueNames") or []
        if not isinstance(raw_parents, list) or not all(isinstance(p, str) for p in raw_parents):
            raise ValueError(f"{ref}: parentUniqueNames is not a list of strings")
        category = obj.get("category")
        item_type = obj.get("type")
        records.append(
            {
                "game_ref": ref,
                "en_name": en_name.strip(),
                "kind": str(kind),
                "type": "" if item_type is None else str(item_type),
                "category": "" if category is None else str(category),
                "tradable": bool(obj.get("tradable")),
                "is_blueprint": bool(en_name.strip().lower().endswith("blueprint")),
                "parent_refs": list(raw_parents),
            }
        )
    records.sort(key=lambda record: record["game_ref"])
    return records


def _ru_names(ru_i18n: Mapping[str, Any]) -> dict[str, str]:
    """Extract only ``name`` from the WFCD i18n objects (no descriptions/abilities)."""
    names: dict[str, str] = {}
    for key, value in ru_i18n.items():
        if isinstance(key, str) and isinstance(value, Mapping):
            name = value.get("name")
            if isinstance(name, str) and name.strip():
                names[key] = name.strip()
    return names


def _add_english_aliases(
    keys: set[str], en_name: str, *, is_blueprint: bool, category: str
) -> None:
    normalized = normalize_en(en_name)
    if not normalized:
        return
    keys.add(normalized)
    if is_blueprint:
        core = normalize_en(_EN_BLUEPRINT_SUFFIX_RE.sub("", en_name))
        if core and core != "blueprint":
            keys.update({"blueprint " + core, core + " blueprint"})
    elif category == "Components":
        # Component drops are shown in-game with a blueprint marker as well.
        keys.update({"blueprint " + normalized, normalized + " blueprint"})


def _base_aliases(record: Mapping[str, Any]) -> set[str]:
    """Aliases from the item's own names, before any parent-qualified keys."""
    keys: set[str] = set()
    _add_english_aliases(
        keys,
        record["en_name"],
        is_blueprint=bool(record["is_blueprint"]),
        category=record["category"],
    )
    # Reuse the WFM/OCR helper: it normalizes RU names with OCR homoglyph folding,
    # adds blueprint marker forms and the four SPECIAL_ALIASES entries.
    keys.update(
        build_aliases(
            {
                "ru_name": record["ru_name"],
                "game_ref": record["game_ref"],
                "is_blueprint": bool(record["is_blueprint"]) or record["category"] == "Components",
            }
        )
    )
    keys.discard("")
    return keys


def _parent_context(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[Mapping[str, Any], ...]]:
    by_norm_list: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        by_norm_list[normalize_game_ref(record["game_ref"])].append(record)
    return {norm: tuple(group) for norm, group in by_norm_list.items()}


def _component_aliases(
    records: Sequence[Mapping[str, Any]],
    base_aliases: Sequence[set[str]],
) -> list[set[str]]:
    """Parent-qualified aliases for every component with a resolved parent.

    Bare-name frequency is irrelevant (unique names like "Sheev Heatsink" also get
    the parent form); only aliases that resolve to one normalized game ref are kept.
    """
    by_norm = _parent_context(records)
    canonical = {
        norm: next((r for r in group if r["game_ref"] == norm), min(group, key=lambda r: r["game_ref"]))
        for norm, group in by_norm.items()
    }

    base_owners: dict[str, set[str]] = defaultdict(set)
    for record, keys in zip(records, base_aliases):
        norm = normalize_game_ref(record["game_ref"])
        for alias in keys:
            base_owners[alias].add(norm)

    candidates: list[set[str]] = [set() for _ in records]
    for index, record in enumerate(records):
        if record["category"] != "Components":
            continue
        en_part = normalize_en(record["en_name"])
        ru_part = normalize(record["ru_name"])
        parent_cache: list[Mapping[str, Any]] = []
        for parent_ref in dict.fromkeys(record["parent_refs"]):
            parent = canonical.get(normalize_game_ref(parent_ref))
            if parent is not None and parent["game_ref"] != record["game_ref"]:
                parent_cache.append(parent)
        for parent in parent_cache:
            parent_en = normalize_en(parent["en_name"])
            parent_ru_raw = parent["ru_name"]
            parent_ru = normalize(parent_ru_raw) if parent_ru_raw else ""

            # Generate the parent-qualified form for every component with a resolved parent,
            # even when its bare name is unique (e.g. "Sheev Heatsink" / "Ruvox Glove").
            # The global `approved` filter below drops anything that is not unambiguous.
            if en_part and parent_en and parent_en not in en_part.split():
                if en_part == "blueprint":
                    candidates[index].update(
                        {parent_en + " blueprint", "blueprint " + parent_en}
                    )
                else:
                    combined = normalize_en(parent_en + " " + record["en_name"])
                    candidates[index].update(
                        {combined, combined + " blueprint", "blueprint " + combined}
                    )

            if not parent_ru:
                continue
            if en_part == "blueprint":
                # "Чертёж: Вирм Прайм" / "Вирм Прайм (Чертеж)" (blueprint RU name is missing in WFCD).
                candidates[index].update(
                    {"чертеж " + parent_ru, parent_ru + " чертеж"}
                )
            if ru_part and parent_ru not in ru_part.split():
                combined = normalize(parent_ru_raw + " " + record["ru_name"])
                candidates[index].update(
                    {
                        combined,
                        "чертеж " + combined,
                        combined + " чертеж",
                    }
                )

    # A parent-qualified alias is kept only when it resolves to one normalized game ref.
    combo_owners: dict[str, set[str]] = defaultdict(set)
    for record, keys in zip(records, candidates):
        norm = normalize_game_ref(record["game_ref"])
        for alias in keys:
            combo_owners[alias].add(norm)
    approved = {
        alias
        for alias, owners in combo_owners.items()
        if len(owners | base_owners.get(alias, set())) == 1
    }
    return [keys & approved for keys in candidates]


def build_payload(
    source_items: Sequence[tuple[str, Mapping[str, Any]]],
    ru_i18n: Mapping[str, Any],
    *,
    generated_at: str,
    source_sha256: Mapping[str, str] | None = None,
    commit: str = WFCD_COMMIT,
) -> dict[str, Any]:
    """Build the deterministic asset payload from already-loaded WFCD source objects."""
    records = _raw_items(source_items)
    ru_names = _ru_names(ru_i18n)
    for record in records:
        record["ru_name"] = ru_names.get(record["game_ref"], "")
        if not record["ru_name"]:
            # A few StoreItems duplicates have their localization under the canonical ref.
            canonical_ref = normalize_game_ref(record["game_ref"])
            if canonical_ref != record["game_ref"]:
                record["ru_name"] = ru_names.get(canonical_ref, "")

    base = [_base_aliases(record) for record in records]
    component_aliases = _component_aliases(records, base)

    items: list[dict[str, Any]] = []
    for record, base_keys, extra_keys in zip(records, base, component_aliases):
        items.append(
            {
                "game_ref": record["game_ref"],
                "en_name": record["en_name"],
                "ru_name": record["ru_name"],
                "kind": record["kind"],
                "type": record["type"],
                "category": record["category"],
                "tradable": record["tradable"],
                "is_blueprint": record["is_blueprint"],
                "parent_refs": list(record["parent_refs"]),
                "aliases": sorted(base_keys | extra_keys),
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "source": WFCD_REPO,
        "source_url": WFCD_SOURCE_URL,
        "commit": commit,
        "generated_at": generated_at,
        "license": WFCD_LICENSE,
        "license_url": WFCD_LICENSE_URL,
        "copyright": WFCD_COPYRIGHT,
        "attribution": WFCD_ATTRIBUTION,
        "count": len(items),
        "ru_name_count": sum(1 for item in items if item["ru_name"]),
        "source_sha256": dict(sorted((source_sha256 or {}).items())),
        "items": items,
    }


def serialize_asset(payload: Mapping[str, Any]) -> bytes:
    """Serialize the payload as deterministic gzip JSON (sorted keys, mtime=0)."""
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0)


def _load_source_dir(
    source_dir: Path,
) -> tuple[list[tuple[str, Mapping[str, Any]]], dict[str, Any], dict[str, str]]:
    source_items: list[tuple[str, Mapping[str, Any]]] = []
    hashes: dict[str, str] = {}
    ru_i18n: Any = None
    for name in SOURCE_FILES:
        path = source_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"missing WFCD source file: {path}")
        hashes[name] = _sha256_file(path)
        data = _read_json(path)
        if name == RU_I18N_FILE:
            ru_i18n = data
        else:
            if not isinstance(data, list):
                raise ValueError(f"{path}: expected a JSON list, got {type(data).__name__}")
            source_items.extend((Path(name).stem, obj) for obj in data)
    if not isinstance(ru_i18n, dict):
        raise ValueError(f"{source_dir / RU_I18N_FILE}: expected a JSON object")
    return source_items, ru_i18n, hashes


def _download_source_files(destination: Path) -> None:
    for name in SOURCE_FILES:
        url = f"{WFCD_RAW_BASE}/{name}"
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(
            url, headers={"User-Agent": "HavvFrame-game-items-registry/1"}
        )
        print(f"download {name} ({url})", flush=True)
        with urllib.request.urlopen(request, timeout=120) as response:
            path.write_bytes(response.read())


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        help="directory with the 19 WFCD item JSON files and i18n/ru.json (default: download pinned commit)",
    )
    parser.add_argument("--output", type=Path, default=ASSET_PATH, help="output .json.gz path")
    parser.add_argument(
        "--generated-at",
        help="UTC timestamp to record (default: now); pass the previous value for a byte-identical rerun",
    )
    args = parser.parse_args(argv)
    try:
        generated_at = normalize_generated_at(args.generated_at)
    except ValueError as exc:
        parser.error(str(exc))

    if args.source_dir is not None:
        source_items, ru_i18n, hashes = _load_source_dir(args.source_dir)
    else:
        with tempfile.TemporaryDirectory(prefix="havvframe_wfcd_") as temp:
            temp_dir = Path(temp)
            _download_source_files(temp_dir)
            source_items, ru_i18n, hashes = _load_source_dir(temp_dir)

    payload = build_payload(
        source_items,
        ru_i18n,
        generated_at=generated_at,
        source_sha256=hashes,
    )
    data = serialize_asset(payload)
    _write_atomic(args.output, data)
    print(
        f"wrote {args.output}: {payload['count']} items, "
        f"{payload['ru_name_count']} RU names, {len(data)} bytes, sha256={_sha256_bytes(data)}, "
        f"generated_at={generated_at}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
