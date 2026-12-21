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
            "delta INTEGER, reason TEXT, source TEXT, detail TEXT, dedupe TEXT, "
            "resolved INTEGER NOT NULL DEFAULT 0)"
        )
        # 0.7.0 миграция: колонка resolved (сверка/ручные правки) для уже созданных таблиц.
        try:
            cols = [str(r["name"]) for r in self.db.query("PRAGMA table_info(ledger_events)")]
            if "resolved" not in cols:
                self.db.execute(
                    "ALTER TABLE ledger_events ADD COLUMN resolved INTEGER NOT NULL DEFAULT 0"
                )
        except Exception:  # noqa: BLE001
            pass
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ledger_events_dedupe "
            "ON ledger_events(dedupe) WHERE dedupe IS NOT NULL"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS ledger_meta (key TEXT PRIMARY KEY, value TEXT)"
        )
        # 0.6.4: платиновые операции (продажи WFM; позже — покупки/трейды) для дневного отчёта.
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS ledger_plat ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, delta INTEGER, category TEXT, "
            "item TEXT, qty INTEGER, unit_price INTEGER, source TEXT, note TEXT)"
        )
        # 0.6.7: история баланса платины (из снимков AlecaFrame) — для сверки «было → стало».
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS ledger_balance ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, balance INTEGER, source TEXT)"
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
        resolved: int = 1,
    ) -> bool:
        if dedupe:
            try:
                if self.db.query_one("SELECT id FROM ledger_events WHERE dedupe = ? LIMIT 1", (dedupe,)):
                    return False
            except Exception:  # noqa: BLE001
                pass
        try:
            self.db.execute(
                "INSERT INTO ledger_events (ts, section, ref, delta, reason, source, detail, dedupe, resolved) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (float(ts), section, ref, int(delta), reason, source, detail, dedupe, int(resolved)),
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
        recipes: Optional[Mapping[str, Any]] = None,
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
            diffs: list[list[Any]] = []
            for section in COUNT_SECTIONS:
                a = old.get(section, {})
                b = new.get(section, {})
                for ref in set(a) | set(b):
                    d = int(b.get(ref, 0)) - int(a.get(ref, 0))
                    if d:
                        diffs.append([section, ref, d])

            # 0.6.3: крафт. Появился рецепт в PendingRecipes → списались чертёж и
            # ингредиенты (craft_start). Исчез рецепт → пришёл результат (craft_claim).
            craft: dict[int, tuple[str, str]] = {}
            old_pending = old.get("pending") or {}
            new_pending = new.get("pending") or {}
            started = [r for r in new_pending if r not in old_pending]
            claimed = [r for r in old_pending if r not in new_pending]
            if recipes:
                from ..core.catalog import normalize_game_ref

                def _norm(value: Any) -> str:
                    try:
                        return normalize_game_ref(value)
                    except Exception:  # noqa: BLE001
                        return str(value or "")

                taken: set[int] = set()
                for r in started:
                    info = recipes.get(r) or recipes.get(_norm(r))
                    if not isinstance(info, Mapping):
                        continue
                    label = str(info.get("result") or r).rsplit("/", 1)[-1]
                    wanted: list[Any] = [r] + list(info.get("ingredients") or [])
                    for need_ref in wanted:
                        nref = _norm(need_ref[0] if isinstance(need_ref, (list, tuple)) else need_ref)
                        for i, (sec, rf, d) in enumerate(diffs):
                            if i in taken or d >= 0:
                                continue
                            if _norm(rf) == nref:
                                taken.add(i)
                                craft[i] = ("craft_start", f"крафт: {label}")
                                break
                for r in claimed:
                    info = recipes.get(r) or recipes.get(_norm(r))
                    if not isinstance(info, Mapping):
                        continue
                    res_ref = _norm(info.get("result") or "")
                    if not res_ref:
                        continue
                    for i, (sec, rf, d) in enumerate(diffs):
                        if i in taken or d <= 0:
                            continue
                        if _norm(rf) == res_ref:
                            taken.add(i)
                            num = int(info.get("num") or 1)
                            craft[i] = ("craft_claim", f"крафт готов: {res_ref.rsplit('/', 1)[-1]} ×{num}")
                            break

                # 0.6.4: крафт без pending — по диффам одного снимка: чертёж и все ингредиенты
                # ушли в минус, а результат пришёл в плюс (успел начать и забрать между снимками).
                negative: dict[str, list[int]] = {}
                positive: dict[str, list[int]] = {}
                for i, (sec, rf, d) in enumerate(diffs):
                    if i in taken:
                        continue
                    (negative if d < 0 else positive).setdefault(_norm(rf), []).append(i)
                for bp, info in recipes.items():
                    if not isinstance(info, Mapping):
                        continue
                    nbp = _norm(bp)
                    if nbp not in negative:
                        continue
                    res_ref = _norm(info.get("result") or "")
                    if not res_ref or res_ref not in positive:
                        continue
                    ing = [
                        _norm(x[0] if isinstance(x, (list, tuple)) else x)
                        for x in (info.get("ingredients") or [])
                    ]
                    if not ing or not all(r in negative for r in ing):
                        continue
                    idxs = [negative[nbp][0]] + [negative[r][0] for r in ing] + [positive[res_ref][0]]
                    if any(i in taken for i in idxs):
                        continue
                    label = res_ref.rsplit("/", 1)[-1]
                    for i in idxs[:-1]:
                        taken.add(i)
                        craft[i] = ("craft_start", f"крафт: {label}")
                    taken.add(idxs[-1])
                    craft[idxs[-1]] = (
                        "craft_claim",
                        f"крафт готов: {label} ×{int(info.get('num') or 1)}",
                    )

            for i, (section, ref, d) in enumerate(diffs):
                changed += 1
                if d > 0:
                    added += d
                else:
                    removed += -d
                totals[section] = totals.get(section, 0) + abs(d)
                if i in craft:
                    reason, detail = craft[i]
                    self._emit(when, section, ref, d, reason, source, detail, resolved=1)
                elif d > 0:
                    # 0.7.1: приход — это почти всегда лут/награда миссии, не «расхождение».
                    # Пишем в журнал как drop и НЕ засоряем «Сверку».
                    self._emit(when, section, ref, d, "drop", source, "приход (лут/награда)", resolved=1)
                else:
                    # 0.7.0: недостача — «необъяснённое» (крафт/продажа/трейд), в «Сверку».
                    self._emit(when, section, ref, d, "snapshot", source, "сверка снимка", resolved=0)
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
            if snapshot.platinum is not None:
                self.db.execute(
                    "INSERT INTO ledger_balance (ts, balance, source) VALUES (?, ?, ?)",
                    (when, int(snapshot.platinum), str(source)),
                )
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
        resolved: int = 1,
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
            self._emit(when, section, ref, delta, reason, source, detail, dedupe, resolved)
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
        try:
            unresolved = int(
                (self.db.query_one("SELECT COUNT(*) AS n FROM ledger_events WHERE resolved = 0") or {}).get("n") or 0
            )
        except Exception:  # noqa: BLE001
            unresolved = 0
        return {
            "items": items,
            "total": total,
            "stacks": len(st.get("stack", {})),
            "relics": relics,
            "events": int(ev.get("n") or 0),
            "unresolved": unresolved,
            "last_event_ts": ev.get("last_ts"),
            "last_snapshot_ts": meta.get("ts"),
            "last_snapshot_source": meta.get("source"),
            "has_state": bool(items),
        }

    def seed_balance_from_meta(self) -> bool:
        """0.6.7: если истории баланса ещё нет — заложить точку из meta (последний снимок)."""
        try:
            if self.db.query_one("SELECT id FROM ledger_balance LIMIT 1"):
                return False
            meta = self._meta()
            plat = meta.get("platinum")
            if plat is None:
                return False
            ts = float(meta.get("ts") or self._clock())
            self.db.execute(
                "INSERT INTO ledger_balance (ts, balance, source) VALUES (?, ?, ?)",
                (ts, int(plat), "meta"),
            )
            return True
        except Exception:  # noqa: BLE001
            return False

    def meta_get(self, key: str, default: Any = None) -> Any:
        try:
            return self._meta().get(str(key), default)
        except Exception:  # noqa: BLE001
            return default

    def meta_set(self, key: str, value: Any) -> None:
        try:
            self._set_meta(**{str(key): value})
        except Exception:  # noqa: BLE001
            pass

    def add_plat(
        self,
        delta: int,
        category: str = "trade",
        item: str = "",
        qty: int = 0,
        unit_price: int = 0,
        source: str = "wfmarket",
        note: str = "",
        ts: Optional[float] = None,
    ) -> int:
        """0.6.4: записать платиновую операцию (доход/расход) для будущего дневного отчёта."""
        when = float(self._clock() if ts is None else ts)
        try:
            d = int(delta)
        except (TypeError, ValueError):
            return 0
        if d == 0:
            return 0
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO ledger_plat (ts, delta, category, item, qty, unit_price, source, note) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (when, d, str(category or "other"), str(item or ""), int(qty or 0),
                 int(unit_price or 0), str(source or ""), str(note or "")),
            )
        try:
            return int((self.db.query_one("SELECT last_insert_rowid() AS id") or {}).get("id") or 0)
        except Exception:  # noqa: BLE001
            return 0

    def plat_tx(self, limit: int = 100) -> list[dict[str, Any]]:
        try:
            lim = max(1, min(1000, int(limit)))
        except (TypeError, ValueError):
            lim = 100
        try:
            rows = self.db.query(
                "SELECT id, ts, delta, category, item, qty, unit_price, source, note "
                "FROM ledger_plat ORDER BY ts DESC, id DESC LIMIT ?",
                (lim,),
            )
            return [dict(r) for r in rows]
        except Exception:  # noqa: BLE001
            return []

    # ------------------------------------------------------------------ 0.6.6/0.6.7: отчётность по платине
    def platinum_report(
        self,
        now: Optional[float] = None,
        *,
        days: int = 14,
    ) -> dict[str, Any]:
        """0.6.6/0.6.7: сводка по платине из ``ledger_plat`` + баланс из ``ledger_balance``.

        День — локальные сутки (00:00 → сейчас), неделя — с понедельника, месяц — с 1-го числа.
        В каждом периоде: earned/spent/net/count/income_count/avg_check/categories/top +
        balance_start/balance_end/balance_delta/unexplained.  Плюс series (по дням), recent,
        stats: avg_check_month, best_sale, best_day, streak, best_streak.
        """
        import datetime as _dt

        ts_now = float(self._clock() if now is None else now)
        loc = time.localtime(ts_now)
        d = _dt.date(loc.tm_year, loc.tm_mon, loc.tm_mday)
        try:
            day_start = time.mktime((d.year, d.month, d.day, 0, 0, 0, 0, 0, -1))
            wk = d - _dt.timedelta(days=d.weekday())
            week_start = time.mktime((wk.year, wk.month, wk.day, 0, 0, 0, 0, 0, -1))
            month_start = time.mktime((loc.tm_year, loc.tm_mon, 1, 0, 0, 0, 0, 0, -1))
        except Exception:  # noqa: BLE001
            day_start = ts_now - (ts_now % 86400)
            week_start = day_start - 6 * 86400
            month_start = day_start

        try:
            rows = self.db.query(
                "SELECT id, ts, delta, category, item, qty, unit_price, source, note "
                "FROM ledger_plat ORDER BY ts DESC, id DESC"
            )
        except Exception:  # noqa: BLE001
            rows = []
        tx = [dict(r) for r in rows]

        try:
            bal_rows = self.db.query("SELECT ts, balance, source FROM ledger_balance ORDER BY ts, id")
        except Exception:  # noqa: BLE001
            bal_rows = []
        balances = [
            {"ts": float(b.get("ts") or 0), "balance": int(b.get("balance") or 0)}
            for b in bal_rows
        ]

        def _bal_at(ts_limit: float) -> Optional[int]:
            last: Optional[int] = None
            for b in balances:
                if b["ts"] <= ts_limit:
                    last = int(b["balance"])
                else:
                    break
            return last

        def _agg(from_ts: float, to_ts: float) -> dict[str, Any]:
            sel = [r for r in tx if from_ts <= float(r.get("ts") or 0) < to_ts]
            earned = sum(int(r["delta"]) for r in sel if int(r.get("delta") or 0) > 0)
            spent = -sum(int(r["delta"]) for r in sel if int(r.get("delta") or 0) < 0)
            income_count = sum(1 for r in sel if int(r.get("delta") or 0) > 0)
            expense_count = sum(1 for r in sel if int(r.get("delta") or 0) < 0)
            cats: dict[str, int] = {}
            exp_cats: dict[str, int] = {}
            items: dict[str, dict[str, Any]] = {}
            for r in sel:
                dlt = int(r.get("delta") or 0)
                cat = str(r.get("category") or "other")
                if dlt < 0:
                    exp_cats[cat] = exp_cats.get(cat, 0) + (-dlt)
                    continue
                if dlt <= 0:
                    continue
                cats[cat] = cats.get(cat, 0) + dlt
                name = str(r.get("item") or "?")
                it = items.setdefault(name, {"name": name, "total": 0, "qty": 0, "count": 0})
                it["total"] += dlt
                it["qty"] += int(r.get("qty") or 0)
                it["count"] += 1
            top = sorted(items.values(), key=lambda x: (-x["total"], x["name"]))[:5]
            b0 = _bal_at(from_ts)
            b1 = _bal_at(ts_now + 1.0)
            partial = False
            b0_ts = from_ts
            if b0 is None and balances:
                # 0.6.7: нет снимка до начала периода — берём самый ранний снимок внутри
                # (баланс «с первого известного снимка», partial=True).
                first = next((b for b in balances if b["ts"] <= ts_now + 1.0), None)
                if first is not None:
                    b0 = int(first["balance"])
                    b0_ts = float(first["ts"])
                    partial = True
            w_earned = 0
            w_spent = 0
            if b0 is None or b1 is None:
                bal_delta = None
                unexplained = None
            else:
                bal_delta = b1 - b0
                # 0.6.10/0.7.0: окно баланса — с первого известного снимка (partial) или с начала
                # периода; «учтено» и «неучтено» считаются по ТОМУ ЖЕ окну (цифры сходятся).
                win_from = b0_ts if partial else from_ts
                win = [r for r in tx if win_from <= float(r.get("ts") or 0) < ts_now + 1.0]
                w_earned = sum(int(r["delta"]) for r in win if int(r.get("delta") or 0) > 0)
                w_spent = -sum(int(r["delta"]) for r in win if int(r.get("delta") or 0) < 0)
                unexplained = bal_delta - (w_earned - w_spent)
            return {
                "from": from_ts,
                "to": to_ts,
                "earned": earned,
                "spent": spent,
                "net": earned - spent,
                "count": len(sel),
                "income_count": income_count,
                "expense_count": expense_count,
                "avg_check": round(earned / income_count, 1) if income_count else 0.0,
                "categories": cats,
                "expense_categories": exp_cats,
                "top": top,
                "balance_start": b0,
                "balance_end": b1,
                "balance_delta": bal_delta,
                "balance_partial": partial,
                "balance_from_ts": (b0_ts if b0 is not None else None),
                "balance_earned": w_earned,
                "balance_spent": w_spent,
                "unexplained": unexplained,
            }

        today = _agg(day_start, ts_now + 1.0)
        week = _agg(week_start, ts_now + 1.0)
        month = _agg(month_start, ts_now + 1.0)
        alltime = _agg(0.0, ts_now + 1.0)
        # 0.6.10: сколько дней периода уже прошло (для «в среднем …/день»).
        today["elapsed_days"] = 1
        week["elapsed_days"] = max(1, d.weekday() + 1)
        month["elapsed_days"] = max(1, d.day)

        # серия по дням (14 дней по умолчанию)
        try:
            nd = max(1, min(90, int(days)))
        except (TypeError, ValueError):
            nd = 14
        series: list[dict[str, Any]] = []
        for i in range(nd - 1, -1, -1):
            dd = d - _dt.timedelta(days=i)
            nxt = dd + _dt.timedelta(days=1)
            start = time.mktime((dd.year, dd.month, dd.day, 0, 0, 0, 0, 0, -1))
            end = time.mktime((nxt.year, nxt.month, nxt.day, 0, 0, 0, 0, 0, -1))
            sel = [r for r in tx if start <= float(r.get("ts") or 0) < end]
            series.append(
                {
                    "day": dd.strftime("%d.%m"),
                    "ts": start,
                    "earned": sum(int(r["delta"]) for r in sel if int(r.get("delta") or 0) > 0),
                    "spent": -sum(int(r["delta"]) for r in sel if int(r.get("delta") or 0) < 0),
                }
            )

        # 0.6.7: рекорды и серии
        by_day: dict[Any, int] = {}
        for r in tx:
            dlt = int(r.get("delta") or 0)
            if dlt <= 0:
                continue
            try:
                dd = _dt.date.fromtimestamp(float(r.get("ts") or 0))
            except Exception:  # noqa: BLE001
                continue
            by_day[dd] = by_day.get(dd, 0) + dlt
        best_day = None
        if by_day:
            bd_date, bd_earned = max(by_day.items(), key=lambda kv: (kv[1], -kv[0].toordinal()))
            best_day = {
                "day": bd_date.strftime("%d.%m"),
                "date": bd_date.strftime("%Y-%m-%d"),
                "earned": int(bd_earned),
            }
        # текущая серия: считаем от сегодня (или вчера, если сегодня ещё не продано)
        streak = 0
        cur = d if by_day.get(d, 0) > 0 else d - _dt.timedelta(days=1)
        while by_day.get(cur, 0) > 0:
            streak += 1
            cur -= _dt.timedelta(days=1)
        best_streak = 0
        run = 0
        prev: Any = None
        for dd in sorted(by_day):
            run = run + 1 if (prev is not None and (dd - prev).days == 1) else 1
            best_streak = max(best_streak, run)
            prev = dd
        best_sale = None
        for r in tx:
            dlt = int(r.get("delta") or 0)
            if dlt > 0 and (best_sale is None or dlt > int(best_sale.get("delta") or 0)):
                best_sale = {
                    "delta": dlt,
                    "item": str(r.get("item") or "?"),
                    "ts": float(r.get("ts") or 0),
                }

        return {
            "ts": ts_now,
            "today": today,
            "week": week,
            "month": month,
            "all_time": alltime,
            "series": series,
            "recent": tx[:20],
            "has_data": bool(tx),
            "balance_now": _bal_at(ts_now + 1.0),
            "stats": {
                "avg_check_month": month["avg_check"],
                "best_sale": best_sale,
                "best_day": best_day,
                "streak": streak,
                "best_streak": best_streak,
            },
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

    # ------------------------------------------------------------------ 0.7.0: сверка / ручные правки
    def unresolved(self, limit: int = 30) -> list[dict[str, Any]]:
        """Расхождения со снимком, которые пользователь ещё не объяснил."""
        try:
            limited = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            limited = 30
        rows = self.db.query(
            "SELECT id, ts, section, ref, delta, reason, source, detail "
            "FROM ledger_events WHERE resolved = 0 ORDER BY ts DESC, id DESC LIMIT ?",
            (limited,),
        )
        return [dict(r) for r in rows]

    def unresolved_count(self) -> int:
        try:
            return int(
                (self.db.query_one("SELECT COUNT(*) AS n FROM ledger_events WHERE resolved = 0") or {}).get("n") or 0
            )
        except Exception:  # noqa: BLE001
            return 0

    def resolve_positive_backlog(self) -> int:
        """0.7.1: старые «плюсы» в очереди сверки → приход (drop), resolved=1."""
        try:
            before = self.unresolved_count()
            if before:
                self.db.execute(
                    "UPDATE ledger_events SET resolved = 1, reason = 'drop', "
                    "detail = 'приход (лут/награда)' "
                    "WHERE resolved = 0 AND delta > 0 AND reason = 'snapshot'"
                )
            return before - self.unresolved_count()
        except Exception:  # noqa: BLE001
            return 0

    def resolve_event(self, event_id: int, reason: str = "", detail: str = "") -> bool:
        """0.7.0: пользователь объяснил расхождение (крафт/продажа/трейд/…) — снять из «Сверки»."""
        try:
            eid = int(event_id)
        except (TypeError, ValueError):
            return False
        row = self.db.query_one("SELECT id, detail FROM ledger_events WHERE id = ?", (eid,))
        if not row:
            return False
        new_reason = str(reason or "").strip() or "other"
        old_detail = str(row.get("detail") or "")
        new_detail = (old_detail + " · подтверждено").strip(" ·")
        if detail:
            new_detail = detail
        self.db.execute(
            "UPDATE ledger_events SET resolved = 1, reason = ?, detail = ? WHERE id = ?",
            (new_reason, new_detail, eid),
        )
        return True

    def consume_deficits(
        self,
        ref: str,
        units: int,
        *,
        reason: str = "sale",
        detail: str = "",
        source: str = "wfmarket",
    ) -> int:
        """0.6.11: объяснить продажу очередью недостач ref (FIFO, старые первыми).

        Списывает до ``units`` штук:
        - недостача ≤ остатка → ``resolve_event`` (полностью объяснена);
        - недостача больше остатка → её ``delta`` уменьшается на остаток (остаётся в «Сверке»),
          а объяснённая часть пишется resolved-событием reason БЕЗ изменения ``ledger_state``
          (снимок уже списал эти штуки).
        Возвращает число объяснённых штук (0..units).
        """
        try:
            left = int(units)
        except (TypeError, ValueError):
            return 0
        if left <= 0 or not ref:
            return 0
        try:
            rows = self.db.query(
                "SELECT id, ts, section, delta FROM ledger_events "
                "WHERE resolved = 0 AND delta < 0 AND ref = ? ORDER BY ts ASC, id ASC",
                (ref,),
            )
        except Exception:  # noqa: BLE001
            return 0
        explained = 0
        when = float(self._clock())
        for row in rows:
            if left <= 0:
                break
            try:
                mag = abs(int(row.get("delta") or 0))
            except (TypeError, ValueError):
                continue
            if mag <= 0:
                continue
            if mag <= left:
                self.resolve_event(int(row["id"]), reason, detail)
                left -= mag
                explained += mag
            else:
                try:
                    self.db.execute(
                        "UPDATE ledger_events SET delta = ? WHERE id = ? AND resolved = 0",
                        (-(mag - left), int(row["id"])),
                    )
                    self._emit(
                        when,
                        str(row.get("section") or "stack"),
                        ref,
                        -left,
                        reason,
                        source,
                        detail,
                        None,
                        1,
                    )
                    explained += left
                except Exception:  # noqa: BLE001
                    pass
                left = 0
        return explained

    def set_qty(self, ref: str, qty: int, section: str = "stack", detail: str = "") -> bool:
        """0.7.0: ручная правка количества (событие manual с дельтой до нужного числа)."""
        if not ref:
            return False
        try:
            want = max(0, int(qty))
        except (TypeError, ValueError):
            return False
        row = self.db.query_one(
            "SELECT qty FROM ledger_state WHERE section = ? AND ref = ?", (section, ref)
        )
        cur = int(row["qty"]) if row else 0
        delta = want - cur
        if delta == 0:
            return True
        return self.add_event(
            section, ref, delta, "manual", "manual", detail or "ручная правка", resolved=1
        )

    def clear(self) -> None:
        for table in ("ledger_state", "ledger_events", "ledger_meta"):
            try:
                self.db.execute(f"DELETE FROM {table}")
            except Exception:  # noqa: BLE001
                pass
