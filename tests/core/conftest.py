"""Shared fixtures for ``tests/core``.

The real inventory fixture (``assets/fixtures/inventory_real_snapshot.json``) is
private data.  Tests only assert aggregate counts and known game facts derived from
it; they never print or dump the payload.  Whole-snapshot equality checks use
:func:`snapshot_fingerprint` (a SHA-256 over the snapshot) so a failing assertion
shows only a hash, not inventory contents.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "assets"
CATALOG_PATH = ASSETS / "havvframe_catalog.sqlite"
INVENTORY_FIXTURE = ASSETS / "fixtures" / "inventory_real_snapshot.json"
RESEARCH = ROOT / "research"

#: Pinned "now" for normalizer tests so snapshots are deterministic.
FIXED_NOW = 1_700_000_000


def snapshot_fingerprint(snapshot: Any) -> str:
    """SHA-256 over the snapshot content (``source`` excluded) - PII-safe equality."""
    data = asdict(snapshot)
    data.pop("source", None)
    blob = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@pytest.fixture(scope="session")
def catalog_path() -> Path:
    assert CATALOG_PATH.is_file(), "assets/havvframe_catalog.sqlite is missing"
    return CATALOG_PATH


@pytest.fixture(scope="session")
def catalog_db(tmp_path_factory: pytest.TempPathFactory, catalog_path: Path):
    """A throw-away copy of the shipped catalog in a temp dir (never the asset)."""
    from havvframe.core.db import Database

    path = tmp_path_factory.mktemp("catalog_db") / "havvframe.sqlite"
    db = Database(path, catalog_path=catalog_path)
    yield db
    db.close()


@pytest.fixture(scope="session")
def catalog(catalog_db):
    from havvframe.core.catalog import Catalog

    return Catalog(catalog_db)


@pytest.fixture(scope="session")
def real_payload() -> dict[str, Any]:
    """The real inventory snapshot (read-only; never printed by the tests)."""
    with INVENTORY_FIXTURE.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    assert isinstance(payload, dict) and payload, "inventory fixture is empty"
    return payload


@pytest.fixture(scope="session")
def real_snapshot(real_payload, catalog):
    """Normalized real snapshot (session-scoped, treat as read-only)."""
    from havvframe.inventory import normalize_payload

    snapshot, _raw = normalize_payload(
        real_payload, "alecaframe", catalog=catalog, now=FIXED_NOW
    )
    return snapshot
