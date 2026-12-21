"""Lazy item / relic icon cache for the 0.3.x user UI.

Icons are Warframe's artwork (© Digital Extremes) served by Warframe.Market's
public static assets.  They are **not** bundled with HavvFrame: rows show a
placeholder and the icon is fetched on demand into
``%LOCALAPPDATA%\\HavvFrame\\icons`` (same 3 req/s limiter as price requests).

Public API (GUI thread):
    key_for(path) -> "hash:thumb" | "hash:icon" | "md5:sub" | None
    ItemIconCache.request(thumb_path) -> QPixmap | None   (None = queued / placeholder)
    ItemIconCache.pixmap(key) -> QPixmap | None
    ItemIconCache.icon_ready: Signal(str)  — emitted (GUI thread) when fetched.
"""
from __future__ import annotations

import hashlib
import os
import queue
import re
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QPixmap

ICON_BASE = "https://warframe.market/static/assets/"
ICON_ACCEPT = "image/webp,image/png;q=0.9,*/*;q=0.8"
MAX_BYTES = 600_000
DEFAULT_UA = "HavvFrame/0.3 (Warframe relic reward HUD; +https://github.com/havvframe)"

_PATH_RE = re.compile(r"^items/images/(?:en|ru)/")
_HASH_RE = re.compile(r"\.([0-9a-f]{32})(?:\.\d+x\d+)?\.(?:png|webp|jpe?g)$")
#: 0.4.5: WFM component sub-icons (e.g. sub_icons/warframe/prime_helmet_128x128.png)
_SUB_RE = re.compile(r"^sub_icons/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.(?:png|webp)$")


def key_for(path: Any) -> Optional[str]:
    """Cache key for a Warframe.Market icon/thumb/sub-icon path (``hash:thumb|icon``, ``md5:sub``)."""
    if not path or not isinstance(path, str):
        return None
    p = path.strip().replace("\\", "/")
    if not p or p.startswith("/") or ".." in p.split("/"):
        return None
    if p.startswith("sub_icons/"):
        # 0.4.5: component sub-icon (neuroptics / systems / barrel / ...)
        if not _SUB_RE.match(p):
            return None
        return f"{hashlib.md5(p.encode('utf-8')).hexdigest()}:sub"
    if not _PATH_RE.match(p):
        return None  # items/unknown.png etc. -> placeholder, never fetched
    name = p.rsplit("/", 1)[-1]
    if "unknown" in name.lower():
        return None
    m = _HASH_RE.search(name)
    if not m:
        return None
    kind = "thumb" if "/thumbs/" in p else "icon"
    return f"{m.group(1)}:{kind}"


def url_for(path: str) -> Optional[str]:
    """Absolute URL for a validated relative asset path (None if unsafe)."""
    if key_for(path) is None:
        return None
    return ICON_BASE + path.strip().replace("\\", "/")


def preferred_path(row: Any) -> str:
    """0.4.5: the picture to show for an item row.

    WFM component items carry a ``subIcon``: ``sub_icons/warframe/prime_helmet_128x128.png``
    for «Нейрооптика», ``.../prime_systems_...`` for «Система», ``.../weapon/prime_barrel_...``
    for «Ствол», the generic ``sub_icons/blueprint_128x128.png`` for a full blueprint.  Use
    it instead of ``thumb`` — for prime parts the thumb is the whole warframe/weapon render
    (and for some items, e.g. Sevagoth Prime Blueprint, WFM's "?" placeholder at all).
    Items without a sub-icon (sets, mods, …) fall back to ``thumb`` (``""`` if none).
    """
    if not isinstance(row, Mapping):
        return ""
    sub = str(row.get("sub_icon") or "")
    if sub:
        return sub
    return str(row.get("thumb") or "")


def _ext_of(data: bytes) -> str:
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    return "img"


