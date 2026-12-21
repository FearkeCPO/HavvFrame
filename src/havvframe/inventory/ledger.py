"""0.6.0 LedgerX — собственный учёт инвентаря HavvFrame.

Ядро (коллектор) держит:
* **состояние** — последний известный снимок инвентаря (стаки, снаряжение, апгрейды,
  мастерство, кузница) + скалярные поля (кредиты/платина/эндо/MR...);
* **журнал событий** — каждое изменение количества с причиной и источником
  (``reward`` из EE.log, ``snapshot`` — сверка снимка, позже крафт/продажи/трейды);
* **снимки** — отметки, когда и от какого источника пришёл последний полный снимок.

Идея: если AlecaFrame сломается/исчезнет — приложение переключается на LedgerX и
продолжает работать на последнем снимке + событиях из EE.log.  Пока AlecaFrame жива,
LedgerX всё равно собирает данные в фоне (shadow ledger), чтобы переключение было
мгновенным.

Класс работает поверх того же :class:`havvframe.core.db.Database` (отдельные таблицы
``ledger_*``), поэтому ничего не ломает в существующих ``inventory_*`` таблицах.
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable, Mapping, Optional

from ..core.models import InventorySnapshot

__all__ = ["InventoryLedger", "COUNT_SECTIONS", "ALL_SECTIONS", "flatten_snapshot"]

#: Секции-«количества» (участвуют в сверке diff и в статистике).
COUNT_SECTIONS: tuple[str, ...] = ("stack", "equip", "upgrade")
#: Все секции состояния (mastery = XP, pending = completion_ms — тоже значения).
ALL_SECTIONS: tuple[str, ...] = ("stack", "equip", "upgrade", "mastery", "pending")

_SCALARS = ("credits", "platinum", "ducats", "endo", "mastery_xp", "player_level", "avatar_id")


def flatten_snapshot(snapshot: InventorySnapshot) -> dict[str, dict[str, int]]:
    """InventorySnapshot -> {section: {ref: value}} для ledger_state."""
    return {
        "stack": {str(k): int(v) for k, v in (snapshot.stacks or {}).items()},
        "equip": {str(k): int(v) for k, v in (snapshot.equipment or {}).items()},
        "upgrade": {str(k): int(v) for k, v in (snapshot.upgrades or {}).items()},
        "mastery": {str(k): int(v) for k, v in (snapshot.mastery or {}).items()},
        "pending": {str(k): int(v) for k, v in (snapshot.pending or {}).items()},
    }


class InventoryLedger:
    """LedgerX — книга учёта инвентаря (SQLite-таблицы ``ledger_*`` в общей БД)."""

    def __init__(self, db: Any, clock: Optional[Callable[[], float]] = None) -> None:
        self.db = db
        self._clock = clock or time.time
        self._ensure_schema()

    # ------------------------------------------------------------------ schema
    def _ensure_schema(self) -> None:
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS ledger_state ("
            "section TEXT NOT NULL, ref TEXT NOT NULL, qty INTEGER NOT NULL DEFAULT 0, "
            "updated_at REAL, PRIMARY KEY (section, ref))"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS ledger_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, section TEXT, ref TEXT, "
            "delta INTEGER, reason TEXT, source TEXT, detail TEXT, dedupe TEXT)"
        )
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ledger_events_dedupe "
            "ON ledger_events(dedupe) WHERE dedupe IS NOT NULL"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS ledger_meta (key TEXT PRIMARY KEY, value TEXT)"
        )

    # ------------------------------------------------------------------ helpers
    def _meta(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for row in self.db.query("SELECT key, value FROM ledger_meta"):
            try:
                out[str(row["key"])] = json.loads(row["value"])
            except Exception:  # noqa: BLE001
                out[str(row["key"])] = row["value"]
        return out

    def _set_meta(self, **values: Any) -> None:
        for key, value in values.items():
            self.db.execute(
                "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)",
                (str(key), json.dumps(value, ensure_ascii=False)),
            )

    def state(self) -> dict[str, dict[str, int]]:
        """Текущее состояние: {section: {ref: value}}."""
        out: dict[str, dict[str, int]] = {s: {} for s in ALL_SECTIONS}
        for row in self.db.query("SELECT section, ref, qty FROM ledger_state"):
            section = str(row["section"])
            if section not in out:
                out[section] = {}
            out[section][str(row["ref"])] = int(row["qty"] or 0)
        return out

    def _emit(
        self,
        ts: float,
        section: str,
        ref: str,
        delta: int,
        reason: str,
        source: str,
        detail: str = "",
        dedupe: Optional[str] = None,
    ) -> bool:
        if dedupe:
            try:
                if self.db.query_one("SELECT id FROM ledger_events WHERE dedupe = ? LIMIT 1", (dedupe,)):
                    return False
            except Exception:  # noqa: BLE001
                pass
        try:
            self.db.execute(
                "INSERT INTO ledger_events (ts, section, ref, delta, reason, source, detail, dedupe) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (float(ts), section, ref, int(delta), reason, source, detail, dedupe),
            )
        except Exception:  # noqa: BLE001 - unique race / old schema
            return False
        return True

    # ------------------------------------------------------------------ snapshots
    def apply_snapshot(
        self,
        snapshot: InventorySnapshot,
        source: str = "alecaframe",
        ts: Optional[float] = None,
    ) -> dict[str, Any]:
        """Принять полный снимок: заменить состояние, разницу записать в журнал.

        Первый снимок (пустая книга) просто закладывает базу — события не пишутся.
        Последующие: каждый изменившийся счётчик → событие ``snapshot`` (сверка),
        чтобы в «Журнале» было видно, где наш учёт разошёлся с реальностью.
        """
        when = float(self._clock() if ts is None else ts)
        new = flatten_snapshot(snapshot)
        old = self.state()
        first = not any(old.get(s) for s in ALL_SECTIONS)
        changed = 0
        added = 0
        removed = 0
        totals: dict[str, int] = {}
        if not first:
            for section in COUNT_SECTIONS:
                a = old.get(section, {})
                b = new.get(section, {})
                for ref in set(a) | set(b):
                    d = int(b.get(ref, 0)) - int(a.get(ref, 0))
                    if d == 0:
                        continue
                    changed += 1
                    if d > 0:
                        added += d
                    else:
                        removed += -d
                    totals[section] = totals.get(section, 0) + abs(d)
                    self._emit(when, section, ref, d, "snapshot", source, "сверка снимка")
        with self.db.transaction():
            self.db.execute("DELETE FROM ledger_state")
            rows = []
            for section in ALL_SECTIONS:
                for ref, value in new.get(section, {}).items():
                    if value:
                        rows.append((section, ref, int(value), when))
            if rows:
                self.db.executemany(
                    "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    rows,
                )
            meta: dict[str, Any] = {
                "ts": when,
                "source": str(source),
                "last_sync": snapshot.last_sync,
                "fetched_at": snapshot.fetched_at,
                "unmapped": int(getattr(snapshot, "unmapped", 0) or 0),
            }
            for key in _SCALARS:
                meta[key] = getattr(snapshot, key, None)
            self._set_meta(**meta)
        return {
            "first": first,
            "changed": changed,
            "added": added,
            "removed": removed,
            "ts": when,
        }

    # ------------------------------------------------------------------ events
    def add_event(
        self,
        section: str,
        ref: str,
        delta: int,
        reason: str,
        source: str = "ee_log",
        detail: str = "",
        dedupe: Optional[str] = None,
        ts: Optional[float] = None,
    ) -> bool:
        """Применить дельту к состоянию (``+1`` награда и т.п.). True — если применили."""
        if not ref or not delta:
            return False
        when = float(self._clock() if ts is None else ts)
        if dedupe and self.db.query_one(
            "SELECT id FROM ledger_events WHERE dedupe = ? LIMIT 1", (dedupe,)
        ):
            return False
        row = self.db.query_one(
            "SELECT qty FROM ledger_state WHERE section = ? AND ref = ?", (section, ref)
        )
        cur = int(row["qty"]) if row else 0
        new_qty = max(0, cur + int(delta))
        with self.db.transaction():
            if new_qty <= 0:
                self.db.execute(
                    "DELETE FROM ledger_state WHERE section = ? AND ref = ?", (section, ref)
                )
            else:
                self.db.execute(
                    "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (section, ref, new_qty, when),
                )
            self._emit(when, section, ref, delta, reason, source, detail, dedupe)
        return True

    # ------------------------------------------------------------------ reading
    def to_snapshot(self) -> InventorySnapshot:
        """Восстановить :class:`InventorySnapshot` из состояния книги учёта."""
        from .normalizer import is_relic_ref

        st = self.state()
        meta = self._meta()
        stacks = dict(st.get("stack", {}))
        relic = {ref: int(cnt) for ref, cnt in stacks.items() if is_relic_ref(ref)}
        snap = InventorySnapshot()
        snap.source = "ledgerx"
        snap.stacks = stacks
        snap.equipment = dict(st.get("equip", {}))
        snap.upgrades = dict(st.get("upgrade", {}))
        snap.mastery = dict(st.get("mastery", {}))
        snap.pending = dict(st.get("pending", {}))
        snap.relic_counts = relic
        snap.last_sync = meta.get("last_sync")
        try:
            snap.fetched_at = int(meta.get("fetched_at") or meta.get("ts") or 0) or None
        except (TypeError, ValueError):
            snap.fetched_at = None
        for key in ("credits", "platinum", "ducats", "endo", "mastery_xp", "player_level"):
            value = meta.get(key)
            if value is not None:
                try:
                    setattr(snap, key, int(value))
                except (TypeError, ValueError):
                    pass
        if meta.get("avatar_id"):
            snap.avatar_id = str(meta["avatar_id"])
        try:
            snap.unmapped = int(meta.get("unmapped") or 0)
        except (TypeError, ValueError):
            snap.unmapped = 0
        return snap

    def stats(self) -> dict[str, Any]:
        st = self.state()
        items = 0
        total = 0
        for section in COUNT_SECTIONS:
            for qty in st.get(section, {}).values():
                if qty > 0:
                    items += 1
                    total += int(qty)
        try:
            from .normalizer import is_relic_ref

            relics = sum(1 for ref, cnt in st.get("stack", {}).items() if cnt and is_relic_ref(ref))
        except Exception:  # noqa: BLE001
            relics = 0
        meta = self._meta()
        ev = self.db.query_one("SELECT COUNT(*) AS n, MAX(ts) AS last_ts FROM ledger_events") or {}
        return {
            "items": items,
            "total": total,
            "stacks": len(st.get("stack", {})),
            "relics": relics,
            "events": int(ev.get("n") or 0),
            "last_event_ts": ev.get("last_ts"),
            "last_snapshot_ts": meta.get("ts"),
            "last_snapshot_source": meta.get("source"),
            "has_state": bool(items),
        }

    def events(self, limit: int = 20) -> list[dict[str, Any]]:
        try:
            limited = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            limited = 20
        rows = self.db.query(
            "SELECT id, ts, section, ref, delta, reason, source, detail "
            "FROM ledger_events ORDER BY ts DESC, id DESC LIMIT ?",
            (limited,),
        )
        return [dict(r) for r in rows]

    def clear(self) -> None:
        for table in ("ledger_state", "ledger_events", "ledger_meta"):
            try:
                self.db.execute(f"DELETE FROM {table}")
            except Exception:  # noqa: BLE001
                pass
