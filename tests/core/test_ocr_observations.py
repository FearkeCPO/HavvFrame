"""Stage 19A: persistent accumulating OCR observation store (non-ledger)."""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest

from havvframe.core.db import Database, DatabaseError
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import InventoryLedger
from havvframe.inventory.ocr_observations import (
    ICON_PRESENCE_SOURCE,
    ICON_SOURCE,
    LEGACY_SOURCE,
    PRESENCE_SOURCE,
    UNKNOWN_QUEUE_LIMIT,
    OcrObservationStore,
    collect_unknown_ocr_texts,
    is_meaningful_unknown_text,
    normalize_unknown_text,
)
from havvframe.vision.inventory_scan import ScannedCell

A = "/Lotus/Types/Items/MiscItems/Kuva"
B = "/Lotus/Types/Items/MiscItems/Credits"
C = "/Lotus/Types/Items/MiscItems/Endo"
D = "/Lotus/Types/Items/MiscItems/Ayatan"
E = "/Lotus/Types/Items/MiscItems/OrokinCell"
F = "/Lotus/Types/Items/MiscItems/Forma"
G = "/Lotus/Types/Items/MiscItems/Reactor"

NOW = time.mktime((2026, 12, 24, 15, 0, 0, 0, 0, -1))
DAY = 86400.0

EXPECTED_COLUMNS = [
    "section",
    "ref",
    "rank",
    "qty",
    "seen_count",
    "seen_sessions",
    "alt_qty",
    "alt_count",
    "alt_sessions",
    "conflict",
    "first_seen",
    "last_seen",
    "last_session",
    "raw_name",
    "source",
    "provisional",
]


@pytest.fixture()
def db(tmp_path, catalog_path):
    database = Database(tmp_path / "x.sqlite", catalog_path=catalog_path)
    try:
        yield database
    finally:
        database.close()


def _store(db):
    return OcrObservationStore(db, clock=lambda: NOW)


def _count(db):
    return int(
        db.query_one("SELECT COUNT(*) AS n FROM ocr_observations")["n"]
    )


def _raw_row(db, section, ref, rank=-1):
    return db.query_one(
        "SELECT * FROM ocr_observations WHERE section=? AND ref=? AND rank=?",
        (section, ref, rank),
    )


def _forbid_transactions(monkeypatch, db):
    def forbid(*args, **kwargs):
        raise AssertionError("transaction must not start on invalid input")

    monkeypatch.setattr(db, "transaction", forbid)


def _ledger_inventory_snapshot(db):
    objects = [
        (row["type"], row["name"], row["sql"])
        for row in db.query(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        )
        if row["name"].startswith(("ledger_", "inventory_"))
    ]
    tables = {}
    for kind, name, _sql in objects:
        if kind == "table":
            tables[name] = db.query('SELECT * FROM "%s"' % name)
    return objects, tables


# --------------------------------------------------------------------------- schema / persistence
def test_schema_columns_primary_key_index_and_idempotency(db):
    version_before = db.query_one("PRAGMA user_version")
    assert (
        db.query(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='ocr_observations'"
        )
        == []
    )

    store = _store(db)
    info = db.query("PRAGMA table_info(ocr_observations)")
    assert [col["name"] for col in info] == EXPECTED_COLUMNS
    pk = [
        col["name"]
        for col in sorted((col for col in info if col["pk"]), key=lambda c: c["pk"])
    ]
    assert pk == ["section", "ref", "rank"]
    defaults = {col["name"]: col["dflt_value"] for col in info}
    assert defaults["rank"] == "-1"
    assert defaults["seen_count"] == "1"
    assert defaults["seen_sessions"] == "1"
    assert defaults["alt_count"] == "0"
    assert defaults["alt_sessions"] == "0"
    assert defaults["conflict"] == "0"
    assert defaults["last_session"] == "''"
    assert defaults["raw_name"] == "''"
    assert defaults["source"] == "'ocr'"
    assert defaults["provisional"] == "0"
    notnull = {col["name"]: col["notnull"] for col in info}
    assert notnull["alt_qty"] == 0
    for name in (
        "section",
        "ref",
        "rank",
        "qty",
        "seen_count",
        "seen_sessions",
        "alt_count",
        "alt_sessions",
        "conflict",
        "first_seen",
        "last_seen",
        "last_session",
        "raw_name",
        "source",
        "provisional",
    ):
        assert notnull[name] == 1, name

    indexed = []
    for index in db.query("PRAGMA index_list(ocr_observations)"):
        cols = [
            row["name"]
            for row in db.query('PRAGMA index_info("%s")' % index["name"])
        ]
        indexed.append(cols)
    assert ["section", "last_seen"] in indexed

    assert db.query_one("PRAGMA user_version") == version_before
    store.record_observation("stack", A, 4, ts=10.0)
    assert _count(db) == 1
    before = store.observations()
    second = _store(db)
    assert second.observations() == before
    assert _count(db) == 1
    assert db.query_one("PRAGMA user_version") == version_before


def test_observation_table_is_not_created_by_database_alone(db):
    import havvframe.core.db as db_module

    assert all(
        "ocr_observations" not in statement
        for statement in db_module.RUNTIME_SCHEMA_STATEMENTS
    )
    assert (
        db.query(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='ocr_observations'"
        )
        == []
    )


def test_observations_persist_across_reopen_and_new_store(db, catalog_path):
    store = _store(db)
    first = store.record_observation(
        "stack", A, 5, ts=100.0, session_id="s1", raw_name="Kuva", source="ocr"
    )
    second = store.record_observation(
        "stack",
        A,
        7,
        rank=2,
        ts=200.0,
        session_id="s1",
        raw_name="Kuva R2",
        source="ocr2",
    )
    assert first["rank"] is None and second["rank"] == 2
    expected = store.observations()
    db.close()
    reopened = Database(db.path, catalog_path=catalog_path)
    try:
        assert OcrObservationStore(reopened, clock=lambda: NOW).observations() == expected
        assert OcrObservationStore(reopened).observations() == expected
    finally:
        reopened.close()


def test_schema_creation_does_not_alter_ledger_inventory_or_user_version(db):
    ledger = InventoryLedger(db, clock=lambda: NOW)
    ledger.apply_snapshot(
        InventorySnapshot(stacks={A: 5}, platinum=10), "seed", ts=100.0
    )
    db.execute(
        "INSERT INTO inventory_stacks (game_ref, item_count, sections, updated_at) "
        "VALUES (?, ?, ?, ?)",
        (A, 4, "stack", 10),
    )
    db.execute("INSERT INTO inventory_meta (key, value) VALUES ('keep', 'yes')")
    objects_before, tables_before = _ledger_inventory_snapshot(db)
    version_before = db.query_one("PRAGMA user_version")

    store = _store(db)
    store.record_observation("stack", A, 7, ts=200.0)
    store.record_observation("stack", A, 9, ts=300.0, session_id="s1")

    assert db.query("PRAGMA table_info(ocr_observations)")
    assert _ledger_inventory_snapshot(db) == (objects_before, tables_before)
    assert db.query_one("PRAGMA user_version") == version_before


def test_observations_survive_ledger_retention_and_clear(db):
    ledger = InventoryLedger(db, clock=lambda: NOW)
    ledger.apply_snapshot(
        InventorySnapshot(stacks={A: 5}, platinum=10),
        "seed",
        ts=NOW - 100 * DAY,
    )
    ledger.add_event(
        "stack", A, 1, "drop", source="seed", ts=NOW - 40 * DAY, resolved=1
    )
    store = _store(db)
    store.record_observation(
        "stack", A, 7, ts=NOW - 50.0, session_id="s1", raw_name="Kuva"
    )
    store.record_observation("stack", A, 9, ts=NOW - 40.0, session_id="s1")
    expected = store.observations()
    assert expected[0]["conflict"] == 1

    result = ledger.prune_history(NOW - 30 * DAY)
    assert result["changed"] is True
    assert result["events_deleted"] >= 1
    assert store.observations() == expected

    ledger.clear()
    assert db.query("SELECT * FROM ledger_state") == []
    assert db.query("SELECT * FROM ledger_events") == []
    assert store.observations() == expected
    assert _store(db).observations() == expected


# --------------------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "args,kwargs",
    [
        (("", A, 1), {}),
        (("   ", A, 1), {}),
        ((None, A, 1), {}),
        ((1, A, 1), {}),
        (("stack", "", 1), {}),
        (("stack", "   ", 1), {}),
        (("stack", None, 1), {}),
        (("stack", 5, 1), {}),
        (("stack", A, 0), {}),
        (("stack", A, -1), {}),
        (("stack", A, True), {}),
        (("stack", A, False), {}),
        (("stack", A, 1.0), {}),
        (("stack", A, "1"), {}),
        (("stack", A, None), {}),
        (("stack", A, 2_147_483_648), {}),
        (("stack", A, 10**100), {}),
        (("stack", A, 1), {"rank": -1}),
        (("stack", A, 1), {"rank": -5}),
        (("stack", A, 1), {"rank": True}),
        (("stack", A, 1), {"rank": False}),
        (("stack", A, 1), {"rank": 1.0}),
        (("stack", A, 1), {"rank": "0"}),
        (("stack", A, 1), {"rank": 2**63}),
        (("stack", A, 1), {"ts": 0}),
        (("stack", A, 1), {"ts": -5}),
        (("stack", A, 1), {"ts": True}),
        (("stack", A, 1), {"ts": float("nan")}),
        (("stack", A, 1), {"ts": float("inf")}),
        (("stack", A, 1), {"ts": float("-inf")}),
        (("stack", A, 1), {"ts": "100"}),
        (("stack", A, 1), {"ts": 10**400}),
        (("stack", A, 1), {"session_id": None}),
        (("stack", A, 1), {"session_id": 1}),
        (("stack", A, 1), {"raw_name": None}),
        (("stack", A, 1), {"raw_name": 1}),
        (("stack", A, 1), {"source": None}),
        (("stack", A, 1), {"source": 1}),
    ],
)
def test_record_observation_rejects_invalid_inputs_without_writes(
    db, args, kwargs, monkeypatch
):
    store = _store(db)
    with monkeypatch.context() as m:
        _forbid_transactions(m, db)
        with pytest.raises(ValueError):
            store.record_observation(*args, **kwargs)
    assert _count(db) == 0


@pytest.mark.parametrize(
    "bad_item",
    [
        {"section": "", "ref": B, "qty": 3},
        {"section": "   ", "ref": B, "qty": 3},
        {"section": "stack", "ref": "", "qty": 3},
        {"section": "stack", "ref": "   ", "qty": 3},
        {"section": "stack", "ref": B, "qty": 0},
        {"section": "stack", "ref": B, "qty": -1},
        {"section": "stack", "ref": B, "qty": True},
        {"section": "stack", "ref": B, "qty": 2**31},
        {"section": "stack", "ref": B, "qty": 3.0},
        {"section": "stack", "ref": B, "qty": "3"},
        {"section": "stack", "ref": B, "qty": None},
        {"section": "stack", "ref": B, "qty": 3, "rank": -1},
        {"section": "stack", "ref": B, "qty": 3, "rank": True},
        {"section": "stack", "ref": B, "qty": 3, "rank": 1.0},
        {"section": "stack", "ref": B, "qty": 3, "rank": "0"},
        {"section": "stack", "ref": B, "qty": 3, "raw_name": None},
        {"section": "stack", "ref": B, "qty": 3, "source": 5},
        {"section": "stack", "qty": 3},
        {"section": "stack", "ref": B},
        ["stack", B, 3],
    ],
)
def test_record_observations_validates_all_before_any_transaction(
    db, bad_item, monkeypatch
):
    store = _store(db)
    observations = [
        {"section": "stack", "ref": A, "qty": 3},
        bad_item,
    ]
    with monkeypatch.context() as m:
        _forbid_transactions(m, db)
        with pytest.raises(ValueError):
            store.record_observations(observations, ts=100.0)
    assert _count(db) == 0