class ItemIconCache(QObject):
    """Disk + memory cache with one background download worker."""

    icon_ready = Signal(str)          # key (GUI thread)
    _fetched = Signal(str, object)    # (key, bytes) from the worker thread

    def __init__(
        self,
        cache_dir: Any,
        limiter: Any = None,
        *,
        user_agent: str = "",
        fetch: Optional[Callable[[str], bytes]] = None,
        timeout: float = 8.0,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._dir = Path(cache_dir)
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        self._limiter = limiter
        self._user_agent = user_agent or DEFAULT_UA
        self._fetch_override = fetch
        self._timeout = float(timeout)
        self._mem: dict[str, QPixmap] = {}
        self._inflight: set[str] = set()
        self._failed: set[str] = set()
        self._lock = threading.Lock()
        self._queue: "queue.Queue[Optional[tuple[str, str]]]" = queue.Queue()
        self._worker: Optional[threading.Thread] = None
        self._closed = False
        self._session: Any = None
        self._fetched.connect(self._on_fetched)

    # ------------------------------------------------------------------ keys / disk
    def _disk_path(self, key: str) -> Optional[Path]:
        h, _, kind = key.partition(":")
        if not h or kind not in ("thumb", "icon", "sub"):
            return None
        try:
            for p in self._dir.glob(f"{h}_{kind}.*"):
                if p.suffix in (".png", ".webp", ".jpg", ".img"):
                    return p
        except Exception:
            pass
        return None

    def _load_disk(self, key: str) -> Optional[QPixmap]:
        p = self._disk_path(key)
        if p is None:
            return None
        try:
            data = p.read_bytes()
        except Exception:
            return None
        pm = QPixmap()
        if pm.loadFromData(data) and not pm.isNull():
            return pm
        try:
            p.unlink()  # broken file — refetch next time
        except Exception:
            pass
        return None

    def _save_disk(self, key: str, data: bytes) -> None:
        h, _, kind = key.partition(":")
        if not h or kind not in ("thumb", "icon", "sub"):
            return
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            target = self._dir / f"{h}_{kind}.{_ext_of(data)}"
            tmp = target.with_suffix(target.suffix + ".part")
            tmp.write_bytes(data)
            os.replace(tmp, target)
        except Exception:
            pass

    # ------------------------------------------------------------------ GUI API
    def pixmap(self, key: str) -> Optional[QPixmap]:
        return self._mem.get(key)

    def request(self, path: Any) -> Optional[QPixmap]:
        """Pixmap if already in memory/disk, else queue a background download."""
        key = key_for(path)
        if key is None:
            return None
        pm = self._mem.get(key)
        if pm is not None:
            return pm
        pm = self._load_disk(key)
        if pm is not None:
            self._mem[key] = pm
            return pm
        if self._closed or key in self._failed:
            return None
        url = url_for(str(path))
        if url is None:
            return None
        with self._lock:
            if key in self._inflight:
                return None
            self._inflight.add(key)
            self._queue.put((key, url))
        self._ensure_worker()
        return None

    def forget_memory(self) -> None:
        self._mem.clear()

    # ------------------------------------------------------------------ worker
    def _ensure_worker(self) -> None:
        with self._lock:
            if self._closed:
                return
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._worker_loop, name="havvframe-icons", daemon=True
                )
                self._worker.start()

    def _worker_loop(self) -> None:
        while True:
            task = self._queue.get()
            try:
                if task is None:
                    return
                key, url = task
                try:
                    if self._limiter is not None:
                        try:
                            self._limiter.acquire()
                        except Exception:
                            pass
                    data = self._download(url)
                    if data:
                        self._save_disk(key, data)
                        self._fetched.emit(key, data)
                    else:
                        self._failed.add(key)
                except Exception:
                    self._failed.add(key)
                finally:
                    with self._lock:
                        self._inflight.discard(key)
            finally:
                self._queue.task_done()

    def _download(self, url: str) -> bytes:
        if self._fetch_override is not None:
            return self._fetch_override(url)
        if self._session is None:
            import requests

            self._session = requests.Session()
        resp = self._session.get(
            url,
            headers={"User-Agent": self._user_agent, "Accept": ICON_ACCEPT},
            timeout=self._timeout,
        )
        status = int(getattr(resp, "status_code", 0) or 0)
        if status != 200:
            raise RuntimeError(f"HTTP {status}")
        data = resp.content or b""
        if not data or len(data) > MAX_BYTES:
            raise RuntimeError("bad icon payload")
        if not (data[:4] == b"RIFF" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff"):
            raise RuntimeError("not an image")
        return data

    def _on_fetched(self, key: str, data: Any) -> None:
        """GUI thread: decode bytes -> QPixmap, cache and notify pages."""
        try:
            pm = QPixmap()
            if pm.loadFromData(bytes(data)) and not pm.isNull():
                self._mem[key] = pm
                self.icon_ready.emit(key)
        except Exception:
            self._failed.add(key)

    def close(self) -> None:
        self._closed = True
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        w = self._worker
        if w is not None:
            try:
                w.join(timeout=1.5)
            except Exception:
                pass
        self._mem.clear()
        try:
            if self._session is not None:
                self._session.close()
        except Exception:
            pass
