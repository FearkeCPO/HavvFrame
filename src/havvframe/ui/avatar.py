"""Player avatar (Warframe glyph) loader — 0.3.6.

The game stores the equipped glyph only as an internal path
(``ActiveAvatarImageType`` = ``/Lotus/Types/StoreItems/AvatarImages/...``).
Digital Extremes publishes avatar art via the official **Public Export**:

    index_en.txt.lzma (raw LZMA1) -> "ExportManifest.json!<hash>" -> manifest
    -> uniqueName == ActiveAvatarImageType -> textureLocation
    -> https://content.warframe.com/PublicExport + textureLocation  (PNG)

Everything is cached in ``%LOCALAPPDATA%\\HavvFrame\\avatar\\`` (a compact
uniqueName -> textureLocation map, 24 h TTL, plus the downloaded PNG).
A WFCD fallback (Glyphs.json -> cdn.warframestat.us) is used when the official
export is unreachable.  All failures are silent: the UI keeps the letter avatar.
"""
from __future__ import annotations

import json
import lzma
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, Signal

BASE = "https://content.warframe.com/PublicExport"
INDEX_URL = f"{BASE}/index_en.txt.lzma"
GLYPHS_URL = "https://raw.githubusercontent.com/WFCD/warframe-items/master/data/json/Glyphs.json"
WFCD_CDN = "https://cdn.warframestat.us/img/"
USER_AGENT = "HavvFrame/0.3 (Warframe companion; +https://github.com/havvframe)"
MAP_TTL = 24 * 3600.0
MAX_BYTES = 8_000_000


def decompress_index(raw: bytes) -> str:
    """Decompress ``index_en.txt.lzma``: raw LZMA1, 13-byte header, 1 MiB dict."""
    dec = lzma.LZMADecompressor(
        format=lzma.FORMAT_RAW,
        filters=[{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 20, "lc": 3, "lp": 0, "pb": 2}],
    )
    return dec.decompress(raw[13:]).decode("utf-8", "replace")


def avatar_map(manifest: Any) -> dict[str, str]:
    """uniqueName -> textureLocation (or absolute fallback URL) for avatar entries."""
    rows = manifest.get("Manifest") if isinstance(manifest, dict) else manifest
    out: dict[str, str] = {}
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        un = row.get("uniqueName") or ""
        loc = row.get("textureLocation") or ""
        if un and loc and "/AvatarImages/" in un:
            out[str(un)] = str(loc)
    return out


def _safe_name(unique: str) -> str:
    base = str(unique).rsplit("/", 1)[-1] or "avatar"
    return re.sub(r"[^0-9A-Za-z_.-]+", "_", base)[:80] + ".png"


class AvatarLoader(QObject):
    """Background loader: ``request(uniqueName)`` -> ``avatar_ready(local_png_path)``."""

    avatar_ready = Signal(str)

    def __init__(
        self,
        cache_dir: Any,
        *,
        fetch: Optional[Callable[[str], bytes]] = None,
        now: Optional[Callable[[], float]] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._dir = Path(cache_dir)
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        self._fetch = fetch
        self._now = now or time.time
        self._lock = threading.Lock()
        self._busy = False
        self._session: Any = None

    # ------------------------------------------------------------------ public
    def request(self, unique_name: Any) -> None:
        unique = str(unique_name or "").strip()
        if not unique:
            return
        with self._lock:
            if self._busy:
                return
            self._busy = True
        threading.Thread(
            target=self._work, args=(unique,), name="havvframe-avatar", daemon=True
        ).start()

    # ------------------------------------------------------------------ worker
    def _work(self, unique: str) -> None:
        try:
            path = self._ensure(unique)
            if path is not None:
                self.avatar_ready.emit(str(path))
        except Exception:
            pass
        finally:
            with self._lock:
                self._busy = False

    def _get(self, url: str) -> bytes:
        if self._fetch is not None:
            return self._fetch(url)
        if self._session is None:
            import requests

            self._session = requests.Session()
        resp = self._session.get(url, headers={"User-Agent": USER_AGENT}, timeout=25)
        if int(getattr(resp, "status_code", 0) or 0) != 200:
            raise RuntimeError(f"HTTP {getattr(resp, 'status_code', '?')}")
        data = resp.content or b""
        if not data or len(data) > MAX_BYTES:
            raise RuntimeError("bad payload")
        return data

    def _load_map(self) -> dict[str, str]:
        try:
            raw = json.loads((self._dir / "index.json").read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _map_fresh(self) -> bool:
        try:
            return self._now() - (self._dir / "index.json").stat().st_mtime < MAP_TTL
        except Exception:
            return False

    def _save_map(self, amap: dict[str, str]) -> None:
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            tmp = self._dir / "index.json.tmp"
            tmp.write_text(json.dumps(amap, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._dir / "index.json")
        except Exception:
            pass

    def _refresh_map(self) -> dict[str, str]:
        """Official DE Public Export, then the WFCD glyph list as a fallback."""
        try:
            idx = decompress_index(self._get(INDEX_URL))
            line = next(
                (ln.strip() for ln in idx.splitlines() if ln.strip().startswith("ExportManifest.json!")),
                "",
            )
            if line:
                manifest = json.loads(self._get(f"{BASE}/Manifest/{line}"))
                amap = avatar_map(manifest)
                if amap:
                    self._save_map(amap)
                    return amap
        except Exception:
            pass
        try:
            glyphs = json.loads(self._get(GLYPHS_URL))
            amap: dict[str, str] = {}
            for g in glyphs if isinstance(glyphs, list) else []:
                if not isinstance(g, dict):
                    continue
                un = g.get("uniqueName") or ""
                img = g.get("imageName") or ""
                if un and img and "/AvatarImages/" in un:
                    name = str(img)
                    if not name.lower().endswith((".png", ".jpg", ".webp")):
                        name += ".png"
                    amap[str(un)] = WFCD_CDN + name
            if amap:
                self._save_map(amap)
                return amap
        except Exception:
            pass
        return {}

    def _ensure(self, unique: str) -> Optional[Path]:
        target = self._dir / _safe_name(unique)
        amap = self._load_map()
        if not amap or not self._map_fresh():
            fresh = self._refresh_map()
            if fresh:
                amap = fresh
        if target.is_file() and target.stat().st_size > 0:
            return target
        loc = amap.get(unique)
        if not loc:
            return None
        url = loc if str(loc).startswith("http") else BASE + str(loc)
        data = self._get(url)
        if not data:
            return None
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".png.part")
            tmp.write_bytes(data)
            tmp.replace(target)
        except Exception:
            return None
        return target
