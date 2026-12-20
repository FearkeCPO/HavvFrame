"""Warframe glyph avatar loader (0.3.6): official DE Public Export chain + fallback."""
from __future__ import annotations

import io
import json
import lzma

from havvframe.ui.avatar import (
    BASE,
    GLYPHS_URL,
    INDEX_URL,
    WFCD_CDN,
    AvatarLoader,
    avatar_map,
    decompress_index,
)

UNIQUE = "/Lotus/Types/StoreItems/AvatarImages/Warframes/NokkoBabySecretGlyph"
LOC = "/Lotus/Interface/Icons/Player/NokkoBabySecretGlyph.png!00_abc"
MANIFEST_URL = f"{BASE}/Manifest/ExportManifest.json!00_xyz"


def _png_bytes(color=(200, 120, 60)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (64, 64), color + (255,)).save(buf, format="PNG")
    return buf.getvalue()


def _lzma_index(text: str) -> bytes:
    """Build an index_en.txt.lzma lookalike: 13-byte header + raw LZMA1 stream."""
    raw = lzma.compress(
        text.encode("utf-8"),
        format=lzma.FORMAT_RAW,
        filters=[{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 20, "lc": 3, "lp": 0, "pb": 2}],
    )
    return b"\x00" * 13 + raw


def test_decompress_index_and_avatar_map():
    text = "ExportManifest.json!00_xyz\nOther.txt!aa\n"
    assert decompress_index(_lzma_index(text)) == text
    manifest = {
        "Manifest": [
            {"uniqueName": UNIQUE, "textureLocation": LOC},
            {"uniqueName": "/Lotus/Weapons/Whatever", "textureLocation": "/x.png"},
            {"uniqueName": "/Lotus/Types/StoreItems/AvatarImages/AvatarImageDefault",
             "textureLocation": "/Lotus/Interface/Icons/Player/LotusSymbol.png"},
        ]
    }
    amap = avatar_map(manifest)
    assert amap[UNIQUE] == LOC
    assert "/Lotus/Weapons/Whatever" not in amap
    assert len(amap) == 2
    # list form (already filtered) is accepted too
    assert avatar_map([{"uniqueName": UNIQUE, "textureLocation": LOC}]) == {UNIQUE: LOC}


def test_loader_official_chain_downloads_and_caches(tmp_path, qapp, wait_until):
    png = _png_bytes()
    calls: list[str] = []

    def fetch(url: str) -> bytes:
        calls.append(url)
        if url == INDEX_URL:
            return _lzma_index("ExportManifest.json!00_xyz\nOther.txt!aa\n")
        if url == MANIFEST_URL:
            return json.dumps({"Manifest": [{"uniqueName": UNIQUE, "textureLocation": LOC}]}).encode()
        if url == BASE + LOC:
            return png
        raise RuntimeError("unexpected url " + url)

    loader = AvatarLoader(tmp_path, fetch=fetch)
    got: list[str] = []
    loader.avatar_ready.connect(got.append)
    loader.request(UNIQUE)
    assert wait_until(lambda: bool(got), timeout=5.0)
    path = got[0]
    assert path.endswith("NokkoBabySecretGlyph.png")
    assert (tmp_path / "NokkoBabySecretGlyph.png").read_bytes() == png
    assert (tmp_path / "index.json").is_file()
    assert BASE + LOC in calls and MANIFEST_URL in calls

    # second load (new process): image + fresh map come from the disk cache, no network
    calls2: list[str] = []
    loader2 = AvatarLoader(tmp_path, fetch=lambda u: calls2.append(u) or b"")
    got2: list[str] = []
    loader2.avatar_ready.connect(got2.append)
    loader2.request(UNIQUE)
    assert wait_until(lambda: bool(got2), timeout=5.0)
    assert calls2 == []
    assert got2[0] == path


def test_loader_unknown_avatar_is_silent(tmp_path, qapp):
    import time

    def fetch(url: str) -> bytes:
        if url == INDEX_URL:
            return _lzma_index("ExportManifest.json!00_xyz\n")
        if url == MANIFEST_URL:
            return json.dumps({"Manifest": [{"uniqueName": "/x/AvatarImages/Other", "textureLocation": "/y.png"}]}).encode()
        raise RuntimeError(url)

    loader = AvatarLoader(tmp_path, fetch=fetch)
    got: list[str] = []
    loader.avatar_ready.connect(got.append)
    loader.request("/Lotus/Types/StoreItems/AvatarImages/Nope")
    t0 = time.monotonic()
    while time.monotonic() - t0 < 0.5:
        qapp.processEvents()
        time.sleep(0.01)
    assert got == []


def test_loader_wfcd_fallback(tmp_path, qapp, wait_until):
    png = _png_bytes((20, 200, 120))

    def fetch(url: str) -> bytes:
        if url == INDEX_URL:
            raise RuntimeError("official is down")
        if url == GLYPHS_URL:
            return json.dumps([{"uniqueName": UNIQUE, "imageName": "NokkoBabySecretGlyph"}]).encode()
        if url == WFCD_CDN + "NokkoBabySecretGlyph.png":
            return png
        raise RuntimeError(url)

    loader = AvatarLoader(tmp_path, fetch=fetch)
    got: list[str] = []
    loader.avatar_ready.connect(got.append)
    loader.request(UNIQUE)
    assert wait_until(lambda: bool(got), timeout=5.0)
    assert (tmp_path / "NokkoBabySecretGlyph.png").read_bytes() == png
