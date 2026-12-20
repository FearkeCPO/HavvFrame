"""Inventory: normalization, marks, persistence and the AlecaFrame cache watcher.

Typical wiring (AlecaFrame local cache is the primary source)::

    from havvframe.core.db import Database
    from havvframe.core.catalog import Catalog
    from havvframe.inventory import InventoryService, AlecaFrameWatcher

    db = Database()
    catalog = Catalog(db)
    service = InventoryService(db, catalog)
    service.load_snapshot()                      # instant marks from the DB at startup
    watcher = AlecaFrameWatcher(
        on_payload=lambda payload: service.apply_raw_payload(payload, "alecaframe"),
    ).start()
    ...
    marks = service.marks_for_item("gyre_prime_systems_blueprint")
"""
from __future__ import annotations

from .alecaframe import (
    AlecaFrameError,
    AlecaFrameReadError,
    AlecaFrameWatcher,
    read_alecaframe,
    try_read_alecaframe,
)
from .marks import aggregate_marks, compute_marks, rank_from_xp
from .normalizer import (
    InventoryFormatError,
    is_inventory_payload,
    normalize_payload,
    unwrap_inventory,
)
from .service import InventoryService

__all__ = [
    "AlecaFrameError",
    "AlecaFrameReadError",
    "AlecaFrameWatcher",
    "InventoryFormatError",
    "InventoryService",
    "aggregate_marks",
    "compute_marks",
    "is_inventory_payload",
    "normalize_payload",
    "rank_from_xp",
    "read_alecaframe",
    "try_read_alecaframe",
    "unwrap_inventory",
]
