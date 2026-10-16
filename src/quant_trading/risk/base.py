"""Interface between the execution engine and the independent risk engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from quant_trading.decision.models import ReasonCode, SizingInfo


@dataclass(frozen=True)
class OpenPositionRisk:
    symbol: str
    quantity: float
    mark_price: float
    entry_fill_price: float
    stop_price: float


@dataclass(frozen=True)
class EntryContext:
    symbol: str
    time: datetime
    phase: str  # "SIGNAL_CLOSE" (pre-check) | "NEXT_OPEN" (final sizing)
    reference_price: float  # close at signal time; next open at execution
    stop_distance: float  # strategy stop distance (e.g. k * ATR at signal)
    equity: float
    cash: float
    open_positions: tuple[OpenPositionRisk, ...]
    pending_entries: int  # other approved, not yet filled entry intents
    data_valid: bool = True


@dataclass(frozen=True)
class RiskCheck:
    approved: bool
    quantity: float | None
    sizing: SizingInfo
    checks_passed: list[str] = field(default_factory=list)
    checks_failed: list[ReasonCode] = field(default_factory=list)


class RiskManager(Protocol):
    cooldown_after_stop_bars: int

    def evaluate_entry(self, ctx: EntryContext) -> RiskCheck: ...

    def on_bar_close(self, time: datetime, equity: float) -> None: ...

    @property
    def entries_paused(self) -> bool: ...
