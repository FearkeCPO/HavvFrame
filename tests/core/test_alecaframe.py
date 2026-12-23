"""Tests for the AlecaFrame cache reader + watcher (primary inventory source).

Uses small synthetic inventories encrypted in-test with the public AES-128-CBC key
(no real account data involved).  The end-to-end test wires the watcher to
InventoryService on an isolated temp database built from the shipped catalog copy.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

import pytest
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from havvframe.core.catalog import Catalog
from havvframe.core.db import Database
from havvframe.inventory import alecaframe as af
from havvframe.inventory.alecaframe import (
    ALECAFRAME_IV,
    ALECAFRAME_KEY,
    AlecaFrameReadError,
    AlecaFrameWatcher,
    decrypt_alecaframe,
    parse_alecaframe_plaintext,
    read_alecaframe,
    try_read_alecaframe,
)
from havvframe.inventory.service import InventoryService
from havvframe.inventory.normalizer import FULL_INVENTORY_SECTIONS

from .conftest import CATALOG_PATH

KUVA_REF = "/Lotus/Types/Items/MiscItems/Kuva"
PRIME_BUCKS_REF = "/Lotus/Types/Items/MiscItems/PrimeBucks"
FORMA_BP_REF = "/Lotus/Types/Recipes/Components/FormaBlueprint"
GYRE_ROOT = "/Lotus/Powersuits/Gyre/GyrePrime"
IMMORTAL_ONE = "/Lotus/Upgrades/Mods/Immortal/ImmortalOneMod"
MESO_BRONZE = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"


def make_payload(kuva: int = 7) -> dict:
    payload = {
        "LastInventorySync": {"$oid": "sync-sample"},
        "RegularCredits": 1000,
        "PremiumCredits": 20,
        "PremiumCreditsFree": 0,
        "Suits": [{"ItemType": GYRE_ROOT, "ItemId": {"$oid": "i1"}, "XP": 10}],
        "MiscItems": [
            {"ItemType": KUVA_REF, "ItemCount": kuva},
            {"ItemType": MESO_BRONZE, "ItemCount": 2},
            {"ItemType": PRIME_BUCKS_REF, "ItemCount": 12},
        ],
        "Recipes": [{"ItemType": FORMA_BP_REF, "ItemCount": 3}],
        "XPInfo": [{"ItemType": GYRE_ROOT, "XP": 900000}],
        "PendingRecipes": [
            {
                "ItemType": FORMA_BP_REF,
                "CompletionDate": {"$date": {"$numberLong": "1700000000000"}},
                "ItemId": {"$oid": "p1"},
            }
        ],
        "Upgrades": [{"ItemType": IMMORTAL_ONE}],
        "RawUpgrades": [{"ItemType": IMMORTAL_ONE, "ItemCount": 2}],
    }
    for section in FULL_INVENTORY_SECTIONS:
        payload.setdefault(section, [])
    return payload


def encrypt(obj) -> bytes:
    """Encrypt a dict/str exactly like AlecaFrame's lastData.dat (AES-128-CBC, PKCS#7)."""
    text = json.dumps(obj, ensure_ascii=False) if isinstance(obj, (dict, list)) else obj
    data = text.encode("utf-8") if isinstance(text, str) else text
    return AES.new(ALECAFRAME_KEY, AES.MODE_CBC, ALECAFRAME_IV).encrypt(pad(data, 16))


#: Last mtime_ns assigned by :func:`write_dat` per path.  Successive writes are ordered
#: from this counter instead of the filesystem clock, so ``write_dat`` keeps producing a
#: strictly increasing mtime even on filesystems with coarse timestamp granularity or
#: after a raw write (e.g. a corrupt payload) moved the file's mtime backwards.
_LAST_WRITTEN_MTIME_NS: dict[Path, int] = {}


def write_dat(path: Path, obj, *, bump_ns: int = 1_000_000) -> None:
    """Write an encrypted .dat file with a deterministically increasing mtime_ns."""
    path.write_bytes(encrypt(obj))
    stat = path.stat()
    previous_ns = _LAST_WRITTEN_MTIME_NS.get(path, stat.st_mtime_ns)
    mtime_ns = max(stat.st_mtime_ns, previous_ns) + bump_ns
    os.utime(path, ns=(stat.st_atime_ns, mtime_ns))
    _LAST_WRITTEN_MTIME_NS[path] = mtime_ns