def test_record_observations_validates_call_args_before_transaction(db, monkeypatch):
    store = _store(db)
    good = [{"section": "stack", "ref": A, "qty": 1}]
    for kwargs in (
        {"ts": 0},
        {"ts": -1},
        {"ts": True},
        {"ts": float("nan")},
        {"ts": float("inf")},
        {"ts": "1"},
        {"session_id": None},
        {"session_id": 1},
        {"source": None},
        {"source": 1},
    ):
        with monkeypatch.context() as m:
            _forbid_transactions(m, db)
            with pytest.raises(ValueError):
                store.record_observations(good, **kwargs)
    with monkeypatch.context() as m:
        _forbid_transactions(m, db)
        with pytest.raises(ValueError):
            store.record_observations(None, ts=1.0)
    assert _count(db) == 0


def test_invalid_clock_timestamp_rejected_without_writes(db):
    for bad in (0, -1, True, "now", None, float("nan"), float("inf")):
        store = OcrObservationStore(db, clock=lambda b=bad: b)
        with pytest.raises(ValueError):
            store.record_observation("stack", A, 1)
        with pytest.raises(ValueError):
            store.record_observations([{"section": "stack", "ref": A, "qty": 1}])
    assert _count(db) == 0


def test_record_observation_accepts_bounds_and_rank_sentinels(db):
    store = _store(db)
    max_qty = 2_147_483_647
    row = store.record_observation(
        "stack",
        A,
        max_qty,
        rank=None,
        ts=12,
        session_id="s",
        raw_name="Kuva",
        source="ocr",
    )
    assert row == {
        "section": "stack",
        "ref": A,
        "rank": None,
        "qty": max_qty,
        "seen_count": 1,
        "seen_sessions": 1,
        "alt_qty": None,
        "alt_count": 0,
        "alt_sessions": 0,
        "conflict": 0,
        "first_seen": 12.0,
        "last_seen": 12.0,
        "last_session": "s",
        "raw_name": "Kuva",
        "source": "ocr",
        "provisional": 0,
    }
    assert _raw_row(db, "stack", A)["rank"] == -1
    assert _raw_row(db, "stack", A)["alt_qty"] is None
    row0 = store.record_observation("stack", A, 1, rank=0, ts=13.5)
    rowmax = store.record_observation("stack", A, 1, rank=2**63 - 1, ts=14)
    assert row0["rank"] == 0 and row0["qty"] == 1
    assert rowmax["rank"] == 2**63 - 1
    assert [r["rank"] for r in store.observations("stack")] == [
        None,
        0,
        2**63 - 1,
    ]


# --------------------------------------------------------------------------- accumulation
def test_same_qty_accumulates_seen_counts_sessions_and_metadata(db):
    store = _store(db)
    first = store.record_observation(
        "stack", A, 5, ts=100.0, session_id="s1", raw_name="Kuva", source="ocr"
    )
    assert (first["seen_count"], first["seen_sessions"]) == (1, 1)
    second = store.record_observation(
        "stack", A, 5, ts=200.0, session_id="s1", raw_name="Kuva 2", source="ocr-v2"
    )
    assert (second["seen_count"], second["seen_sessions"]) == (2, 1)
    assert second["first_seen"] == 100.0 and second["last_seen"] == 200.0
    assert second["last_session"] == "s1"
    assert second["raw_name"] == "Kuva 2" and second["source"] == "ocr-v2"
    assert second["alt_qty"] is None and second["alt_count"] == 0
    assert second["alt_sessions"] == 0 and second["conflict"] == 0

    third = store.record_observation(
        "stack", A, 5, ts=300.0, session_id="s2", raw_name="Kuva 3"
    )
    assert (third["seen_count"], third["seen_sessions"]) == (3, 2)
    assert third["first_seen"] == 100.0 and third["last_seen"] == 300.0
    assert third["last_session"] == "s2"
    fourth = store.record_observation("stack", A, 5, ts=400.0, session_id="s2")
    assert (fourth["seen_count"], fourth["seen_sessions"]) == (4, 2)

    fifth = store.record_observation("stack", A, 5, ts=500.0)  # empty session
    assert (fifth["seen_count"], fifth["seen_sessions"]) == (5, 2)
    assert fifth["last_session"] == "" and fifth["raw_name"] == ""
    sixth = store.record_observation("stack", A, 5, ts=600.0, session_id="s3")
    assert (sixth["seen_count"], sixth["seen_sessions"]) == (6, 3)
    assert sixth["last_session"] == "s3"
    assert sixth["first_seen"] == 100.0 and sixth["last_seen"] == 600.0
    assert len(store.observations()) == 1


def test_empty_session_never_counts_as_a_new_session(db):
    store = _store(db)
    for index in range(3):
        row = store.record_observation("stack", A, 2, ts=10.0 + index)
    assert row["seen_count"] == 3
    assert row["seen_sessions"] == 1
    assert row["last_session"] == ""
    assert row["conflict"] == 0 and row["alt_qty"] is None


def test_alternate_qty_is_stored_with_conflict_and_primary_kept(db):
    store = _store(db)
    store.record_observation(
        "stack", A, 5, ts=100.0, session_id="s1", raw_name="Kuva", source="ocr"
    )
    row = store.record_observation(
        "stack",
        A,
        7,
        ts=200.0,
        session_id="s1",
        raw_name="Kuva alt",
        source="ocr-alt",
    )
    assert row["qty"] == 5 and row["seen_count"] == 1
    assert row["seen_sessions"] == 1
    assert row["alt_qty"] == 7 and row["alt_count"] == 1
    assert row["alt_sessions"] == 1 and row["conflict"] == 1
    assert row["first_seen"] == 100.0 and row["last_seen"] == 200.0
    assert row["last_session"] == "s1"
    assert row["raw_name"] == "Kuva alt" and row["source"] == "ocr-alt"

    # A third distinct value replaces the single alternate slot and resets it.
    row2 = store.record_observation(
        "stack",
        A,
        9,
        ts=300.0,
        session_id="s2",
        raw_name="Kuva nine",
        source="ocr3",
    )
    assert row2["qty"] == 5 and row2["seen_count"] == 1
    assert row2["seen_sessions"] == 1
    assert row2["alt_qty"] == 9 and row2["alt_count"] == 1
    assert row2["alt_sessions"] == 1 and row2["conflict"] == 1
    assert row2["first_seen"] == 100.0 and row2["last_seen"] == 300.0
    assert row2["last_session"] == "s2"
    assert row2["raw_name"] == "Kuva nine" and row2["source"] == "ocr3"


def test_alt_repeats_count_and_majority_swaps_primary_keeping_history(db):
    store = _store(db)
    store.record_observation("stack", A, 5, ts=100.0, session_id="s1")
    store.record_observation("stack", A, 7, ts=200.0, session_id="s1")
    row = store.record_observation("stack", A, 7, ts=300.0, session_id="s1")
    # alt_count 2 > seen_count 1 -> swap
    assert row["qty"] == 7 and row["seen_count"] == 2
    assert row["seen_sessions"] == 1
    assert row["alt_qty"] == 5 and row["alt_count"] == 1
    assert row["alt_sessions"] == 1 and row["conflict"] == 1
    assert row["first_seen"] == 100.0 and row["last_seen"] == 300.0

    # The old primary is the alternate now; its history is still counted.
    row = store.record_observation("stack", A, 5, ts=400.0, session_id="s1")
    assert row["qty"] == 7 and row["seen_count"] == 2
    assert row["alt_qty"] == 5 and row["alt_count"] == 2
    assert row["alt_sessions"] == 1 and row["conflict"] == 1

    # A new session for the alternate tips the majority: swap again.
    row = store.record_observation("stack", A, 5, ts=500.0, session_id="s2")
    assert row["qty"] == 5 and row["seen_count"] == 3
    assert row["seen_sessions"] == 2
    assert row["alt_qty"] == 7 and row["alt_count"] == 2
    assert row["alt_sessions"] == 1
    assert row["conflict"] == 1
    assert row["first_seen"] == 100.0 and row["last_seen"] == 500.0


def test_alt_sessions_count_only_new_nonempty_sessions(db):
    store = _store(db)
    store.record_observation("stack", A, 5, ts=100.0, session_id="s1")
    store.record_observation("stack", A, 5, ts=110.0, session_id="s2")
    row = store.record_observation("stack", A, 7, ts=120.0, session_id="s1")
    assert row["alt_qty"] == 7 and row["alt_count"] == 1
    assert row["alt_sessions"] == 1 and row["conflict"] == 1
    assert row["qty"] == 5 and row["seen_count"] == 2
    assert row["seen_sessions"] == 2

    row = store.record_observation("stack", A, 7, ts=130.0, session_id="s2")
    assert row["alt_count"] == 2 and row["alt_sessions"] == 2
    assert row["qty"] == 5 and row["seen_count"] == 2  # 2 > 2 is false
    row = store.record_observation("stack", A, 7, ts=140.0, session_id="s2")
    # alt_count 3 > seen_count 2 -> swap with both session counters.
    assert row["qty"] == 7 and row["seen_count"] == 3
    assert row["seen_sessions"] == 2
    assert row["alt_qty"] == 5 and row["alt_count"] == 2
    assert row["alt_sessions"] == 2 and row["conflict"] == 1


def test_primary_repeat_keeps_conflict_and_alt_counts(db):
    store = _store(db)
    store.record_observation("stack", A, 5, ts=100.0, session_id="s1")
    store.record_observation("stack", A, 7, ts=200.0, session_id="s1")
    row = store.record_observation("stack", A, 5, ts=300.0, session_id="s2")
    assert row["qty"] == 5 and row["seen_count"] == 2
    assert row["seen_sessions"] == 2
    assert row["alt_qty"] == 7 and row["alt_count"] == 1
    assert row["alt_sessions"] == 1 and row["conflict"] == 1
    assert row["last_session"] == "s2" and row["last_seen"] == 300.0


def test_unseen_rows_are_never_modified_or_deleted(db):
    store = _store(db)
    store.record_observation(
        "stack", A, 5, ts=100.0, session_id="s1", raw_name="A"
    )
    store.record_observation(
        "stack", B, 4, ts=100.0, session_id="s1", raw_name="B"
    )
    store.record_observation(
        "stack", A, 5, ts=200.0, session_id="s2", raw_name="A2"
    )
    observed = {row["ref"]: row for row in store.observations()}
    assert set(observed) == {A, B}
    assert observed[B] == {
        "section": "stack",
        "ref": B,
        "rank": None,
        "qty": 4,
        "seen_count": 1,
        "seen_sessions": 1,
        "alt_qty": None,
        "alt_count": 0,
        "alt_sessions": 0,
        "conflict": 0,
        "first_seen": 100.0,
        "last_seen": 100.0,
        "last_session": "s1",
        "raw_name": "B",
        "source": "ocr",
        "provisional": 0,
    }
    assert observed[A]["seen_count"] == 2 and observed[A]["seen_sessions"] == 2
    summary = store.summary({A: 5})
    assert summary["absent"] == [B] and summary["absent_count"] == 1
    assert summary["changed"] == [] and summary["unchanged_count"] == 1
    assert set(row["ref"] for row in store.observations()) == {A, B}


def test_record_observations_batch_defaults_overrides_and_accumulation(db):
    store = _store(db)
    count = store.record_observations(
        [
            {
                "section": "stack",
                "ref": A,
                "qty": 5,
                "raw_name": "Kuva",
                "extra": "ignored",
            },
            {
                "section": "stack",
                "ref": A,
                "qty": 5,
                "raw_name": "Kuva2",
                "source": "ocr-alt",
            },
            {"section": "stack", "ref": B, "qty": 2, "rank": 0},
            {
                "section": "equip",
                "ref": C,
                "qty": 1,
                "rank": 3,
                "source": "manual",
            },
        ],
        ts=50.0,
        session_id="s1",
        source="ocr-batch",
    )
    assert count == 4
    rows = store.observations()
    assert len(rows) == 3  # the two A items share (section, ref, rank)
    by_kind = {(r["section"], r["ref"], r["rank"]): r for r in rows}
    a = by_kind[("stack", A, None)]
    assert a["qty"] == 5 and a["seen_count"] == 2 and a["seen_sessions"] == 1
    assert a["raw_name"] == "Kuva2" and a["source"] == "ocr-alt"
    assert a["first_seen"] == 50.0 and a["last_seen"] == 50.0
    assert a["last_session"] == "s1" and a["conflict"] == 0
    b = by_kind[("stack", B, 0)]
    assert b["source"] == "ocr-batch" and b["raw_name"] == ""
    assert b["rank"] == 0 and b["qty"] == 2 and b["seen_count"] == 1
    c = by_kind[("equip", C, 3)]
    assert c["source"] == "manual" and c["qty"] == 1 and c["rank"] == 3

    generator = (
        {"section": "stack", "ref": B, "qty": 2, "rank": 0} for _ in range(1)
    )
    assert store.record_observations(generator, ts=60.0, session_id="s1") == 1
    assert store.record_observations([], ts=70.0) == 0
    assert by_kind[("stack", B, 0)]["seen_count"] == 1  # old snapshot untouched
    b = next(r for r in store.observations() if r["ref"] == B and r["rank"] == 0)
    assert b["seen_count"] == 2 and b["last_seen"] == 60.0


