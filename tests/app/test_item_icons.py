"""Lazy item icon cache (0.3.1): key parsing, disk cache, background fetch."""
from __future__ import annotations

import io

import pytest

from havvframe.ui.item_icons import ICON_BASE, ItemIconCache, key_for, url_for

H = "c2c011bdb9f6f49d3be586bd04bfb2d4"
THUMB = f"items/images/en/thumbs/creeping_bullseye.{H}.128x128.webp"
ICON = f"items/images/en/creeping_bullseye.{H}.webp"
RELIC_THUMB = "items/images/en/thumbs/axi_a1_relic.a74c0000000000000000000000000000.128x128.png"


def _png_bytes(color=(200, 120, 60)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, format="PNG")
    return buf.getvalue()


def test_key_for_paths():
    assert key_for(THUMB) == f"{H}:thumb"
    assert key_for(ICON) == f"{H}:icon"
    # RU paths are valid as well
    assert key_for(f"items/images/ru/thumbs/x.{H}.128x128.png") == f"{H}:thumb"
    # placeholders / junk / traversal are never fetched
    assert key_for("items/unknown.thumb.png") is None
    assert key_for("items/unknown.png") is None
    assert key_for("") is None and key_for(None) is None and key_for(123) is None
    assert key_for(f"https://evil.example/items/images/en/thumbs/x.{H}.png") is None
    assert key_for(f"../items/images/en/thumbs/x.{H}.png") is None
    assert key_for("items/images/en/thumbs/no_hash_here.png") is None
    assert url_for(THUMB) == ICON_BASE + THUMB
    assert url_for("items/unknown.thumb.png") is None


def test_disk_hit_returns_pixmap_without_fetch(tmp_path, qapp):
    (tmp_path / f"{H}_thumb.png").write_bytes(_png_bytes())
    calls = []
    cache = ItemIconCache(tmp_path, fetch=lambda url: calls.append(url) or b"")
    try:
        pm = cache.request(THUMB)
        assert pm is not None and not pm.isNull()
        assert calls == []
        assert cache.pixmap(f"{H}:thumb") is pm
    finally:
        cache.close()


def test_fetch_saves_to_disk_and_emits_signal(tmp_path, qapp, wait_until):
    got: list[str] = []
    calls: list[str] = []
    data = _png_bytes()

    def fetch(url: str) -> bytes:
        calls.append(url)
        return data

    cache = ItemIconCache(tmp_path, fetch=fetch)
    cache.icon_ready.connect(got.append)
    try:
        assert cache.request(THUMB) is None  # queued -> placeholder for now
        assert wait_until(lambda: got == [f"{H}:thumb"], timeout=5.0)
        assert calls == [ICON_BASE + THUMB]
        pm = cache.pixmap(f"{H}:thumb")
        assert pm is not None and not pm.isNull()
        # saved on disk (thumb kind, png by magic, not by .webp name)
        assert (tmp_path / f"{H}_thumb.png").is_file()
        # second request: no new fetch
        assert cache.request(THUMB) is not None
        assert calls == [ICON_BASE + THUMB]
    finally:
        cache.close()


def test_fetch_failure_is_cached_and_not_retried(tmp_path, qapp):
    calls: list[str] = []

    def fetch(url: str) -> bytes:
        calls.append(url)
        raise RuntimeError("boom")

    cache = ItemIconCache(tmp_path, fetch=fetch)
    try:
        assert cache.request(THUMB) is None
        import time

        t0 = time.monotonic()
        while f"{H}:thumb" not in cache._failed and time.monotonic() - t0 < 5.0:
            qapp.processEvents()
            time.sleep(0.01)
        assert f"{H}:thumb" in cache._failed
        assert cache.request(THUMB) is None
        assert len(calls) == 1
    finally:
        cache.close()


def test_invalid_path_never_calls_fetch(tmp_path, qapp):
    calls: list[str] = []
    cache = ItemIconCache(tmp_path, fetch=lambda url: calls.append(url) or b"")
    try:
        assert cache.request("items/unknown.thumb.png") is None
        assert cache.request("items/images/en/thumbs/nohash.png") is None
        qapp.processEvents()
        assert calls == []
    finally:
        cache.close()