def file_signature(path: Path) -> tuple[int, int]:
    """The ``(mtime_ns, size)`` pair the watcher uses to detect file changes."""
    stat = path.stat()
    return (stat.st_mtime_ns, stat.st_size)


def wait_until(predicate, timeout: float = 4.0, interval: float = 0.01) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


# --------------------------------------------------------------------------- crypto / parsing
def test_public_cipher_constants():
    assert ALECAFRAME_KEY == b"LEO-ALEC\tEO-ALEC" and len(ALECAFRAME_KEY) == 16
    assert ALECAFRAME_IV == b"12FGB36-LE3-q=9\x00" and len(ALECAFRAME_IV) == 16
    assert af.KEY == ALECAFRAME_KEY and af.IV == ALECAFRAME_IV
    raw = encrypt({"hello": "мир"})
    assert len(raw) % 16 == 0
    assert decrypt_alecaframe(raw) == json.dumps({"hello": "мир"}, ensure_ascii=False).encode("utf-8")


@pytest.mark.parametrize("bad", [b"", b"12345", b"\x00" * 32, encrypt("not json"), encrypt("[1, 2, 3]"), encrypt('{"InventoryJson": "{bad"}'), encrypt('{"InventoryJson": 5}')])
def test_decrypt_and_parse_reject_bad_data(bad: bytes):
    with pytest.raises(AlecaFrameReadError):
        decrypt_alecaframe(bad) if len(bad) % 16 or not bad else parse_alecaframe_plaintext(decrypt_alecaframe(bad))


def test_parse_plaintext_handles_non_utf8():
    with pytest.raises(AlecaFrameReadError):
        parse_alecaframe_plaintext(b"\xff\xfe\xfa")


def test_read_alecaframe_raw_shape(tmp_path: Path):
    path = tmp_path / "lastData.dat"
    path.write_bytes(encrypt(make_payload()))
    inv = read_alecaframe(path)
    assert inv == make_payload()
    assert inv["MiscItems"][0]["ItemCount"] == 7
    assert "InventoryJson" not in inv


def test_read_alecaframe_envelope_shapes(tmp_path: Path):
    payload = make_payload()
    envelope = {
        "InventoryJson": json.dumps(payload, ensure_ascii=False),
        "MissionRewards": [{"StoreItem": "/Lotus/StoreItems/Types/Recipes/Components/FormaBlueprint", "ItemCount": 1}],
        "InventoryChanges": {"Recipes": [{"ItemType": FORMA_BP_REF, "ItemCount": 1}]},
        "TotalCredits": [100, 200],
        "MissionCredits": [10, 20],
    }
    for shape, obj in (("string", envelope), ("dict", {"InventoryJson": payload}), ("json-bytes", {"InventoryJson": payload})):
        path = tmp_path / f"env-{shape}.dat"
        path.write_bytes(encrypt(obj))
        inv = read_alecaframe(path)
        assert inv == payload, shape
        assert "InventoryJson" not in inv and "MissionRewards" not in inv, shape


def test_read_alecaframe_missing_file(tmp_path: Path):
    missing = tmp_path / "does-not-exist.dat"
    with pytest.raises(FileNotFoundError):
        read_alecaframe(missing)
    assert try_read_alecaframe(missing, retries=1, retry_delay=0) is None


def test_try_read_alecaframe_returns_none_on_failure(tmp_path: Path):
    corrupt = tmp_path / "junk.dat"
    corrupt.write_bytes(b"not encrypted at all")
    assert try_read_alecaframe(corrupt, retries=1, retry_delay=0) is None
    good = tmp_path / "good.dat"
    good.write_bytes(encrypt(make_payload()))
    assert try_read_alecaframe(good, retries=1, retry_delay=0) == make_payload()


def test_read_alecaframe_retries_transient_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "lastData.dat"
    path.write_bytes(encrypt(make_payload()))
    real_decrypt = af.decrypt_alecaframe
    calls = {"n": 0}

    def flaky(raw: bytes) -> bytes:
        calls["n"] += 1
        if calls["n"] <= 2:
            raise AlecaFrameReadError("simulated partial write")
        return real_decrypt(raw)

    monkeypatch.setattr(af, "decrypt_alecaframe", flaky)
    assert read_alecaframe(path, retries=3, retry_delay=0) == make_payload()
    assert calls["n"] == 3

    calls["n"] = 0

    def always_fail(raw: bytes) -> bytes:
        calls["n"] += 1
        raise AlecaFrameReadError("simulated persistent failure")

    monkeypatch.setattr(af, "decrypt_alecaframe", always_fail)
    with pytest.raises(AlecaFrameReadError):
        read_alecaframe(path, retries=2, retry_delay=0)
    assert calls["n"] == 2


