"""Strategy interface.

A strategy only evaluates rules on one completed bar's feature row and returns *candidate
intents* plus per-rule results. It never sizes, never touches the portfolio, never places
orders and never sees an exchange client; the engine and the independent risk engine do that.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from quant_trading.config import StrategyConfig, config_hash
from quant_trading.decision.models import ReasonCode

Row = Mapping[str, Any]


@dataclass(frozen=True)
class EntryEvaluation:
    candidate: bool
    rule_results: dict[str, bool | None]
    reasons: list[ReasonCode] = field(default_factory=list)


@dataclass(frozen=True)
class OpenCheck:
    ok: bool
    reason: ReasonCode | None = None
    details: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class ExitEvaluation:
    exit: bool
    reasons: list[ReasonCode]
    rule_results: dict[str, bool | None]


class Strategy(ABC):
    def __init__(self, config: StrategyConfig) -> None:
        self.config = config
        self.name = config.name
        self.version = config.version
        self.timeframe = config.timeframe
        self.params = config.parameters
        self.config_hash = config_hash(config)

    @property
    @abstractmethod
    def feature_names(self) -> list[str]:
        """Feature columns this strategy reads (persisted with every decision)."""

    @abstractmethod
    def evaluate_entry(self, row: Row) -> EntryEvaluation:
        """Entry setup at a completed bar. Data readiness, position and cooldown are checked by
        the engine before this is called."""

    def check_entry_at_open(self, signal_row: Row, next_open: float) -> OpenCheck:
        """Re-check an approved entry intent at the next bar's open. Default: always ok."""
        return OpenCheck(True)

    @abstractmethod
    def stop_distance(self, signal_row: Row) -> float:
        """Initial stop distance below the entry fill, from signal-time values only."""

    @abstractmethod
    def evaluate_exit(self, row: Row, holding_bars: int) -> ExitEvaluation:
        """Close-based exit rules for an open position. ``holding_bars`` counts the entry bar
        as 1."""