# --------------------------------------------------------------------------- ordering / summary / prefill
def test_section_filter_and_stable_ordering(db):
    store = _store(db)
    store.record_observation("upgrade", A, 1, rank=5, ts=1.0)
    store.record_observation("stack", B, 2, ts=2.0)
    store.record_observation("stack", A, 3, ts=3.0)
    store.record_observation("stack", A, 4, rank=2, ts=4.0)
    store.record_observation("stack", A, 5, rank=0, ts=5.0)
    rows = store.observations()
    keys = [
        (
            row["section"],
            row["ref"],
            row["rank"] if row["rank"] is not None else -1,
        )
        for row in rows
    ]
    assert keys == sorted(keys)
    assert all(row["rank"] != -1 for row in rows)
    assert all(row["section"] == "stack" for row in store.observations("stack"))
    assert [r["rank"] for r in store.observations("stack") if r["ref"] == A] == [
        None,
        0,
        2,
    ]
    assert len(store.observations("upgrade")) == 1
    assert store.observations("upgrade")[0]["rank"] == 5
    assert store.observations() == rows
    for bad in ("", "   ", 5, True):
        with pytest.raises(ValueError):
            store.observations(bad)


def test_summary_empty_store_and_none_current_rows(db):
    store = _store(db)
    assert store.summary() == {
        "section": "stack",
        "total": 0,
        "conflict_count": 0,
        "changed_count": 0,
        "changed": [],
        "conflicts": [],
        "unchanged_count": 0,
        "absent_count": 0,
        "absent": [],
        "new_count": 0,
        "new_items": [],
        "last_seen": None,
    }
    assert store.prefill_targets({}) == {}
    assert store.observations() == []
    assert store.observations("stack") == []


def test_summary_changed_conflicts_absent_and_prefill(db):
    store = _store(db)
    store.record_observation(
        "stack", A, 5, ts=100.0, session_id="s1", raw_name="Kuva"
    )
    store.record_observation(
        "stack", A, 5, ts=150.0, session_id="s2", raw_name="Kuva"
    )
    store.record_observation("stack", B, 7, ts=200.0, session_id="s1")
    store.record_observation(
        "stack", C, 2, ts=300.0, session_id="s1", raw_name="C"
    )
    store.record_observation(
        "stack", C, 6, ts=400.0, session_id="s2", raw_name="C2"
    )
    store.record_observation("stack", D, 4, ts=500.0, session_id="s1")
    store.record_observation("stack", E, 9, ts=600.0, session_id="s1")
    store.record_observation("stack", F, 8, ts=700.0, session_id="s1")
    store.record_observation("equip", G, 1, ts=800.0, session_id="s1")

    current = {A: 3, B: 7, C: 4, E: 0, F: True, G: 1}
    summary = store.summary(current)
    assert summary["section"] == "stack"
    assert summary["total"] == 6
    assert summary["conflict_count"] == 1
    assert summary["changed_count"] == 1
    assert summary["unchanged_count"] == 1
    assert summary["absent_count"] == 3
    assert set(summary["absent"]) == {D, E, F}
    assert summary["last_seen"] == 700.0

    changed = summary["changed"][0]
    assert changed["ref"] == A and changed["qty"] == 5
    assert changed["observed_qty"] == 5 and changed["current_qty"] == 3
    assert changed["seen_count"] == 2 and changed["seen_sessions"] == 2
    assert changed["first_seen"] == 100.0 and changed["last_seen"] == 150.0
    assert changed["raw_name"] == "Kuva" and changed["rank"] is None
    assert changed["alt_qty"] is None and changed["conflict"] == 0
    assert set(changed) == set(EXPECTED_COLUMNS) | {
        "observed_qty",
        "current_qty",
    }

    assert [row["ref"] for row in summary["conflicts"]] == [C]
    conflict = summary["conflicts"][0]
    assert conflict["qty"] == 2 and conflict["observed_qty"] == 2
    assert conflict["current_qty"] == 4
    assert conflict["alt_qty"] == 6 and conflict["alt_count"] == 1
    assert conflict["alt_sessions"] == 1 and conflict["conflict"] == 1
    assert conflict["seen_count"] == 1 and conflict["seen_sessions"] == 1
    assert conflict["raw_name"] == "C2" and conflict["rank"] is None
    assert conflict["last_seen"] == 400.0

    assert store.prefill_targets(current) == {A: 5}
    assert store.prefill_targets(current, section="equip") == {}
    assert store.prefill_targets(None) == {}

    none_current = store.summary(None)
    assert none_current["section"] == "stack"
    assert none_current["total"] == 6
    assert none_current["conflict_count"] == 1
    assert none_current["changed_count"] == 0 and none_current["changed"] == []
    assert none_current["unchanged_count"] == 0
    assert none_current["absent"] == [] and none_current["absent_count"] == 0
    assert none_current["last_seen"] == 700.0
    assert none_current["conflicts"][0]["current_qty"] is None

    equip = store.summary(None, section="equip")
    assert equip["section"] == "equip" and equip["total"] == 1
    assert equip["last_seen"] == 800.0
    assert equip["conflicts"] == [] and equip["changed"] == []
    assert [row["ref"] for row in store.observations("equip")] == [G]


def test_summary_section_defaults_and_filters(db):
    store = _store(db)
    store.record_observation("stack", A, 5, ts=100.0)
    store.record_observation("equip", A, 1, ts=200.0)
    assert store.summary({A: 3})["changed_count"] == 1
    assert store.summary({A: 3})["changed"][0]["qty"] == 5
    equip = store.summary({A: 3}, section="equip")
    assert equip["section"] == "equip" and equip["total"] == 1
    assert equip["changed"][0]["qty"] == 1
    assert equip["changed"][0]["last_seen"] == 200.0
    assert store.prefill_targets({A: 3}, section="equip") == {A: 1}
    for bad in ("", "   ", None, 5, True):
        with pytest.raises(ValueError):
            store.summary({A: 3}, section=bad)


def test_summary_invalid_current_values_are_absent_and_never_changed(db):
    store = _store(db)
    store.record_observation("stack", A, 5, ts=100.0)
    for bad in (0, -1, True, False, 1.0, 3.0, "5", None, [5], {"qty": 5}):
        summary = store.summary({A: bad})
        assert summary["total"] == 1
        assert summary["changed"] == [] and summary["changed_count"] == 0
        assert summary["absent"] == [A] and summary["absent_count"] == 1
        assert summary["unchanged_count"] == 0
        assert summary["conflict_count"] == 0
        assert store.prefill_targets({A: bad}) == {}
    for garbage in ([], ["A"], "A", 42, object()):
        summary = store.summary(garbage)
        assert summary["total"] == 1
        assert summary["conflict_count"] == 0
        assert summary["changed_count"] == 0
        assert summary["section"] == "stack"
    # The observation itself was not modified by any summary call.
    assert store.observations()[0]["qty"] == 5
    assert store.observations()[0]["seen_count"] == 1


# --------------------------------------------------------------------------- auto_apply_targets
def test_auto_apply_targets_requires_distinct_sessions_freshness_and_ignores_noops(db):
    store = _store(db)
    store.record_observation("stack", A, 5, ts=100.0, session_id="s1")
    store.record_observation("stack", A, 5, ts=110.0, session_id="s1")
    # Frames alone are not enough: seen_count=2 but only one distinct session.
    assert store.auto_apply_targets({A: 2}, session_id="s1") == {}
    store.record_observation("stack", A, 5, ts=120.0, session_id="s2")
    assert store.auto_apply_targets({A: 2}, session_id="s2") == {A: 5}
    # A row tied to an older session never applies on a later unrelated close.
    assert store.auto_apply_targets({A: 2}, session_id="s3") == {}
    assert store.auto_apply_targets({A: 5}, session_id="s2") == {}
    for bad_current in (0, -1, True, False, 1.0, "5", None, [5], {"qty": 1}):
        assert store.auto_apply_targets({A: bad_current}, session_id="s2") == {}
    assert store.auto_apply_targets({}, session_id="s2") == {}
    assert store.auto_apply_targets(None, session_id="s2") == {}
    assert store.auto_apply_targets({B: 2}, session_id="s2") == {}  # absent ref
    assert store.auto_apply_targets("not a mapping", session_id="s2") == {}
    assert store.auto_apply_targets({A: 2, B: 3}, session_id="s2") == {A: 5}
    # The ending session id is mandatory and must be a non-empty string.
    with pytest.raises(TypeError):
        store.auto_apply_targets({A: 2})
    for bad_session in ("", "   ", None, 1, True):
        with pytest.raises(ValueError):
            store.auto_apply_targets({A: 2}, session_id=bad_session)
    before = store.observations()
    assert store.auto_apply_targets({A: 2}, session_id="s2") == {A: 5}
    assert store.observations() == before  # the selection is strictly read-only


def test_auto_apply_targets_skips_old_primary_with_current_alt(db):
    store = _store(db)
    # The primary has two old sessions; the ending session observes only the alt.
    store.record_observation("stack", A, 5, ts=1.0, session_id="s1")
    store.record_observation("stack", A, 5, ts=2.0, session_id="s2")
    store.record_observation("stack", A, 7, ts=3.0, session_id="s3")
    row = store.observations("stack")[0]
    assert row["conflict"] == 1 and row["qty"] == 5 and row["alt_qty"] == 7
    assert row["seen_sessions"] == 2 and row["alt_sessions"] == 1
    assert row["last_session"] == "s3"  # refreshed by the alt, not the primary
    assert store.auto_apply_targets({A: 3}, session_id="s3") == {}
    assert store.auto_apply_targets({A: 3}, session_id="s2") == {}
    # Conflicts remain available to the manual reconcile flow only.
    assert store.prefill_targets({A: 3}) == {}
    assert [c["ref"] for c in store.summary({A: 3})["conflicts"]] == [A]
    assert store.confirm_applied({A: 7}) == 1
    row = store.observations("stack")[0]
    assert row["conflict"] == 0 and row["qty"] == 7 and row["alt_qty"] is None


def test_auto_apply_targets_skips_a_fresh_conflict_even_with_a_qualifying_primary(db):
    store = _store(db)
    store.record_observation("stack", A, 5, ts=1.0, session_id="s1")
    store.record_observation("stack", A, 5, ts=2.0, session_id="s2")
    # The ending session sees both values; the primary now has three sessions
    # and last_session is current, but the row is still a conflict.
    store.record_observation("stack", A, 5, ts=3.0, session_id="s3")
    store.record_observation("stack", A, 7, ts=4.0, session_id="s3")
    row = store.observations("stack")[0]
    assert row["conflict"] == 1 and row["last_session"] == "s3"
    assert row["seen_sessions"] == 3 and row["alt_sessions"] == 1
    assert store.auto_apply_targets({A: 3}, session_id="s3") == {}
    assert store.prefill_targets({A: 3}) == {}