# --------------------------------------------------------------------------- watcher: poll_once
def test_watcher_poll_cycle_handles_missing_new_corrupt_and_fixed(tmp_path: Path):
    path = tmp_path / "lastData.dat"
    received: list[dict] = []
    watcher = AlecaFrameWatcher(path, received.append, poll_interval=0.02, retries=1, retry_delay=0)

    assert watcher.poll_once() is False  # missing file: waiting, no error
    assert received == [] and watcher.last_error is None and watcher.delivered == 0

    write_dat(path, make_payload(kuva=7))
    assert watcher.poll_once() is True
    assert received[-1]["MiscItems"][0]["ItemCount"] == 7
    assert watcher.delivered == 1 and watcher.last_error is None
    assert watcher.last_delivered_at is not None

    # unchanged file (same mtime_ns/size) is not delivered again
    assert watcher.poll_once() is False
    assert len(received) == 1 and watcher.delivered == 1

    # changed content -> delivered
    write_dat(path, make_payload(kuva=9))
    assert watcher.poll_once() is True
    assert received[-1]["MiscItems"][0]["ItemCount"] == 9
    assert watcher.delivered == 2

    # corrupt file -> error recorded, nothing delivered; the stored signature is reset
    # so the next poll re-reads the repaired file (see the collision test below)
    path.write_bytes(b"this is not a valid encrypted payload")
    assert watcher.poll_once() is False
    assert watcher.last_error == "AlecaFrameReadError"
    assert watcher.delivered == 2 and len(received) == 2

    # fixed file -> delivered on the next poll
    write_dat(path, make_payload(kuva=11))
    assert watcher.poll_once() is True
    assert received[-1]["MiscItems"][0]["ItemCount"] == 11
    assert watcher.delivered == 3 and watcher.last_error is None

    status = watcher.status()
    assert status["running"] is False
    assert status["file"] == "lastData.dat" and status["exists"] is True
    assert status["delivered"] == 3 and status["last_error"] is None
    assert str(tmp_path) not in json.dumps(status, ensure_ascii=False)


def test_watcher_retries_after_error_even_with_same_signature(tmp_path: Path):
    """CI regression: a repaired file must be retried even when its (mtime_ns, size)
    equals the last successfully delivered signature (fast rewrite / coarse clock)."""
    path = tmp_path / "lastData.dat"
    received: list[int] = []
    watcher = AlecaFrameWatcher(
        path,
        lambda payload: received.append(payload["MiscItems"][0]["ItemCount"]),
        poll_interval=1.0,
        retries=1,
        retry_delay=0,
    )

    write_dat(path, make_payload(kuva=9))
    assert watcher.poll_once() is True
    assert received == [9] and watcher.delivered == 1 and watcher.last_error is None
    delivered_signature = file_signature(path)

    # A corrupt write with a *different* signature, so the poll really tries to read it.
    path.write_bytes(b"this is not a valid encrypted payload")
    corrupt_mtime_ns = delivered_signature[0] + 1_000_000
    os.utime(path, ns=(corrupt_mtime_ns, corrupt_mtime_ns))
    assert file_signature(path) != delivered_signature
    assert watcher.poll_once() is False
    assert watcher.last_error == "AlecaFrameReadError"
    assert received == [9] and watcher.delivered == 1

    # Repaired payload: same byte size as kuva=9 and forced to the very same mtime_ns,
    # i.e. the exact signature that was delivered before the corrupt file appeared.
    repaired_raw = encrypt(make_payload(kuva=11))
    assert len(repaired_raw) == delivered_signature[1]
    path.write_bytes(repaired_raw)
    os.utime(path, ns=(delivered_signature[0], delivered_signature[0]))
    assert file_signature(path) == delivered_signature

    # Signature comparison alone says "unchanged"; retry-after-error must still deliver.
    assert watcher.poll_once() is True
    assert received == [9, 11]
    assert watcher.delivered == 2 and watcher.last_error is None


