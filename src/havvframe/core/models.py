"""Shared data contracts for HavvFrame.

These dataclasses are the common language between the core, vision, market, proxy
and UI modules. Do not change field names/types without coordinating with the lead.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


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
    upgrades: dict[str, int] = field(default_factory=dict)     # Upgrades + RawUpgrades game_ref -> count
    relic_counts: dict[str, int] = field(default_factory=dict)  # relic uid -> count (all tiers)
    credits: Optional[int] = None
    platinum: Optional[int] = None
    ducats: Optional[int] = None
    endo: Optional[int] = None               # AlecaFrame "FusionPoints"
    mastery_xp: Optional[int] = None          # estimated total Mastery points (0.3.6)
    avatar_id: Optional[str] = None          # ActiveAvatarImageType glyph path (0.3.6)
    player_level: Optional[int] = None     # Account mastery rank (AlecaFrame PlayerLevel)
    unmapped: int = 0

    def is_empty(self) -> bool:
        return not (self.stacks or self.equipment or self.upgrades or self.mastery)
