"""Shared data contracts for HavvFrame.

These dataclasses are the common language between the core, vision, market, proxy
and UI modules. Do not change field names/types without coordinating with the lead.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


#: 0.8.3: how many rank-0 arcane copies a given rank needs (index = rank).
ARCANE_NEED: tuple[int, ...] = (1, 3, 6, 10, 15, 21)


def arcane_need(rank: int) -> int:
    """Copies of a rank-0 arcane needed for ``rank`` (clamped to the table)."""
    try:
        r = int(rank)
    except (TypeError, ValueError):
        return 1
    if r <= 0:
        return 1
    return ARCANE_NEED[min(r, len(ARCANE_NEED) - 1)]


@dataclass
class PriceQuote:
    """Cheapest *currently available* online sell order on Warframe.Market."""

    item_id: str
    available: bool = False
    platinum: Optional[int] = None        # price of the cheapest online sell order (per trade)
    per_trade: int = 1                    # how many items one trade gives
    unit_price: Optional[float] = None     # platinum per item (platinum / per_trade)
    seller_status: Optional[str] = None    # "ingame" | "online"
    quantity: Optional[int] = None         # stock of that order
    fetched_at: Optional[int] = None       # unix seconds (UTC)
    stale: bool = False
    error: Optional[str] = None
    # --- 0.8.3: arcane rank-aware pricing; defaults for all other items -------
    arcane: bool = False                    # True = rank-aware arcane quote
    max_rank: Optional[int] = None          # max rank from the catalog (None -> 5)
    rank0_unit: Optional[float] = None      # typical unit (per item) price of rank-0 orders
    max_unit: Optional[float] = None        # typical unit price of max-rank orders
    arcane_slices: tuple[int, ...] = ()     # which ?rank= slices were fetched (0 and/or max_rank)

    def _arcane_max(self) -> int:
        try:
            return max(0, int(self.max_rank if self.max_rank is not None else 5))
        except (TypeError, ValueError):
            return 5

    @staticmethod
    def _arcane_rank(rank: Any) -> int:
        try:
            return max(0, int(rank or 0))
        except (TypeError, ValueError):
            return 0

    def arcane_unit(self, rank: int) -> Optional[float]:
        """Price per 1 item for an arcane of ``rank`` (0.8.3); None = no price.

        For non-arcanes returns ``unit_price`` (tolerant to accidental calls).
        Market: max rank <- ``max_unit``, rank 0 <- ``rank0_unit``; other ranks
        are the owner's formula ``rank0_unit * need[rank]``; when the base slice
        is missing, the inverse estimate from the other slice is used.
        """
        if not self.arcane:
            return self.unit_price
        r = self._arcane_rank(rank)
        mr = self._arcane_max()
        r = min(r, mr)
        if r >= mr:
            if self.max_unit and self.max_unit > 0:
                return float(self.max_unit)
            if self.rank0_unit and self.rank0_unit > 0:
                return float(self.rank0_unit) * arcane_need(mr)
            return None
        if self.rank0_unit and self.rank0_unit > 0:
            return float(self.rank0_unit) * arcane_need(r)
        if self.max_unit and self.max_unit > 0:
            return float(self.max_unit) * arcane_need(r) / max(1, arcane_need(mr))
        return None

    def arcane_estimated(self, rank: int) -> bool:
        """True when the rank price is a formula estimate, not a market order.

        Per SPEC §3.2 table: the max rank is market-backed only by ``max_unit``,
        rank 0 only by ``rank0_unit``, and every intermediate rank 1..max-1 is
        always an estimate (``rank0_unit * need[r]`` or the inverse formula).
        """
        if not self.arcane:
            return False
        mr = self._arcane_max()
        r = min(self._arcane_rank(rank), mr)
        if r >= mr:
            return not (self.max_unit and self.max_unit > 0)
        if r == 0:
            return not (self.rank0_unit and self.rank0_unit > 0)
        return True


@dataclass
class ItemMarks:
    """Inventory-derived hints for one reward item (shown in the HUD)."""

    owned: bool = False
    owned_count: int = 0
    owned_label: str = ""                  # e.g. "Уже есть: 2 шт. (чертёж)"
    in_foundry: bool = False
    foundry_label: str = ""                # e.g. "В кузнице"
    set_name: Optional[str] = None
    set_have: int = 0                      # required set parts already present
    set_total: int = 0
    set_complete: bool = False
    set_label: str = ""                    # "Не хватает 2 из 4: ..." / "Сет собран"
    mastered: bool = False
    mastery_label: str = ""                # e.g. "Освоено (30/30)"
    summary_lines: list[str] = field(default_factory=list)  # ready-to-render short lines


@dataclass
class RewardCard:
    """One of the reward columns (0..3, left to right)."""

    index: int
    raw_text: str = ""
    item_id: Optional[str] = None
    slug: Optional[str] = None
    ru_name: str = ""
    status: str = "pending"                # pending | ok | ambiguous | unknown
    score: float = 0.0
    margin: float = 0.0
    quote: Optional[PriceQuote] = None
    marks: Optional[ItemMarks] = None
    is_local_player: bool = False
    candidates: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class PendingOrder:
    """One per-order foundry row (blueprint ref, job/ItemId, informational completion).

    ``job_id`` is the real foundry job/ItemId when the payload carries one; rows
    without an ItemId get a deterministic synthetic id (``row:{blueprint_ref}:N``).
    Duplicate ids are disambiguated with a ``#n`` suffix by the normalizer, so a
    snapshot's per-order rows never collide.  ``item_id_known`` is ``False`` for
    synthetic ids.  ``completion_ms`` is UTC epoch milliseconds (0 = unknown) and is
    informational: readiness is never required to claim a job in LedgerX.
    """

    blueprint_ref: str
    job_id: str
    completion_ms: int = 0
    item_id: str = ""
    item_id_known: bool = True


@dataclass(frozen=True)
class EquipmentInstance:
    """One built equipment instance: game ref, per-ref instance id, section and XP."""

    game_ref: str
    instance_id: str
    section: str = ""
    xp: int = 0


@dataclass
class InventorySnapshot:
    """Normalized inventory state (what the marks computation needs)."""

    last_sync: Optional[str] = None
    source: str = ""                       # "proxy" | "alecaframe" | "db"
    fetched_at: Optional[int] = None       # unix seconds (UTC)
    stacks: dict[str, int] = field(default_factory=dict)       # MiscItems/Recipes/... game_ref -> count
    equipment: dict[str, int] = field(default_factory=dict)    # Suits/LongGuns/... game_ref -> instances
    mastery: dict[str, int] = field(default_factory=dict)      # XPInfo game_ref -> xp
    pending: dict[str, int] = field(default_factory=dict)      # recipe game_ref -> completion_ms
    #: How many foundry rows reserve each recipe ref (PendingRecipes multiplicity).
    #: Empty for old serialized snapshots -> :meth:`pending_count` falls back to 1 per
    #: key of ``pending``.
    pending_counts: dict[str, int] = field(default_factory=dict)
    upgrades: dict[str, int] = field(default_factory=dict)     # Upgrades + RawUpgrades game_ref -> count
    #: Exact upgrade rank distribution: game_ref -> {rank: copies}.  ``upgrades``
    #: stays the aggregate; ``None`` (old snapshots) or a missing ref means the
    #: rank breakdown is unknown and must never be assumed to be rank 0.
    upgrade_levels: dict[str, dict[int, int]] | None = None
    relic_counts: dict[str, int] = field(default_factory=dict)  # relic uid -> count (all tiers)
    credits: Optional[int] = None
    platinum: Optional[int] = None
    ducats: Optional[int] = None
    endo: Optional[int] = None               # AlecaFrame "FusionPoints"
    mastery_xp: Optional[int] = None          # estimated total Mastery points (0.3.6)
    avatar_id: Optional[str] = None          # ActiveAvatarImageType glyph path (0.3.6)
    player_level: Optional[int] = None     # Account mastery rank (AlecaFrame PlayerLevel)
    unmapped: int = 0
    #: True when every inventory section is accounted for, so the snapshot may
    #: replace the stored inventory as a whole.  Raw payloads missing sections are
    #: normalized with ``complete=False``; directly constructed snapshots keep the
    #: historical full-replace default.
    complete: bool = True
    #: 0.9.x: metadata of the live platinum wallet.  ``platinum`` is the anchor plus
    #: pending operations since it; ``platinum_as_of`` is the newest stamp involved,
    #: ``platinum_source`` is snapshot / snapshot+pending / pending, and
    #: ``platinum_confidence`` is exact / derived / unknown.  The other currency
    #: scalars are still the last snapshot only (their time: ``scalars_as_of``).
    platinum_as_of: Optional[int] = None
    platinum_source: str = ""
    platinum_confidence: str = ""
    wallet_conflict: bool = False
    scalars_as_of: Optional[int] = None
    #: Stage 11: per-field provenance of the non-platinum scalars
    #: ``{field: {as_of, source, confidence}}`` (``credits``/``ducats``/``endo``/
    #: ``mastery_xp``/``player_level``).  Present only for known values; the legacy
    #: ``scalars_as_of`` common watermark stays for backward compatibility.
    scalars_v1: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Per-order foundry rows (blueprint ref, job id/ItemId, completion).  ``None``
    #: means a legacy snapshot that carries only the aggregates; an actual tuple
    #: (possibly empty) is authoritative for the per-order job table.
    pending_orders: tuple[PendingOrder, ...] | None = None
    #: Per-instance equipment rows (game ref, instance id, section, XP).  ``None``
    #: means a legacy snapshot that carries only the aggregates; an actual tuple
    #: (possibly empty) is authoritative for the per-instance table.
    equipment_instances: tuple[EquipmentInstance, ...] | None = None

    def is_empty(self) -> bool:
        return not (self.stacks or self.equipment or self.upgrades or self.mastery)

    def pending_count(self, ref: str) -> int:
        """Foundry rows reserving ``ref`` (multiplicity-aware, old snapshots -> 0/1)."""
        if not ref:
            return 0
        if ref in self.pending_counts:
            try:
                return max(0, int(self.pending_counts.get(ref) or 0))
            except (TypeError, ValueError):
                return 0
        return 1 if ref in self.pending else 0

    def available_count(self, ref: str) -> int:
        """Copies of ``ref`` not reserved by the foundry: max(stack - pending, 0).

        ``stacks`` stays the raw AlecaFrame/LedgerX contract (LedgerX diffs it), so
        available quantities are always derived here and never stored in ``stacks``.
        """
        if not ref:
            return 0
        try:
            raw = int(self.stacks.get(ref, 0) or 0)
        except (TypeError, ValueError):
            raw = 0
        return max(0, raw - self.pending_count(ref))