def test_watcher_on_error_receives_exceptions(tmp_path: Path):
    path = tmp_path / "lastData.dat"
    path.write_bytes(b"garbage")
    errors: list[BaseException] = []
    watcher = AlecaFrameWatcher(
        path, lambda payload: None, poll_interval=0.02, retries=1, retry_delay=0, on_error=errors.append
    )
    assert watcher.poll_once() is False
    assert len(errors) == 1 and isinstance(errors[0], AlecaFrameReadError)
    assert watcher.last_error == "AlecaFrameReadError"


def test_watcher_callback_exception_is_reported_and_does_not_stop_delivery(tmp_path: Path):
    path = tmp_path / "lastData.dat"
    write_dat(path, make_payload(kuva=7))
    received: list[int] = []
    errors: list[BaseException] = []

    def callback(payload: dict) -> None:
        received.append(payload["MiscItems"][0]["ItemCount"])
        if len(received) == 1:
            raise RuntimeError("callback failed")

    watcher = AlecaFrameWatcher(path, callback, poll_interval=0.02, retries=1, retry_delay=0, on_error=errors.append)
    assert watcher.poll_once() is True
    assert received == [7] and watcher.delivered == 1
    assert watcher.last_error == "RuntimeError"
    assert len(errors) == 1 and isinstance(errors[0], RuntimeError)

    write_dat(path, make_payload(kuva=9))
    assert watcher.poll_once() is True
    assert received == [7, 9] and watcher.delivered == 2
    assert watcher.last_error is None


def test_watcher_constructor_validation(tmp_path: Path):
    path = tmp_path / "lastData.dat"
    with pytest.raises(TypeError):
        AlecaFrameWatcher(path, None)
    with pytest.raises(ValueError):
        AlecaFrameWatcher(path, lambda p: None, poll_interval=0)
    watcher = AlecaFrameWatcher(path, lambda p: None)
    assert watcher.path == path and watcher.poll_interval == 1.0
    assert watcher.is_running is False
    assert watcher.status()["exists"] is False
    watcher.stop()  # safe when never started


# --------------------------------------------------------------------------- watcher: thread
def test_watcher_thread_delivers_initial_and_updated_file(tmp_path: Path):
    path = tmp_path / "lastData.dat"
    write_dat(path, make_payload(kuva=7))
    received: list[int] = []
    lock = threading.Lock()

    def callback(payload: dict) -> None:
        with lock:
            received.append(payload["MiscItems"][0]["ItemCount"])

    watcher = AlecaFrameWatcher(path, callback, poll_interval=0.02, retries=2, retry_delay=0.01)
    watcher.start()
    watcher.start()  # idempotent
    assert watcher.is_running is True
    assert wait_until(lambda: len(received) >= 1), "initial file was not delivered"
    assert received[0] == 7

    write_dat(path, make_payload(kuva=13))
    assert wait_until(lambda: len(received) >= 2), "updated file was not delivered"
    with lock:
        assert received[-1] == 13

    watcher.stop()
    assert watcher.is_running is False
    count_after_stop = len(received)
    time.sleep(0.12)
    assert len(received) == count_after_stop
    assert watcher.delivered == 2 and watcher.last_error is None


def test_watcher_waits_for_missing_file_then_delivers(tmp_path: Path):
    path = tmp_path / "lastData.dat"
    received: list[dict] = []
    watcher = AlecaFrameWatcher(path, received.append, poll_interval=0.02, retries=1, retry_delay=0)
    with watcher:
        assert watcher.is_running is True
        time.sleep(0.08)
        assert received == [] and watcher.last_error is None
        write_dat(path, make_payload(kuva=5))
        assert wait_until(lambda: len(received) == 1), "file that appeared later was not delivered"
        assert received[0]["MiscItems"][0]["ItemCount"] == 5
    assert watcher.is_running is False


def test_watcher_survives_callback_error_in_thread(tmp_path: Path):
    path = tmp_path / "lastData.dat"
    write_dat(path, make_payload(kuva=7))
    received: list[int] = []
    errors: list[BaseException] = []

    def callback(payload: dict) -> None:
        received.append(payload["MiscItems"][0]["ItemCount"])
        if len(received) == 1:
            raise ValueError("first callback fails")

    watcher = AlecaFrameWatcher(path, callback, poll_interval=0.02, retries=1, retry_delay=0, on_error=errors.append)
    watcher.start()
    try:
        assert wait_until(lambda: len(received) == 1)
        assert wait_until(lambda: len(errors) == 1) and isinstance(errors[0], ValueError)
        assert watcher.is_running is True  # the thread keeps running
        write_dat(path, make_payload(kuva=8))
        assert wait_until(lambda: len(received) == 2)
        assert received[-1] == 8
        assert watcher.delivered == 2 and watcher.last_error is None
    finally:
        watcher.stop()
    assert watcher.is_running is False