def test_auto_apply_targets_plausibility_guard_boundaries_and_params(db):
    store = _store(db)
    cases = [
        (2, 9, True), (8, 9, True), (4998, 5000, True),
        (2, 16, True), (16, 2, True),  # inclusive symmetric boundary
        (2, 201, False), (201, 2, False), (100, 5, False), (5, 100, False),
        (2, 17, False), (17, 2, False),
    ]
    for i, (current, candidate, allowed) in enumerate(cases):
        ref = f"{A}Plaus{i}"
        store.record_observation("stack", ref, candidate, ts=1.0, session_id="s1")
        store.record_observation("stack", ref, candidate, ts=2.0, session_id="s2")
        targets = store.auto_apply_targets({ref: current}, session_id="s2")
        assert (targets == {ref: candidate}) is allowed, (current, candidate)

    store.record_observation("stack", A, 9, ts=1.0, session_id="s1")
    store.record_observation("stack", A, 9, ts=2.0, session_id="s2")
    assert store.auto_apply_targets({A: 2}, session_id="s2", max_ratio=3.0, margin=2) == {}
    assert store.auto_apply_targets({A: 2}, session_id="s2", max_ratio=3.5, margin=2) == {A: 9}
    assert store.auto_apply_targets({A: 2}, session_id="s2", max_ratio=3, margin=3) == {A: 9}
    assert store.auto_apply_targets({A: 2}, session_id="s2", max_qty=8) == {}
    assert store.auto_apply_targets({A: 2}, session_id="s2", max_qty=9) == {A: 9}
    assert store.auto_apply_targets({A: 2}, session_id="s2", min_sessions=3) == {}
    store.record_observation("stack", A, 9, ts=3.0, session_id="s3")
    assert store.auto_apply_targets({A: 2}, session_id="s3", min_sessions=3) == {A: 9}
    # The stale session s2 still fails the freshness check after s3 exists.
    assert store.auto_apply_targets({A: 2}, session_id="s2", min_sessions=3) == {}

    for kwargs in (
        {"section": ""},
        {"section": None},
        {"min_sessions": 0},
        {"min_sessions": True},
        {"max_ratio": 0},
        {"max_ratio": -1.0},
        {"max_ratio": float("nan")},
        {"max_ratio": True},
        {"margin": -1},
        {"margin": True},
        {"max_qty": 0},
        {"max_qty": True},
    ):
        with pytest.raises(ValueError):
            store.auto_apply_targets({A: 2}, session_id="s3", **kwargs)


def test_auto_apply_targets_confirm_clears_and_ranks_are_conservative(db):
    store = _store(db)
    # Insert out of ref order: the result is still deterministic by ref.
    store.record_observation("stack", B, 7, ts=1.0, session_id="s1")
    store.record_observation("stack", B, 7, ts=2.0, session_id="s2")
    store.record_observation("stack", A, 5, ts=1.0, session_id="s1")
    store.record_observation("stack", A, 5, ts=2.0, session_id="s2")
    targets = store.auto_apply_targets({A: 2, B: 3}, session_id="s2")
    assert targets == {A: 5, B: 7}
    assert list(targets) == sorted(targets)

    assert store.confirm_applied({A: 5}) == 1
    row = next(r for r in store.observations("stack") if r["ref"] == A)
    assert row["conflict"] == 0 and row["seen_sessions"] == 1
    assert store.auto_apply_targets({A: 5, B: 3}, session_id="s2") == {B: 7}

    # Two ranks of C disagree on the candidate -> skipped, never auto-applied.
    store.record_observation("stack", C, 4, rank=0, ts=1.0, session_id="s1")
    store.record_observation("stack", C, 4, rank=0, ts=2.0, session_id="s2")
    store.record_observation("stack", C, 6, rank=None, ts=1.0, session_id="s1")
    store.record_observation("stack", C, 6, rank=None, ts=2.0, session_id="s2")
    assert store.auto_apply_targets({C: 5}, session_id="s2") == {}
    # Two agreeing ranks of D collapse to one deterministic target.
    store.record_observation("stack", D, 7, rank=0, ts=1.0, session_id="s1")
    store.record_observation("stack", D, 7, rank=0, ts=2.0, session_id="s2")
    store.record_observation("stack", D, 7, rank=None, ts=1.0, session_id="s1")
    store.record_observation("stack", D, 7, rank=None, ts=2.0, session_id="s2")
    assert store.auto_apply_targets({D: 2}, session_id="s2") == {D: 7}
    # Other sections are never mixed into the stack selection.
    store.record_observation("equip", E, 8, ts=1.0, session_id="s1")
    store.record_observation("equip", E, 8, ts=2.0, session_id="s2")
    assert E not in store.auto_apply_targets({E: 3}, session_id="s2")
    assert store.auto_apply_targets({E: 3}, session_id="s2", section="equip") == {E: 8}


# --------------------------------------------------------------------------- confirm_applied
def test_confirm_applied_updates_existing_refs_and_clears_conflicts(db):
    store = _store(db)
    store.record_observation(
        "stack", A, 5, ts=100.0, session_id="s1", raw_name="Kuva", source="ocr"
    )
    store.record_observation(
        "stack", A, 7, ts=200.0, session_id="s1", raw_name="Kuva alt", source="ocr2"
    )
    store.record_observation("stack", B, 3, ts=100.0, session_id="s1")
    store.record_observation("stack", B, 3, ts=200.0, session_id="s2")
    store.record_observation(
        "stack", C, 2, rank=None, ts=100.0, session_id="s1"
    )
    store.record_observation("stack", C, 4, rank=2, ts=150.0, session_id="s1")
    store.record_observation("equip", A, 9, ts=100.0, session_id="s1")
    assert len(store.observations()) == 5

    current = {A: 7, B: 3, C: 9}
    before = store.summary(current)
    assert before["changed_count"] == 2 and before["conflict_count"] == 1
    prefill = store.prefill_targets(current)
    assert A not in prefill and B not in prefill
    assert prefill.get(C) in (2, 4)  # two changed ranks, ref-only contract

    updated = store.confirm_applied(
        {A: 7, B: 3, C: 9, "missing": 10}, ts=500.0
    )
    assert updated == 4  # A row + B row + two C ranks; unknown ref ignored
    rows = {(r["ref"], r["rank"]): r for r in store.observations("stack")}
    a = rows[(A, None)]
    assert a["qty"] == 7 and a["seen_count"] == 1 and a["seen_sessions"] == 1
    assert a["alt_qty"] is None and a["alt_count"] == 0
    assert a["alt_sessions"] == 0 and a["conflict"] == 0
    assert a["last_session"] == "" and a["last_seen"] == 500.0
    assert a["first_seen"] == 100.0
    assert a["raw_name"] == "Kuva alt" and a["source"] == "ocr2"
    b = rows[(B, None)]
    assert b["qty"] == 3 and b["seen_count"] == 1 and b["seen_sessions"] == 1
    assert b["last_session"] == "" and b["last_seen"] == 500.0
    assert b["first_seen"] == 100.0 and b["conflict"] == 0
    for rank in (None, 2):
        c = rows[(C, rank)]
        assert c["qty"] == 9 and c["seen_count"] == 1
        assert c["seen_sessions"] == 1 and c["conflict"] == 0
        assert c["alt_qty"] is None and c["alt_count"] == 0
        assert c["alt_sessions"] == 0 and c["last_session"] == ""
        assert c["last_seen"] == 500.0
    equip = store.observations("equip")
    assert len(equip) == 1 and equip[0]["qty"] == 9
    assert equip[0]["seen_count"] == 1 and equip[0]["last_seen"] == 100.0
    assert not any(row["ref"] == "missing" for row in store.observations())

    after = store.summary(current)
    assert after["changed"] == [] and after["changed_count"] == 0
    assert after["conflict_count"] == 0 and after["conflicts"] == []
    assert after["unchanged_count"] == 4
    assert store.prefill_targets(current) == {}

    # ts=None keeps last_seen; the primary qty still follows the confirmed target.
    assert store.confirm_applied({B: 4}) == 1
    b = next(r for r in store.observations("stack") if r["ref"] == B)
    assert b["qty"] == 4 and b["last_seen"] == 500.0 and b["last_session"] == ""
    assert store.summary({A: 7, B: 4, C: 9})["changed"] == []
    assert store.prefill_targets({A: 7, B: 4, C: 9}) == {}
    assert store.confirm_applied({}) == 0


def test_confirm_applied_validates_all_inputs_before_writes(db, monkeypatch):
    store = _store(db)
    store.record_observation("stack", A, 5, ts=100.0, session_id="s1")
    store.record_observation("stack", A, 7, ts=200.0, session_id="s1")
    before = store.observations()
    bad_calls = [
        (([("A", 7)],), {}),
        ((None,), {}),
        (({A: 7},), {"ts": 0}),
        (({A: 7},), {"ts": True}),
        (({A: 7},), {"ts": float("inf")}),
        (({A: 7},), {"ts": "100"}),
        (({A: 7},), {"section": ""}),
        (({A: 7},), {"section": None}),
        (({A: 7},), {"section": 5}),
    ]
    for value in (0, -1, True, False, 1.0, "7", None, [7], 2_147_483_648):
        bad_calls.append((({A: value},), {}))
    for key in ("", "   ", None, 5):
        bad_calls.append((({key: 7},), {}))
    for args, kwargs in bad_calls:
        with monkeypatch.context() as m:
            _forbid_transactions(m, db)
            with pytest.raises(ValueError):
                store.confirm_applied(*args, **kwargs)
        assert store.observations() == before
    assert store.confirm_applied({}) == 0
    assert store.observations() == before


def test_confirm_applied_rolls_back_all_targets_on_db_failure(db, monkeypatch):
    store = _store(db)
    store.record_observation("stack", A, 5, ts=100.0, session_id="s1")
    store.record_observation("stack", B, 4, ts=100.0, session_id="s1")
    before = store.observations()
    real_execute = db.execute
    writes = {"n": 0}

    def flaky(sql, params=()):
        if sql.lstrip().startswith("UPDATE ocr_observations"):
            writes["n"] += 1
            if writes["n"] == 2:
                raise sqlite3.OperationalError("simulated I/O error")
        return real_execute(sql, params)

    with monkeypatch.context() as m:
        m.setattr(db, "execute", flaky)
        with pytest.raises(sqlite3.OperationalError):
            store.confirm_applied({A: 9, B: 8}, ts=500.0)
    assert writes["n"] == 2
    assert store.observations() == before
    assert store.confirm_applied({A: 9, B: 8}, ts=500.0) == 2
    after = {row["ref"]: row for row in store.observations()}
    assert after[A]["qty"] == 9 and after[B]["qty"] == 8
    assert after[A]["conflict"] == 0 and after[B]["conflict"] == 0


# --------------------------------------------------------------------------- rollback / errors / clock
def test_record_observation_rolls_back_and_propagates_db_failure(db, monkeypatch):
    store = _store(db)
    store.record_observation(
        "stack", A, 5, ts=100.0, session_id="s1", raw_name="Kuva"
    )
    before = store.observations()
    real_execute = db.execute

    def flaky(sql, params=()):
        if sql.lstrip().startswith("UPDATE ocr_observations"):
            raise sqlite3.OperationalError("simulated I/O error")
        return real_execute(sql, params)

    with monkeypatch.context() as m:
        m.setattr(db, "execute", flaky)
        with pytest.raises(sqlite3.OperationalError):
            store.record_observation(
                "stack", A, 7, ts=200.0, session_id="s2", raw_name="changed"
            )
    assert store.observations() == before
    row = store.record_observation(
        "stack", A, 7, ts=200.0, session_id="s2", raw_name="changed"
    )
    assert row["qty"] == 5 and row["alt_qty"] == 7 and row["conflict"] == 1
    assert row["seen_count"] == 1 and row["seen_sessions"] == 1
    assert row["last_seen"] == 200.0 and row["last_session"] == "s2"


def test_record_observations_is_atomic_across_batch_on_failure(db, monkeypatch):
    store = _store(db)
    store.record_observation("stack", A, 5, ts=100.0, session_id="s1")
    before = store.observations()
    real_execute = db.execute
    writes = {"n": 0}

    def flaky(sql, params=()):
        if sql.lstrip().startswith(
            ("INSERT INTO ocr_observations", "UPDATE ocr_observations")
        ):
            writes["n"] += 1
            if writes["n"] == 2:
                raise sqlite3.OperationalError("simulated I/O error")
        return real_execute(sql, params)

    batch = [
        {"section": "stack", "ref": A, "qty": 5},
        {"section": "stack", "ref": B, "qty": 4},
    ]
    with monkeypatch.context() as m:
        m.setattr(db, "execute", flaky)
        with pytest.raises(sqlite3.OperationalError):
            store.record_observations(batch, ts=200.0, session_id="s2")
    assert writes["n"] == 2
    assert store.observations() == before
    assert store.record_observations(batch, ts=200.0, session_id="s2") == 2
    after = {row["ref"]: row for row in store.observations()}
    assert set(after) == {A, B}
    assert after[A]["seen_count"] == 2 and after[A]["seen_sessions"] == 2
    assert after[A]["last_seen"] == 200.0
    assert after[B]["qty"] == 4 and after[B]["seen_count"] == 1
    assert after[B]["last_seen"] == 200.0