# --------------------------------------------------------------------------- data: icons are exposed
class _Db:
    def __init__(self):
        import sqlite3

        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.executescript(
            """
            create table items(id text, ru_name text, slug text, ducats int, category text,
                               game_ref text, icon text, thumb text, sub_icon text, max_rank int);
            create table inventory_stacks(game_ref text, item_count int, sections text, updated_at int);
            create table inventory_upgrades(game_ref text, source text, item_count int, updated_at int);
            create table inventory_upgrade_levels(game_ref text, source text, level int,
                                                   item_count int, updated_at int);
            create table relics(uid text, name text, base_name text, era text, code text, tier text,
                                vaulted int, market_slug text, rewards_count int);
            create table relic_rewards(relic_uid text, item_id text, game_ref text, rarity text, chance real);
            """
        )

    def query(self, sql, params=()):
        cur = self.con.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]

    def query_one(self, sql, params=()):
        row = self.con.execute(sql, params).fetchone()
        return dict(row) if row else None


def test_inventory_and_relic_data_expose_icon_fields():
    from havvframe.ui.data import apply_owned, inventory_rows, relic_data, relic_prices

    db = _Db()
    db.con.executemany(
        "insert into items(id, ru_name, slug, ducats, category, game_ref, icon, thumb) values(?,?,?,?,?,?,?,?)",
        [
            ("p1", "Бёрстон Прайм: Приёмник", "burston_prime_receiver", 15, "prime_part", "/ref/Burston", f"items/images/en/burston.{H}.webp", THUMB),
            ("m1", "Мод", "some_mod", None, "mod", "/ref/Mod", "", f"items/images/en/thumbs/some_mod.{H}.128x128.png"),
            ("r1", "Axi A1 Relic", "axi_a1_relic", None, "relic", "/ref/relic", "", RELIC_THUMB),
            ("rw1", "Награда", "reward", 45, "prime_part", "/ref/Reward", "", ""),
        ],
    )
    db.con.execute("insert into inventory_stacks values('/ref/Burston', 3, 'MiscItems', 1)")
    db.con.execute("insert into inventory_upgrades values('/ref/Mod', 'Upgrades', 2, 1)")
    db.con.execute(
        "insert into relics values('/uid1', 'Axi A1 Intact', 'Axi A1', 'Axi', 'A1', 'Intact', 0, 'axi_a1_relic', 6)"
    )
    db.con.execute("insert into relic_rewards values('/uid1', 'rw1', '/ref/Reward', 'Rare', 2.0)")

    prime = inventory_rows(db, "prime")
    assert len(prime) == 1 and prime[0]["count"] == 3
    assert prime[0]["thumb"] == THUMB and prime[0]["icon"].endswith(".webp")
    assert prime[0]["sub_icon"] == ""  # 0.4.5: exposed even when the item has no sub-icon
    mods = inventory_rows(db, "mods")
    assert len(mods) == 1 and mods[0]["count"] == 2 and mods[0]["thumb"].endswith("128x128.png")
    assert inventory_rows(db, "items") == []
    assert inventory_rows(db, "arcanes") == []

    relics = relic_data(db)
    assert len(relics) == 1
    r = relics[0]
    assert r["base_name"] == "Axi A1" and r["era"] == "Axi"
    assert r["thumb"] == RELIC_THUMB and r["icon"] == ""
    apply_owned(relics, {"/uid1": 5}, db)
    assert r["owned"] == 5 and r["tiers"] == {"Intact": 5}

    class Q:
        platinum = 7

    pm = relic_prices(r, lambda item_id: Q() if item_id == "rw1" else None)
    assert pm["gold"] == 7.0 and pm["avg"] == 7.0 and pm["have"] == 1