# --------------------------------------------------------------------------- privacy
def test_no_payload_or_path_in_logs(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    path = tmp_path / "lastData.dat"
    payload = make_payload()
    payload["EmailItems"] = [{"Email": "PII_SECRET_EMAIL_MARKER@example.invalid"}]
    payload["LoadoutPresets"] = [{"Name": "PII_SECRET_LOADOUT_MARKER"}]
    payload["LastInventorySync"] = {"$oid": "PII_SECRET_SYNC_MARKER"}
    write_dat(path, payload)
    received: list[dict] = []

    with caplog.at_level(logging.DEBUG, logger="havvframe"):
        assert read_alecaframe(path) == payload
        assert try_read_alecaframe(path, retries=1, retry_delay=0) == payload

        watcher = AlecaFrameWatcher(path, received.append, poll_interval=0.02, retries=1, retry_delay=0)
        assert watcher.poll_once() is True
        errors: list[BaseException] = []
        corrupt = AlecaFrameWatcher(path, received.append, poll_interval=0.02, retries=1, retry_delay=0, on_error=errors.append)
        path.write_bytes(b"corrupt")
        assert corrupt.poll_once() is False
        assert errors and watcher.last_error is None

    log_text = caplog.text
    assert "PII_SECRET_EMAIL_MARKER" not in log_text
    assert "PII_SECRET_LOADOUT_MARKER" not in log_text
    assert "PII_SECRET_SYNC_MARKER" not in log_text
    assert "EmailItems" not in log_text and "LoadoutPresets" not in log_text
    # the Windows user path (contains the user name) is never logged either
    assert str(tmp_path) not in log_text
    assert len(received) == 1


# --------------------------------------------------------------------------- end-to-end
def test_alecaframe_watcher_is_the_primary_inventory_path(tmp_path: Path):
    db = Database(tmp_path / "havvframe.sqlite", catalog_path=CATALOG_PATH)
    try:
        catalog = Catalog(db)
        service = InventoryService(db, catalog)
        assert service.summary()["loaded"] is False
        assert service.marks_for_item("__special_kuva").owned_count == 0

        path = tmp_path / "lastData.dat"
        write_dat(path, make_payload(kuva=7))
        watcher = AlecaFrameWatcher(
            path,
            on_payload=lambda payload: service.apply_raw_payload(payload, "alecaframe"),
            poll_interval=0.02,
            retries=2,
            retry_delay=0.01,
        )
        watcher.start()
        try:
            assert wait_until(lambda: service.summary()["loaded"] is True), "inventory was not applied"
            assert service.marks_for_item("__special_kuva").owned_count == 7
            forma = service.marks_for_item("__special_forma_blueprint")
            # 3 blueprints in Recipes, one of them is being crafted.
            assert forma.owned_count == 2 and forma.in_foundry is True
            gyre = service.marks_for_item("gyre_prime_systems_blueprint")
            assert gyre.mastered is True and gyre.set_complete is True
            assert service.marks_for_item("meso_y2_relic").owned_count == 2
            assert service.marks_for_item("lohk").owned_count == 3

            summary = service.summary()
            assert summary["source"] == "alecaframe"
            assert summary["credits"] == 1000 and summary["platinum"] == 20 and summary["ducats"] == 12
            assert summary["rewards"]["owned"] == 3
            assert summary["rewards"]["in_foundry"] == 1

            # a new mission payload (raw shape) replaces the state through the same path
            write_dat(path, make_payload(kuva=9))
            assert wait_until(lambda: service.marks_for_item("__special_kuva").owned_count == 9)
            assert service.summary()["rewards"]["owned"] == 3
        finally:
            watcher.stop()

        assert watcher.is_running is False
        # the latest snapshot survives a restart: a fresh service loads it from the DB
        fresh = InventoryService(db, catalog)
        loaded = fresh.load_snapshot()
        assert loaded.source == "db" and loaded.stacks[KUVA_REF] == 9
        assert fresh.marks_for_item("__special_kuva").owned_count == 9
    finally:
        db.close()