def test_database_errors_are_not_swallowed(db, monkeypatch):
    store = _store(db)
    store.record_observation("stack", A, 5, ts=100.0)
    real_query = db.query
    real_query_one = db.query_one
    real_execute = db.execute

    def broken_query(sql, params=()):
        if "ocr_observations" in sql:
            raise sqlite3.OperationalError("simulated read error")
        return real_query(sql, params)

    with monkeypatch.context() as m:
        m.setattr(db, "query", broken_query)
        with pytest.raises(sqlite3.OperationalError):
            store.observations()
        with pytest.raises(sqlite3.OperationalError):
            store.summary()
        with pytest.raises(sqlite3.OperationalError):
            store.prefill_targets({A: 6})

    def broken_query_one(sql, params=()):
        if "ocr_observations" in sql:
            raise sqlite3.OperationalError("simulated read error")
        return real_query_one(sql, params)

    with monkeypatch.context() as m:
        m.setattr(db, "query_one", broken_query_one)
        with pytest.raises(sqlite3.OperationalError):
            store.record_observation("stack", A, 5, ts=200.0)
    assert store.observations()[0]["last_seen"] == 100.0

    def broken_execute(sql, params=()):
        if "CREATE TABLE IF NOT EXISTS ocr_observations" in sql:
            raise sqlite3.OperationalError("simulated DDL error")
        return real_execute(sql, params)

    with monkeypatch.context() as m:
        m.setattr(db, "execute", broken_execute)
        with pytest.raises(sqlite3.OperationalError):
            OcrObservationStore(db)
    assert _count(db) == 1


def test_closed_database_errors_propagate(tmp_path, catalog_path):
    database = Database(tmp_path / "closed.sqlite", catalog_path=catalog_path)
    try:
        store = _store(database)
        store.record_observation("stack", A, 1, ts=10.0)
    finally:
        database.close()
    with pytest.raises(DatabaseError):
        store.observations()
    with pytest.raises(DatabaseError):
        store.record_observation("stack", A, 2, ts=20.0)


def test_injected_clock_used_only_when_ts_is_omitted(db):
    ticks = iter([10.0, 20.0, 30.0])
    store = OcrObservationStore(db, clock=lambda: next(ticks))
    first = store.record_observation("stack", A, 5)
    assert first["first_seen"] == 10.0 and first["last_seen"] == 10.0
    second = store.record_observation("stack", A, 5)
    assert second["first_seen"] == 10.0 and second["last_seen"] == 20.0
    assert (
        store.record_observations(
            [
                {"section": "stack", "ref": B, "qty": 1},
                {"section": "stack", "ref": C, "qty": 2},
            ]
        )
        == 2
    )
    rows = {row["ref"]: row for row in store.observations()}
    assert rows[B]["first_seen"] == rows[B]["last_seen"] == 30.0
    assert rows[C]["first_seen"] == rows[C]["last_seen"] == 30.0
    # Explicit timestamps and confirm_applied(ts=None) must not consume the clock.
    explicit = store.record_observation("stack", D, 1, ts=99.0)
    assert explicit["first_seen"] == 99.0 and explicit["last_seen"] == 99.0
    assert store.confirm_applied({A: 5}) == 1
    rows = {row["ref"]: row for row in store.observations()}
    assert rows[A]["last_seen"] == 20.0 and rows[D]["last_seen"] == 99.0


# --------------------------------------------------------------------------- reset helper / concurrency
def test_clear_is_section_scoped_and_only_touches_observations(db):
    store = _store(db)
    store.record_observation("stack", A, 1, ts=10.0)
    store.record_observation("stack", B, 2, ts=10.0)
    store.record_observation("equip", A, 3, ts=10.0)
    ledger = InventoryLedger(db, clock=lambda: NOW)
    ledger.apply_snapshot(InventorySnapshot(stacks={A: 9}), "seed", ts=10.0)
    assert store.clear("stack") == 2
    assert {row["section"] for row in store.observations()} == {"equip"}
    assert (
        db.query_one(
            "SELECT qty FROM ledger_state WHERE section='stack' AND ref=?", (A,)
        )["qty"]
        == 9
    )
    assert store.clear() == 1
    assert store.observations() == []
    assert (
        db.query_one(
            "SELECT qty FROM ledger_state WHERE section='stack' AND ref=?", (A,)
        )["qty"]
        == 9
    )
    with pytest.raises(ValueError):
        store.clear("")
    with pytest.raises(ValueError):
        store.clear(5)


def test_concurrent_record_observation_is_serialized(db):
    store = _store(db)
    errors = []

    def worker():
        try:
            for index in range(25):
                store.record_observation(
                    "stack", A, 5, ts=100.0 + index, session_id="s1"
                )
        except Exception as exc:  # pragma: no cover - only on failure
            errors.append(exc)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
        assert not thread.is_alive(), "worker thread did not finish"
    assert errors == []
    row = store.observations()[0]
    assert row["qty"] == 5 and row["seen_count"] == 50
    assert row["seen_sessions"] == 1
    assert row["conflict"] == 0 and row["alt_qty"] is None
    assert row["first_seen"] == 100.0 and row["last_seen"] == 124.0


# --------------------------------------------------------------------------- provisional new items
W = "/Lotus/Types/Recipes/SentinelRecipes/PrimeWyrmSentinelBlueprint"


def test_provisional_presence_is_a_new_item_but_never_changed_prefill_or_auto(db):
    store = _store(db)
    row = store.record_observation(
        "stack",
        W,
        1,
        ts=100.0,
        session_id="s1",
        raw_name="Чертёж: Вирм Прайм",
        source=PRESENCE_SOURCE,
    )
    assert row["provisional"] == 1 and row["source"] == PRESENCE_SOURCE
    assert row["qty"] == 1 and row["seen_count"] == 1
    summary = store.summary({A: 5})
    assert summary["new_count"] == 1
    assert [r["ref"] for r in summary["new_items"]] == [W]
    new = summary["new_items"][0]
    assert new["ref"] == W and new["qty"] == 1 and new["observed_qty"] == 1
    assert new["current_qty"] is None and new["provisional"] == 1
    assert new["source"] == PRESENCE_SOURCE
    assert summary["changed"] == [] and summary["changed_count"] == 0
    assert summary["conflicts"] == [] and summary["conflict_count"] == 0
    assert summary["unchanged_count"] == 0
    assert summary["absent"] == [W] and summary["absent_count"] == 1
    assert store.prefill_targets({A: 5}) == {}
    assert store.auto_apply_targets({A: 5}, session_id="s1") == {}
    assert store.summary(None)["new_count"] == 0 and store.summary(None)["new_items"] == []
    assert "new_count" in summary and "new_items" in summary

    # A second session repeats the placeholder: still a new item, still never
    # auto-applied even though the ref is now in current_rows and would pass
    # every ordinary auto-apply gate (fresh session, two sessions, plausible).
    again = store.record_observation(
        "stack", W, 1, ts=200.0, session_id="s2", source=PRESENCE_SOURCE
    )
    assert again["seen_count"] == 2 and again["seen_sessions"] == 2
    assert store.auto_apply_targets({W: 2}, session_id="s2") == {}
    assert store.prefill_targets({W: 2}) == {}
    assert store.summary({W: 2})["changed_count"] == 0
    assert store.summary({W: 2})["new_count"] == 0
    assert store.summary({W: 2})["unchanged_count"] == 0
    # It stays a new item while the ref is absent from the ledger.
    assert store.summary({})["new_count"] == 1


def test_provisional_is_quantity_neutral_and_presence_never_downgrades_measured(db):
    store = _store(db)
    store.record_observation(
        "stack", W, 1, ts=100.0, session_id="s1", source=PRESENCE_SOURCE
    )
    # A real measured observation for the (now owned) ref replaces the
    # placeholder instead of becoming an alternate/conflict.
    measured = store.record_observation(
        "stack", W, 4, ts=200.0, session_id="s2", raw_name="ocr", source="ocr"
    )
    assert measured["qty"] == 4 and measured["provisional"] == 0
    assert measured["seen_count"] == 1 and measured["seen_sessions"] == 1
    assert measured["alt_qty"] is None and measured["conflict"] == 0
    assert store.summary({W: 2})["changed"][0]["qty"] == 4
    assert store.prefill_targets({W: 2}) == {W: 4}
    # A presence-only sighting of an ordinary measured row changes nothing.
    before = store.observations("stack")[0]
    noop = store.record_observation(
        "stack", W, 1, ts=300.0, session_id="s3", source=PRESENCE_SOURCE
    )
    assert noop == before

    # Measured provisional reading replaces a placeholder and stays provisional.
    store.record_observation(
        "stack", B, 1, ts=100.0, session_id="s1", source=PRESENCE_SOURCE
    )
    upgrade = store.record_observation(
        "stack", B, 2, ts=200.0, session_id="s2", provisional=True
    )
    assert upgrade["qty"] == 2 and upgrade["provisional"] == 1
    assert upgrade["seen_count"] == 1 and upgrade["seen_sessions"] == 1
    # A later placeholder must not downgrade the measured provisional reading.
    ignored = store.record_observation(
        "stack", B, 1, ts=300.0, session_id="s3", source=PRESENCE_SOURCE
    )
    assert ignored["qty"] == 2 and ignored["provisional"] == 1
    assert ignored["seen_count"] == 1 and ignored["last_session"] == "s2"
    assert [r["ref"] for r in store.summary({})["new_items"]] == [B]


def test_provisional_conflict_is_kept_out_of_quantity_conflicts_and_auto_apply(db):
    store = _store(db)
    store.record_observation(
        "stack", C, 1, ts=100.0, session_id="s1", source=PRESENCE_SOURCE
    )
    store.record_observation(
        "stack", C, 1, ts=110.0, session_id="s1", source=PRESENCE_SOURCE
    )
    row = store.observations("stack")[0]
    assert row["seen_count"] == 2 and row["seen_sessions"] == 1
    store.record_observation(
        "stack", C, 2, ts=120.0, session_id="s2", provisional=True
    )
    store.record_observation(
        "stack", C, 3, ts=130.0, session_id="s3", provisional=True
    )
    row = store.observations("stack")[0]
    assert row["provisional"] == 1 and row["conflict"] == 1
    assert row["qty"] == 2 and row["alt_qty"] == 3
    summary = store.summary({})
    assert summary["conflicts"] == [] and summary["conflict_count"] == 0
    assert summary["changed"] == [] and summary["changed_count"] == 0
    assert summary["new_count"] == 1
    new = summary["new_items"][0]
    assert new["ref"] == C and new["provisional"] == 1 and new["conflict"] == 1
    assert new["observed_qty"] == 2 and new["current_qty"] is None
    assert store.prefill_targets({}) == {}
    # Present in the ledger => still never auto-applied while provisional.
    assert store.auto_apply_targets({C: 5}, session_id="s3") == {}