def test_inventory_upgrade_counts_use_sum_and_cover_riven_arcanes():
    """ui-review 0.3.0: SUM(u.item_count) (Upgrades+RawUpgrades), riven in Моды,
    Peculiar mods are mods (not arcanes), upgrades-only items land in «Предметы»."""
    from havvframe.ui.data import inventory_rows

    db = _Db()
    db.con.executemany(
        "insert into items(id, ru_name, slug, ducats, category, game_ref, icon, thumb) values(?,?,?,?,?,?,?,?)",
        [
            ("m2", "Мод Дубль", "dup_mod", None, "mod", "/ref/Dup", "", ""),
            ("rv", "Мод Разлома", "riven_mod", None, "riven", "/ref/Riven", "", ""),
            ("ar", "Мистическая Ярость", "arcane_rage", None, "other",
             "/Lotus/Upgrades/CosmeticEnhancers/Offensive/MeleeDamageOnCrit", "", ""),
            ("pc", "Особый мод", "peculiar", None, "mod",
             "/Lotus/Upgrades/CosmeticEnhancers/Utility/PeculiarMod", "", ""),
            ("aug", "Молекулярное Деление", "molecular", None, "prime_part", "/ref/Aug", "", ""),
        ],
    )
    db.con.executemany(
        "insert into inventory_upgrades values(?,?,?,?)",
        [
            ("/ref/Dup", "Upgrades", 1, 1),
            ("/ref/Dup", "RawUpgrades", 2, 1),
            ("/ref/Riven", "Upgrades", 1, 1),
            ("/Lotus/Upgrades/CosmeticEnhancers/Offensive/MeleeDamageOnCrit", "Upgrades", 3, 1),
            ("/Lotus/Upgrades/CosmeticEnhancers/Utility/PeculiarMod", "Upgrades", 1, 1),
            ("/ref/Aug", "Upgrades", 1, 1),
        ],
    )
    mods = {r["ru_name"]: r["count"] for r in inventory_rows(db, "mods")}
    assert mods == {"Мод Дубль": 3, "Мод Разлома": 1, "Особый мод": 1}
    arcanes = {r["ru_name"]: r["count"] for r in inventory_rows(db, "arcanes")}
    assert arcanes == {"Мистическая Ярость": 3}
    items = {r["ru_name"]: r["count"] for r in inventory_rows(db, "items")}
    assert items == {"Молекулярное Деление": 1}


def test_arcane_rows_carry_rank_and_max_rank():
    """0.3.14: arcane rows expose ranks {level: copies}, rank (max) and catalog max_rank."""
    from havvframe.ui.data import inventory_rows

    db = _Db()
    db.con.executemany(
        "insert into items(id, ru_name, slug, ducats, category, game_ref, icon, thumb, max_rank) "
        "values(?,?,?,?,?,?,?,?,?)",
        [
            ("a1", "Мистический Удар", "arcane_strike", None, "other", "/Lotus/Upgrades/CosmeticEnhancers/Test/Arc1", "", "", 5),
            ("a2", "Мистический Темп", "arcane_tempo", None, "other", "/Lotus/Upgrades/CosmeticEnhancers/Test/Arc2", "", "", 5),
            ("a3", "Вспышка Каскадии", "arcane_cascade", None, "other", "/Lotus/Upgrades/CosmeticEnhancers/Test/Arc3", "", "", 5),
        ],
    )
    db.con.executemany(
        "insert into inventory_upgrades values(?,?,?,?)",
        [
            ("/Lotus/Upgrades/CosmeticEnhancers/Test/Arc1", "Upgrades", 1, 1),
            ("/Lotus/Upgrades/CosmeticEnhancers/Test/Arc1", "RawUpgrades", 4, 1),
            ("/Lotus/Upgrades/CosmeticEnhancers/Test/Arc2", "RawUpgrades", 11, 1),
            ("/Lotus/Upgrades/CosmeticEnhancers/Test/Arc3", "Upgrades", 1, 1),
            ("/Lotus/Upgrades/CosmeticEnhancers/Test/Arc3", "RawUpgrades", 3, 1),
        ],
    )
    db.con.executemany(
        "insert into inventory_upgrade_levels values(?,?,?,?,?)",
        [
            ("/Lotus/Upgrades/CosmeticEnhancers/Test/Arc1", "Upgrades", 5, 1, 1),
            ("/Lotus/Upgrades/CosmeticEnhancers/Test/Arc1", "RawUpgrades", 0, 4, 1),
            ("/Lotus/Upgrades/CosmeticEnhancers/Test/Arc2", "RawUpgrades", 0, 11, 1),
            ("/Lotus/Upgrades/CosmeticEnhancers/Test/Arc3", "Upgrades", 4, 1, 1),
            ("/Lotus/Upgrades/CosmeticEnhancers/Test/Arc3", "RawUpgrades", 0, 3, 1),
        ],
    )
    rows = {r["ru_name"]: r for r in inventory_rows(db, "arcanes")}
    assert rows["Мистический Удар"]["count"] == 5
    assert rows["Мистический Удар"]["ranks"] == {5: 1, 0: 4}
    assert rows["Мистический Удар"]["rank"] == 5
    assert rows["Мистический Удар"]["max_rank"] == 5
    assert rows["Мистический Темп"]["rank"] == 0 and rows["Мистический Темп"]["ranks"] == {0: 11}
    assert rows["Вспышка Каскадии"]["rank"] == 4 and rows["Вспышка Каскадии"]["ranks"] == {4: 1, 0: 3}