def test_confirm_applied_promotes_a_provisional_new_ref_to_a_normal_row(db):
    store = _store(db)
    store.record_observation(
        "stack", W, 1, ts=100.0, session_id="s1", source=PRESENCE_SOURCE
    )
    assert store.summary({}).get("new_count") == 1
    updated = store.confirm_applied({W: 3}, ts=500.0)
    assert updated == 1
    row = store.observations("stack")[0]
    assert row["qty"] == 3 and row["provisional"] == 0
    assert row["seen_count"] == 1 and row["seen_sessions"] == 1
    assert row["conflict"] == 0 and row["alt_qty"] is None
    assert row["last_session"] == "" and row["last_seen"] == 500.0
    assert row["source"] == PRESENCE_SOURCE  # history kept
    # Normal summary behavior resumes: the applied qty is no longer "changed"
    # and the ref is not a new item; no re-prompt loop.
    summary = store.summary({W: 3})
    assert summary["new_count"] == 0 and summary["new_items"] == []
    assert summary["changed"] == [] and summary["unchanged_count"] == 1
    assert summary["absent"] == [] and summary["absent_count"] == 0
    assert store.prefill_targets({W: 3}) == {}
    # A later presence-only sighting of the confirmed row changes nothing.
    before = store.observations("stack")[0]
    assert store.record_observation(
        "stack", W, 1, ts=600.0, session_id="s2", source=PRESENCE_SOURCE
    ) == before
    # If the user later removes the row, the promoted observation is an
    # ordinary absent row (not a new-item suggestion again).
    gone = store.summary({})
    assert gone["absent"] == [W] and gone["new_count"] == 0


def test_dismiss_provisional_deletes_only_declined_provisional_rows(db):
    store = _store(db)
    store.record_observation(
        "stack", W, 1, ts=100.0, session_id="s1", source=PRESENCE_SOURCE
    )
    store.record_observation(
        "stack", B, 5, ts=100.0, session_id="s1", raw_name="old absent"
    )
    store.record_observation(
        "equip", W, 1, ts=100.0, session_id="s1", source=PRESENCE_SOURCE
    )
    assert store.dismiss_provisional([W, B]) == 1
    rows = store.observations()
    assert [(r["section"], r["ref"]) for r in rows] == [("equip", W), ("stack", B)]
    assert store.dismiss_provisional([W, B]) == 0
    assert store.dismiss_provisional([]) == 0
    for bad in ("not a list", W, {W: 1}, 5):
        with pytest.raises(ValueError):
            store.dismiss_provisional(bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        store.dismiss_provisional([W, ""])


def test_provisional_flag_validation_and_batch_override(db):
    store = _store(db)
    with pytest.raises(ValueError):
        store.record_observation("stack", W, 2, source=PRESENCE_SOURCE)
    with pytest.raises(ValueError):
        store.record_observation("stack", W, 1, provisional=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        store.record_observations(
            [{"section": "stack", "ref": W, "qty": 2, "source": PRESENCE_SOURCE}]
        )
    with pytest.raises(ValueError):
        store.record_observations(
            [{"section": "stack", "ref": W, "qty": 1}], provisional="yes"  # type: ignore[arg-type]
        )
    assert store.observations() == []
    count = store.record_observations(
        [
            {"section": "stack", "ref": W, "qty": 1, "source": PRESENCE_SOURCE},
            {"section": "stack", "ref": B, "qty": 5, "provisional": True},
        ],
        ts=100.0,
        session_id="s1",
    )
    assert count == 2
    rows = {r["ref"]: r for r in store.observations("stack")}
    assert rows[W]["provisional"] == 1 and rows[W]["source"] == PRESENCE_SOURCE
    assert rows[B]["provisional"] == 1 and rows[B]["source"] == "ocr" and rows[B]["qty"] == 5
    summary = store.summary({})
    assert [r["ref"] for r in summary["new_items"]] == [B, W]
    assert summary["new_count"] == 2


def test_old_observation_table_is_migrated_with_provisional_default_zero(db):
    db.execute(
        "CREATE TABLE ocr_observations ("
        "section TEXT NOT NULL, ref TEXT NOT NULL, rank INTEGER NOT NULL DEFAULT -1, "
        "qty INTEGER NOT NULL, seen_count INTEGER NOT NULL DEFAULT 1, "
        "seen_sessions INTEGER NOT NULL DEFAULT 1, alt_qty INTEGER, "
        "alt_count INTEGER NOT NULL DEFAULT 0, alt_sessions INTEGER NOT NULL DEFAULT 0, "
        "conflict INTEGER NOT NULL DEFAULT 0, first_seen REAL NOT NULL, "
        "last_seen REAL NOT NULL, last_session TEXT NOT NULL DEFAULT '', "
        "raw_name TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'ocr', "
        "PRIMARY KEY (section, ref, rank))"
    )
    db.execute(
        "INSERT INTO ocr_observations (section, ref, qty, first_seen, last_seen) "
        "VALUES ('stack', ?, 5, 10.0, 10.0)",
        (A,),
    )
    store = _store(db)
    columns = [c["name"] for c in db.query("PRAGMA table_info(ocr_observations)")]
    assert "provisional" in columns
    rows = store.observations("stack")
    assert len(rows) == 1 and rows[0]["provisional"] == 0 and rows[0]["qty"] == 5
    # The migrated row keeps working as ordinary quantity evidence.
    assert store.summary({A: 3})["changed_count"] == 1


# --------------------------------------------------------------------------- auto_add_targets
def test_auto_add_targets_requires_two_clean_fresh_sessions_and_presence_qty_is_one(db):
    store = _store(db)
    store.record_observation(
        "stack", W, 1, ts=100.0, session_id="s1", source=PRESENCE_SOURCE
    )
    # One session (even with several frames of it) is never enough.
    assert store.auto_add_targets({}, session_id="s1", allowed_refs={W}) == {}
    store.record_observation(
        "stack", W, 1, ts=110.0, session_id="s1", source=PRESENCE_SOURCE
    )
    assert store.auto_add_targets({}, session_id="s1", allowed_refs={W}) == {}
    # An empty ledger or unrelated owned rows both allow the absent new ref.
    store.record_observation(
        "stack", W, 1, ts=200.0, session_id="s2", source=PRESENCE_SOURCE
    )
    assert store.auto_add_targets({}, session_id="s2", allowed_refs={W}) == {W: 1}
    assert store.auto_add_targets({A: 5}, session_id="s2", allowed_refs={W}) == {W: 1}
    # Only the just-ended session may add: an older s1/s2 close is stale.
    assert store.auto_add_targets({}, session_id="s3", allowed_refs={W}) == {}
    assert store.auto_add_targets({}, session_id="s1", allowed_refs={W}) == {}
    # A ref already owned by the ledger is never an add target.
    assert store.auto_add_targets({W: 7}, session_id="s2", allowed_refs={W}) == {}
    before = store.observations()
    assert store.auto_add_targets({}, session_id="s2", allowed_refs={W}) == {W: 1}
    assert store.observations() == before  # selection is strictly read-only
    # Confirming the applied target promotes it: no new-item prompt remains.
    assert store.confirm_applied({W: 1}) == 1
    row = store.observations("stack")[0]
    assert row["provisional"] == 0 and row["qty"] == 1
    assert row["last_session"] == "" and row["seen_sessions"] == 1
    assert store.summary({W: 1})["new_count"] == 0


def test_auto_add_targets_keeps_measured_qty_and_enforces_allowed_refs(db):
    store = _store(db)
    for session_id, ts in (("s1", 100.0), ("s2", 200.0)):
        store.record_observation(
            "stack",
            W,
            4,
            ts=ts,
            session_id=session_id,
            raw_name="Чертёж: Вирм Прайм",
            source="ocr",
            provisional=True,
        )
    # Measured provisional evidence keeps its exact quantity, never qty 1.
    assert store.auto_add_targets({}, session_id="s2", allowed_refs=[W]) == {W: 4}
    assert store.auto_add_targets({A: 9}, session_id="s2", allowed_refs=[W, A]) == {W: 4}
    assert store.auto_add_targets({}, session_id="s2", allowed_refs=[W], max_qty=3) == {}
    assert store.auto_add_targets({}, session_id="s2", allowed_refs=[W], max_qty=4) == {W: 4}
    # The allowed catalog universe is mandatory: disallowed/missing values fail closed.
    for allowed in (set(), [A, B], "not-a-set-of-refs", W, None, 5, {W: "ignored"}):
        assert (
            store.auto_add_targets({}, session_id="s2", allowed_refs=allowed) == {}
        ), allowed
    assert (
        store.auto_add_targets({}, session_id="s2", allowed_refs=(ref for ref in [W]))
        == {W: 4}
    )
    # Invalid/blank allowed entries are ignored; the valid ref still works.
    assert (
        store.auto_add_targets(
            {}, session_id="s2", allowed_refs=[None, "", "  ", 7, W]
        )
        == {W: 4}
    )
    # Other sections never contribute add targets.
    assert (
        store.auto_add_targets(
            {}, session_id="s2", allowed_refs={W}, section="equip"
        )
        == {}
    )


def test_auto_add_targets_rejects_conflicts_icon_only_and_non_provisional(db):
    store = _store(db)
    # Two clean sessions would qualify; a third-session different qty makes it a conflict.
    store.record_observation("stack", W, 2, ts=1.0, session_id="s1", provisional=True)
    store.record_observation("stack", W, 2, ts=2.0, session_id="s2", provisional=True)
    assert store.auto_add_targets({}, session_id="s2", allowed_refs={W}) == {W: 2}
    store.record_observation("stack", W, 3, ts=3.0, session_id="s3", provisional=True)
    row = store.observations("stack")[0]
    assert row["provisional"] == 1 and row["conflict"] == 1
    assert store.auto_add_targets({}, session_id="s3", allowed_refs={W}) == {}
    assert [r["ref"] for r in store.summary({})["new_items"]] == [W]

    # Icon-only evidence: two clean sessions, yet never an automatic addition.
    for session_id in ("i1", "i2"):
        store.record_observation(
            "stack", B, 2, session_id=session_id, provisional=True, source=ICON_SOURCE
        )
    row = next(r for r in store.observations("stack") if r["ref"] == B)
    assert row["seen_sessions"] == 2 and row["conflict"] == 0
    assert row["source"] == ICON_SOURCE
    assert store.auto_add_targets({}, session_id="i2", allowed_refs={B}) == {}

    # An unrecognized/custom source is not OCR evidence either.
    for session_id in ("u1", "u2"):
        store.record_observation(
            "stack", C, 6, session_id=session_id, provisional=True, source="unknown"
        )
    assert store.auto_add_targets({}, session_id="u2", allowed_refs={C}) == {}

    # Ordinary (non-provisional) absent observations are never auto-added.
    store.record_observation("stack", D, 5, session_id="o1")
    store.record_observation("stack", D, 5, session_id="o2")
    assert store.auto_add_targets({}, session_id="o2", allowed_refs={D}) == {}
    summary = store.summary({})
    assert {r["ref"] for r in summary["new_items"]} == {W, B, C}


def test_auto_add_targets_ranks_must_agree_and_arguments_are_validated(db):
    store = _store(db)
    for session_id, ts in (("s1", 1.0), ("s2", 2.0)):
        store.record_observation(
            "stack", W, 2, rank=0, ts=ts, session_id=session_id, provisional=True
        )
        store.record_observation(
            "stack", W, 3, rank=1, ts=ts, session_id=session_id, provisional=True
        )
    assert store.auto_add_targets({}, session_id="s2", allowed_refs={W}) == {}
    for session_id, ts in (("s1", 1.0), ("s2", 2.0)):
        store.record_observation(
            "stack", B, 4, rank=0, ts=ts, session_id=session_id, provisional=True
        )
        store.record_observation(
            "stack", B, 4, rank=None, ts=ts, session_id=session_id, provisional=True
        )
    assert store.auto_add_targets({}, session_id="s2", allowed_refs={B}) == {B: 4}

    with pytest.raises(TypeError):
        store.auto_add_targets({}, session_id="s2")  # allowed_refs is required
    for bad_session in ("", "   ", None, 1, True):
        with pytest.raises(ValueError):
            store.auto_add_targets({}, session_id=bad_session, allowed_refs={W})
    for kwargs in (
        {"section": ""},
        {"section": None},
        {"min_sessions": 0},
        {"min_sessions": True},
        {"max_qty": 0},
        {"max_qty": True},
    ):
        with pytest.raises(ValueError):
            store.auto_add_targets({}, session_id="s2", allowed_refs={W}, **kwargs)
    for bad_current in (None, [], "not a mapping", 42, object()):
        assert (
            store.auto_add_targets(bad_current, session_id="s2", allowed_refs={W}) == {}
        )
    before = store.observations()
    assert store.auto_add_targets({}, session_id="s2", allowed_refs={B}, min_sessions=3) == {}
    assert store.observations() == before


def test_auto_add_counts_only_ocr_sessions_after_icon_evidence_in_both_orders(db):
    store = _store(db)
    # Icon evidence first, then one OCR session: still only one OCR session.
    store.record_observation(
        "stack", W, 4, ts=1.0, session_id="i1", provisional=True, source=ICON_SOURCE
    )
    store.record_observation(
        "stack", W, 4, ts=2.0, session_id="o1", provisional=True, source="ocr"
    )
    row = store.observations("stack")[0]
    assert row["source"] == "ocr" and row["qty"] == 4
    assert row["seen_sessions"] == 1 and row["last_session"] == "o1"
    assert row["seen_count"] == 1 and row["conflict"] == 0 and row["alt_qty"] is None
    assert store.auto_add_targets({}, session_id="o1", allowed_refs={W}) == {}
    # A later icon session is ignored: no second session and no false conflict.
    store.record_observation(
        "stack", W, 5, ts=3.0, session_id="i2", provisional=True, source=ICON_SOURCE
    )
    row = store.observations("stack")[0]
    assert row["qty"] == 4 and row["source"] == "ocr"
    assert row["seen_sessions"] == 1 and row["last_session"] == "o1"
    assert row["conflict"] == 0 and row["alt_qty"] is None
    assert store.auto_add_targets({}, session_id="i2", allowed_refs={W}) == {}
    # A second OCR session is what unlocks the automatic addition.
    store.record_observation(
        "stack", W, 4, ts=4.0, session_id="o2", provisional=True, source="ocr"
    )
    assert store.auto_add_targets({}, session_id="o2", allowed_refs={W}) == {W: 4}

    # OCR evidence first, then icon evidence: the icon session never counts.
    store.record_observation(
        "stack", B, 3, ts=1.0, session_id="o1", provisional=True, source="ocr"
    )
    store.record_observation(
        "stack", B, 2, ts=2.0, session_id="i1", provisional=True, source=ICON_SOURCE
    )
    row = next(r for r in store.observations("stack") if r["ref"] == B)
    assert row["qty"] == 3 and row["source"] == "ocr"
    assert row["seen_sessions"] == 1 and row["last_session"] == "o1"
    assert row["conflict"] == 0 and row["alt_qty"] is None
    assert store.auto_add_targets({}, session_id="i1", allowed_refs={B}) == {}
    store.record_observation(
        "stack", B, 3, ts=3.0, session_id="o2", provisional=True, source="ocr"
    )
    assert store.auto_add_targets({}, session_id="o2", allowed_refs={B}) == {B: 3}

    # Any other non-OCR source follows the same single-channel rule.
    for session_id, ts in (("x1", 1.0), ("x2", 2.0)):
        store.record_observation(
            "stack", C, 5, ts=ts, session_id=session_id, provisional=True, source="unknown"
        )
    assert store.auto_add_targets({}, session_id="x2", allowed_refs={C}) == {}
    store.record_observation(
        "stack", C, 5, ts=3.0, session_id="o1", provisional=True, source="ocr"
    )
    row = next(r for r in store.observations("stack") if r["ref"] == C)
    assert row["source"] == "ocr" and row["seen_sessions"] == 1
    assert row["last_session"] == "o1" and row["conflict"] == 0
    assert store.auto_add_targets({}, session_id="o1", allowed_refs={C}) == {}
    store.record_observation(
        "stack", C, 5, ts=4.0, session_id="o2", provisional=True, source="ocr"
    )
    assert store.auto_add_targets({}, session_id="o2", allowed_refs={C}) == {C: 5}


def test_icon_placeholder_never_blocks_or_conflicts_with_ocr_evidence(db):
    store = _store(db)
    # Icon presence placeholder, then a measured OCR qty > 1.
    store.record_observation(
        "stack", W, 1, ts=1.0, session_id="i1", source=ICON_PRESENCE_SOURCE
    )
    row = store.observations("stack")[0]
    assert row["provisional"] == 1 and row["source"] == ICON_PRESENCE_SOURCE
    assert row["qty"] == 1 and row["seen_sessions"] == 1
    assert store.auto_add_targets({}, session_id="i1", allowed_refs={W}) == {}
    # Two icon-only placeholder sessions still never count as OCR sessions.
    store.record_observation(
        "stack", W, 1, ts=2.0, session_id="i2", source=ICON_PRESENCE_SOURCE
    )
    assert store.auto_add_targets({}, session_id="i2", allowed_refs={W}) == {}
    # First OCR measured sighting replaces the placeholder cleanly (no conflict).
    store.record_observation(
        "stack", W, 4, ts=3.0, session_id="o1", provisional=True, source="ocr"
    )
    row = store.observations("stack")[0]
    assert row["source"] == "ocr" and row["qty"] == 4 and row["provisional"] == 1
    assert row["seen_count"] == 1 and row["seen_sessions"] == 1
    assert row["conflict"] == 0 and row["alt_qty"] is None
    assert row["last_session"] == "o1"
    assert store.auto_add_targets({}, session_id="o1", allowed_refs={W}) == {}
    # A later icon placeholder never downgrades the OCR measured qty.
    before = row
    assert (
        store.record_observation(
            "stack", W, 1, ts=4.0, session_id="i3", source=ICON_PRESENCE_SOURCE
        )
        == before
    )
    store.record_observation(
        "stack", W, 4, ts=5.0, session_id="o2", provisional=True, source="ocr"
    )
    assert store.auto_add_targets({}, session_id="o2", allowed_refs={W}) == {W: 4}

    # Icon placeholder then OCR presence must not be dropped: it starts the OCR
    # session count at one, and a second OCR presence completes two sessions.
    store.record_observation(
        "stack", B, 1, ts=1.0, session_id="i1", source=ICON_PRESENCE_SOURCE
    )
    store.record_observation(
        "stack", B, 1, ts=2.0, session_id="o1", source=PRESENCE_SOURCE
    )
    row = next(r for r in store.observations("stack") if r["ref"] == B)
    assert row["source"] == PRESENCE_SOURCE and row["qty"] == 1
    assert row["provisional"] == 1 and row["conflict"] == 0
    assert row["seen_sessions"] == 1 and row["last_session"] == "o1"
    assert store.auto_add_targets({}, session_id="o1", allowed_refs={B}) == {}
    store.record_observation(
        "stack", B, 1, ts=3.0, session_id="o2", source=PRESENCE_SOURCE
    )
    assert store.auto_add_targets({}, session_id="o2", allowed_refs={B}) == {B: 1}

    # OCR presence first, then an icon measured qty > 1: the icon is ignored and
    # the OCR placeholder still reaches the two-session threshold.
    store.record_observation(
        "stack", C, 1, ts=1.0, session_id="o1", source=PRESENCE_SOURCE
    )
    store.record_observation(
        "stack", C, 5, ts=2.0, session_id="i1", provisional=True, source=ICON_SOURCE
    )
    row = next(r for r in store.observations("stack") if r["ref"] == C)
    assert row["qty"] == 1 and row["source"] == PRESENCE_SOURCE
    assert row["seen_sessions"] == 1 and row["conflict"] == 0
    store.record_observation(
        "stack", C, 1, ts=3.0, session_id="o2", source=PRESENCE_SOURCE
    )
    assert store.auto_add_targets({}, session_id="o2", allowed_refs={C}) == {C: 1}


def test_icon_only_manual_list_keeps_placeholder_and_conflict_semantics(db):
    store = _store(db)
    store.record_observation(
        "stack", W, 1, ts=1.0, session_id="i1", source=ICON_PRESENCE_SOURCE
    )
    row = store.observations("stack")[0]
    assert row["provisional"] == 1 and row["source"] == ICON_PRESENCE_SOURCE
    assert row["qty"] == 1 and row["conflict"] == 0
    # An icon measured sighting replaces the icon placeholder and resets counters.
    store.record_observation(
        "stack", W, 3, ts=2.0, session_id="i2", provisional=True, source=ICON_SOURCE
    )
    measured = store.observations("stack")[0]
    assert measured["provisional"] == 1 and measured["source"] == ICON_SOURCE
    assert measured["qty"] == 3 and measured["seen_count"] == 1
    assert measured["seen_sessions"] == 1 and measured["conflict"] == 0
    # A later icon placeholder never downgrades the icon measured qty.
    assert (
        store.record_observation(
            "stack", W, 1, ts=3.0, session_id="i3", source=ICON_PRESENCE_SOURCE
        )
        == measured
    )
    # Diverging icon quantities keep the manual conflict flag, never OCR evidence.
    store.record_observation(
        "stack", W, 4, ts=4.0, session_id="i4", provisional=True, source=ICON_SOURCE
    )
    row = store.observations("stack")[0]
    assert row["provisional"] == 1 and row["source"] == ICON_SOURCE
    assert row["qty"] == 3 and row["alt_qty"] == 4 and row["conflict"] == 1
    summary = store.summary({})
    assert [r["ref"] for r in summary["new_items"]] == [W]
    assert summary["new_items"][0]["qty"] == 3
    assert summary["new_items"][0]["conflict"] == 1
    assert store.auto_add_targets({}, session_id="i4", allowed_refs={W}) == {}
    # The icon presence source is presence-only: qty must be the placeholder 1.
    with pytest.raises(ValueError):
        store.record_observation("stack", B, 2, source=ICON_PRESENCE_SOURCE)


def test_legacy_provisional_evidence_is_invalidated_once_and_ocr_counts_restart(
    db, catalog_path
):
    # Prior-version table (provisional column already present, no meta marker).
    db.execute(
        "CREATE TABLE ocr_observations ("
        "section TEXT NOT NULL, ref TEXT NOT NULL, rank INTEGER NOT NULL DEFAULT -1, "
        "qty INTEGER NOT NULL, seen_count INTEGER NOT NULL DEFAULT 1, "
        "seen_sessions INTEGER NOT NULL DEFAULT 1, alt_qty INTEGER, "
        "alt_count INTEGER NOT NULL DEFAULT 0, alt_sessions INTEGER NOT NULL DEFAULT 0, "
        "conflict INTEGER NOT NULL DEFAULT 0, first_seen REAL NOT NULL, "
        "last_seen REAL NOT NULL, last_session TEXT NOT NULL DEFAULT '', "
        "raw_name TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'ocr', "
        "provisional INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY (section, ref, rank))"
    )
    insert = (
        "INSERT INTO ocr_observations (section, ref, qty, seen_count, seen_sessions, "
        "alt_qty, alt_count, alt_sessions, conflict, first_seen, last_seen, "
        "last_session, raw_name, source, provisional) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )
    # Legacy icon/OCR provisional row stored under an OCR source with old counts.
    db.execute(
        insert,
        ("stack", W, 3, 4, 3, 4, 1, 1, 1, 10.0, 40.0, "old-s3",
         "icon/ocr legacy", "ocr", 1),
    )
    # Legacy presence placeholder also stored under an OCR source.
    db.execute(
        insert,
        ("stack", B, 1, 2, 2, None, 0, 0, 0, 20.0, 50.0, "old-b2",
         "legacy presence", "ocr_presence", 1),
    )
    # Owned non-provisional observation must survive the migration untouched.
    db.execute(
        insert,
        ("stack", C, 7, 5, 4, 9, 2, 2, 1, 5.0, 60.0, "owned-s4",
         "owned", "ocr", 0),
    )

    # Reopen the database file: the first store open triggers the one-time
    # invalidation of pre-upgrade provisional evidence.
    db.close()
    reopened_db = Database(db.path, catalog_path=catalog_path)
    store = _store(reopened_db)
    rows = {r["ref"]: r for r in store.observations("stack")}
    for ref, qty in ((W, 3), (B, 1)):
        row = rows[ref]
        assert row["provisional"] == 1 and row["qty"] == qty
        assert row["source"] == LEGACY_SOURCE
        assert row["seen_count"] == 1 and row["seen_sessions"] == 1
        assert row["alt_qty"] is None and row["alt_count"] == 0
        assert row["alt_sessions"] == 0 and row["conflict"] == 0
        assert row["last_session"] == ""
    assert rows[W]["first_seen"] == 10.0 and rows[W]["last_seen"] == 40.0
    assert rows[W]["raw_name"] == "icon/ocr legacy"
    owned = rows[C]
    assert owned["provisional"] == 0 and owned["source"] == "ocr"
    assert owned["qty"] == 7 and owned["seen_count"] == 5
    assert owned["seen_sessions"] == 4 and owned["last_session"] == "owned-s4"
    assert owned["alt_qty"] == 9 and owned["alt_count"] == 2
    assert owned["alt_sessions"] == 2 and owned["conflict"] == 1
    assert owned["raw_name"] == "owned"
    # The invalidated rows remain visible only as manual new-item candidates.
    assert [r["ref"] for r in store.summary({})["new_items"]] == [B, W]
    assert store.auto_add_targets(
        {}, session_id="old-s3", allowed_refs={W, B}
    ) == {}
    assert store.auto_add_targets(
        {}, session_id="old-b2", allowed_refs={W, B}
    ) == {}

    # One new OCR session starts counting from one: old sessions never count.
    store.record_observation(
        "stack", W, 3, ts=100.0, session_id="new-s1", provisional=True, source="ocr"
    )
    store.record_observation(
        "stack", B, 1, ts=100.0, session_id="new-s1", source=PRESENCE_SOURCE
    )
    rows = {r["ref"]: r for r in store.observations("stack")}
    assert rows[W]["source"] == "ocr" and rows[W]["seen_sessions"] == 1
    assert rows[B]["source"] == PRESENCE_SOURCE and rows[B]["seen_sessions"] == 1
    for ref in (W, B):
        assert rows[ref]["provisional"] == 1 and rows[ref]["seen_count"] == 1
        assert rows[ref]["last_session"] == "new-s1" and rows[ref]["conflict"] == 0
    assert store.auto_add_targets(
        {}, session_id="new-s1", allowed_refs={W, B}
    ) == {}

    # The second new OCR session completes the two-session proof.
    store.record_observation(
        "stack", W, 3, ts=200.0, session_id="new-s2", provisional=True, source="ocr"
    )
    store.record_observation(
        "stack", B, 1, ts=200.0, session_id="new-s2", source=PRESENCE_SOURCE
    )
    assert store.auto_add_targets(
        {}, session_id="new-s2", allowed_refs={W, B}
    ) == {W: 3, B: 1}

    # Reopening must not invalidate post-migration evidence again.
    reopened = _store(reopened_db)
    rows = {r["ref"]: r for r in reopened.observations("stack")}
    assert rows[W]["source"] == "ocr" and rows[W]["seen_sessions"] == 2
    assert rows[B]["source"] == PRESENCE_SOURCE and rows[B]["seen_sessions"] == 2
    assert reopened.auto_add_targets(
        {}, session_id="new-s2", allowed_refs={W, B}
    ) == {W: 3, B: 1}
    assert rows[C] == owned
    assert (
        reopened_db.query_one("SELECT COUNT(*) AS n FROM ocr_observation_meta")["n"]
        == 1
    )
    reopened_db.close()


# --------------------------------------------------------------------------- unknown/ambiguous OCR queue
def _unknown_cell(text: str, status: str = "unknown", **extra):
    data = {"status": status, "text": text}
    data.update(extra)
    return data


def _unknown_store(db, clock=lambda: 100.0):
    return OcrObservationStore(db, clock=clock)


def test_unknown_collect_keeps_only_meaningful_unknown_and_ambiguous_texts():
    cells = [
        _unknown_cell("Совпавший предмет", "matched"),
        _unknown_cell("Пустой текст", "empty"),
        _unknown_cell("Ошибка OCR", "error"),
        _unknown_cell("   \n\t  ", "unknown"),
        _unknown_cell("123456", "unknown"),
        _unknown_cell("x3", "unknown"),
        _unknown_cell("1 234", "ambiguous"),
        _unknown_cell("...???", "unknown"),
        _unknown_cell("аб", "unknown"),
        _unknown_cell("аааа", "unknown"),
        _unknown_cell("Новый чертёж Прайм", "unknown"),
        _unknown_cell("Возможный предмет", "ambiguous"),
        _unknown_cell("новый   ЧЕРТЁЖ прайм", "ambiguous"),
        _unknown_cell("", "unknown", name="Только имя"),
        _unknown_cell("Полный текст 5", "unknown", name="Имя из ячейки"),
    ]
    out = collect_unknown_ocr_texts(cells)
    assert [entry["text"] for entry in out] == [
        "Новый чертёж Прайм",
        "Возможный предмет",
        "Только имя",
        "Имя из ячейки",
    ]
    # A later ambiguous sighting upgrades the same casefolded text.
    assert out[0]["status"] == "ambiguous"
    assert out[1]["status"] == "ambiguous"
    assert out[2]["status"] == "unknown"


def test_unknown_collect_limit_bounds_unique_entries_and_accepts_scanned_cells():
    cells = [
        _unknown_cell("Предмет один", "unknown"),
        _unknown_cell("Предмет два", "unknown"),
        _unknown_cell("ПРЕДМЕТ ОДИН", "unknown"),
        _unknown_cell("Предмет три", "ambiguous"),
    ]
    out = collect_unknown_ocr_texts(cells, limit=2)
    assert [entry["text"] for entry in out] == ["Предмет один", "Предмет два"]
    assert len(collect_unknown_ocr_texts(cells, limit=1000)) == 3
    cell = ScannedCell(
        index=0, box=(0, 0, 1, 1), status="ambiguous", text="Сырой текст",
        name="Разобранное имя", alternatives=(("ref:a", 80.0),)
    )
    assert collect_unknown_ocr_texts([cell]) == [
        {"text": "Разобранное имя", "status": "ambiguous"}
    ]
    assert collect_unknown_ocr_texts("не итерируем как символы") == []
    assert collect_unknown_ocr_texts(None) == []


def test_unknown_text_helpers_normalize_whitespace_and_reject_short_noise():
    assert normalize_unknown_text("  Новый\n\tпредмет  ") == "Новый предмет"
    assert normalize_unknown_text(None) == ""
    assert normalize_unknown_text("а" * 500)
    assert len(normalize_unknown_text("а" * 500)) <= 200
    assert is_meaningful_unknown_text("Новый предмет")
    assert not is_meaningful_unknown_text("12 345")
    assert not is_meaningful_unknown_text("аб")
    assert not is_meaningful_unknown_text("!?..")


def test_unknown_queue_persists_bounded_rows_across_reopen(tmp_path, catalog_path):
    path = tmp_path / "unknowns.sqlite"
    db = Database(path, catalog_path=catalog_path)
    try:
        store = _unknown_store(db)
        info = db.query("PRAGMA table_info(ocr_unknowns)")
        assert [col["name"] for col in info] == [
            "section",
            "text_key",
            "raw_text",
            "status",
            "seen_count",
            "session_count",
            "first_seen",
            "last_seen",
            "last_session",
        ]
        pk = [c["name"] for c in sorted((c for c in info if c["pk"]), key=lambda c: c["pk"])]
        assert pk == ["section", "text_key"]
        assert store.record_unknown_cells(
            [
                _unknown_cell("Новый чертёж", "unknown"),
                _unknown_cell("Спорный предмет", "ambiguous"),
            ],
            section="stack",
            ts=10.0,
            session_id="s1",
        ) == 2
        # ensure_schema on the same database is idempotent and keeps the queue.
        assert _unknown_store(db).unknown_count("stack") == 2
        assert store.observations("stack") == []
        assert store.summary({}, section="stack")["total"] == 0
        assert store.auto_apply_targets(
            {}, session_id="s1", section="stack"
        ) == {}
        assert store.auto_add_targets(
            {}, session_id="s1", allowed_refs=["ref:a"], section="stack"
        ) == {}
        rows = store.unknowns("stack")
        assert {row["raw_text"] for row in rows} == {
            "Новый чертёж",
            "Спорный предмет",
        }
        first = next(row for row in rows if row["raw_text"] == "Новый чертёж")
        assert first["status"] == "unknown"
        assert first["seen_count"] == 1 and first["session_count"] == 1
        assert first["first_seen"] == 10.0 and first["last_seen"] == 10.0
        assert first["last_session"] == "s1"
    finally:
        db.close()
    reopened = Database(path, catalog_path=catalog_path)
    try:
        store = OcrObservationStore(reopened)
        rows = store.unknowns("stack")
        assert len(rows) == 2
        assert store.unknown_count("stack") == 2
        assert store.observations("stack") == []
    finally:
        reopened.close()


def test_unknown_queue_repeat_upgrades_status_counts_sessions_and_keeps_first_seen(
    tmp_path, catalog_path
):
    db = Database(tmp_path / "repeat.sqlite", catalog_path=catalog_path)
    try:
        store = _unknown_store(db)
        store.record_unknown_cells(
            [_unknown_cell("Новый предмет", "unknown")], ts=10.0, session_id="s1"
        )
        store.record_unknown_cells(
            [
                _unknown_cell("новый   ПРЕДМЕТ", "unknown"),
                _unknown_cell("НОВЫЙ ПРЕДМЕТ", "unknown"),  # duplicate in one frame
            ],
            ts=20.0,
            session_id="s1",
        )
        row = store.unknowns("stack")[0]
        assert row["seen_count"] == 2  # one increment per call/frame
        assert row["session_count"] == 1
        assert row["first_seen"] == 10.0 and row["last_seen"] == 20.0
        store.record_unknown_cells(
            [_unknown_cell("Новый предмет", "ambiguous")], ts=30.0, session_id="s2"
        )
        row = store.unknowns("stack")[0]
        assert row["status"] == "ambiguous"
        assert row["seen_count"] == 3 and row["session_count"] == 2
        assert row["first_seen"] == 10.0 and row["last_seen"] == 30.0
        # Unknown never downgrades an already ambiguous text.
        store.record_unknown_cells(
            [_unknown_cell("Новый предмет", "unknown")], ts=40.0, session_id="s3"
        )
        row = store.unknowns("stack")[0]
        assert row["status"] == "ambiguous"
        assert row["session_count"] == 3
    finally:
        db.close()


def test_unknown_queue_is_bounded_to_newest_unique_entries(tmp_path, catalog_path):
    db = Database(tmp_path / "cap.sqlite", catalog_path=catalog_path)
    try:
        store = _unknown_store(db)
        old = [_unknown_cell("Старый текст %03d" % i, "unknown") for i in range(40)]
        new = [_unknown_cell("Новый текст %03d" % i, "unknown") for i in range(30)]
        assert store.record_unknown_cells(old, ts=10.0) == 40
        assert store.record_unknown_cells(new, ts=20.0) == 30
        rows = store.unknowns("stack", limit=1000)
        assert len(rows) == UNKNOWN_QUEUE_LIMIT
        assert store.unknown_count("stack") == UNKNOWN_QUEUE_LIMIT
        texts = {row["raw_text"] for row in rows}
        assert {entry["text"] for entry in new} <= texts
        assert "Старый текст 039" not in texts
        assert all(row["last_seen"] == 20.0 for row in rows[:30])
    finally:
        db.close()


def test_dismiss_unknowns_deletes_only_matching_queue_rows(tmp_path, catalog_path):
    db = Database(tmp_path / "dismiss.sqlite", catalog_path=catalog_path)
    try:
        store = _unknown_store(db)
        store.record_observation(
            "stack", "ref:a", 3, ts=10.0, session_id="s1", raw_name="owned"
        )
        store.record_unknown_cells(
            [
                _unknown_cell("Новый чертёж", "unknown"),
                _unknown_cell("Спорный предмет", "ambiguous"),
            ],
            ts=10.0,
            section="stack",
        )
        assert store.dismiss_unknowns(["  новый   ЧЕРТЁЖ "], section="stack") == 1
        assert [row["raw_text"] for row in store.unknowns("stack")] == [
            "Спорный предмет"
        ]
        assert store.unknown_count("stack") == 1
        # The ordinary observation is untouched and unknown rows never appear in it.
        assert [row["ref"] for row in store.observations("stack")] == ["ref:a"]
        assert store.dismiss_unknowns([], section="stack") == 0
        assert store.clear_unknowns("stack") == 1
        assert store.unknown_count("stack") == 0
        assert store.observations("stack")[0]["ref"] == "ref:a"
    finally:
        db.close()