def test_arcane_rank_tolerates_db_without_level_table():
    """Old DB without inventory_upgrade_levels: rows still load, ranks empty, rank 0."""
    from havvframe.ui.data import inventory_rows

    db = _Db()
    db.con.execute("drop table inventory_upgrade_levels")
    db.con.execute(
        "insert into items(id, ru_name, slug, ducats, category, game_ref, icon, thumb) "
        "values('a1','Мистический Удар','s',NULL,'other','/Lotus/Upgrades/CosmeticEnhancers/Test/Arc1','','')"
    )
    db.con.execute("insert into inventory_upgrades values('/Lotus/Upgrades/CosmeticEnhancers/Test/Arc1','Upgrades',2,1)")
    rows = inventory_rows(db, "arcanes")
    assert len(rows) == 1 and rows[0]["ranks"] == {} and rows[0]["rank"] == 0


# --------------------------------------------------------------------------- 0.4.5: component sub-icons
SUB = "sub_icons/warframe/prime_helmet_128x128.png"


def test_sub_icon_keys_and_preferred_path():
    from havvframe.ui.item_icons import preferred_path

    k = key_for(SUB)
    assert k is not None and k.endswith(":sub") and k != key_for(THUMB)
    assert key_for("sub_icons/weapon/prime_barrel_128x128.png") not in (None, k)
    assert url_for(SUB) == ICON_BASE + SUB
    # unsafe / unsupported sub-icon paths are rejected like the other paths
    assert key_for("sub_icons/../evil.png") is None
    assert key_for("sub_icons/evil.exe") is None
    assert key_for("sub_icons/x/y/z_128x128.svg") is None

    # component → its part icon (нейрооптика = prime_helmet, система = prime_systems, …)
    assert preferred_path({"thumb": THUMB, "sub_icon": SUB}) == SUB
    assert preferred_path({"thumb": THUMB, "sub_icon": "sub_icons/weapon/prime_barrel_128x128.png"}) == "sub_icons/weapon/prime_barrel_128x128.png"
    # a full blueprint gets the generic blueprint sub-icon as well (not the warframe render
    # and not WFM's "?" placeholder, e.g. Sevagoth Prime Blueprint)
    assert preferred_path({"thumb": THUMB, "sub_icon": "sub_icons/blueprint_128x128.png"}) == "sub_icons/blueprint_128x128.png"
    # no sub-icon → thumb; nothing at all → ''
    assert preferred_path({"thumb": THUMB}) == THUMB
    assert preferred_path({"thumb": "", "sub_icon": ""}) == ""
    assert preferred_path({}) == "" and preferred_path(None) == ""


def test_sub_icon_is_fetched_and_cached(tmp_path, qapp, wait_until):
    import hashlib

    got: list[str] = []
    calls: list[str] = []
    cache = ItemIconCache(tmp_path, fetch=lambda url: calls.append(url) or _png_bytes())
    cache.icon_ready.connect(got.append)
    try:
        key = key_for(SUB)
        assert cache.request(SUB) is None  # queued → placeholder for now
        assert wait_until(lambda: got == [key], timeout=5.0)
        assert calls == [ICON_BASE + SUB]
        pm = cache.pixmap(key)
        assert pm is not None and not pm.isNull()
        # cached on disk under the md5-based name with the `sub` kind
        h = hashlib.md5(SUB.encode("utf-8")).hexdigest()
        assert (tmp_path / f"{h}_sub.png").is_file()
        assert cache.request(SUB) is not None  # second request: memory hit, no fetch
        assert calls == [ICON_BASE + SUB]
    finally:
        cache.close()
