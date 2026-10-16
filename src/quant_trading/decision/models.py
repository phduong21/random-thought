"""Decision vocabulary, position state machine and the persisted decision schema.

STRATEGY_SPEC 7.5 / 8.1-8.3 and requirements 9.5 / 10.4. Internal actions are
``ENTER_LONG / HOLD / EXIT_LONG / NO_TRADE``; user-facing display values are
``BUY / HOLD / EXIT / NO_TRADE``. ``BUY`` never means a fill happened.
"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Action(StrEnum):
    ENTER_LONG = "ENTER_LONG"
    HOLD = "HOLD"
    EXIT_LONG = "EXIT_LONG"
    NO_TRADE = "NO_TRADE"


DISPLAY_ACTION: dict[Action, str] = {
    Action.ENTER_LONG: "BUY",
    Action.HOLD: "HOLD",
    Action.EXIT_LONG: "EXIT",
    Action.NO_TRADE: "NO_TRADE",
}


class ReasonCode(StrEnum):
    # --- STRATEGY_SPEC 7.5 (mandatory) ---
    DATA_NOT_READY = "DATA_NOT_READY"
    DATA_GAP = "DATA_GAP"
    STALE_MARKET_DATA = "STALE_MARKET_DATA"
    INDICATOR_WARMUP = "INDICATOR_WARMUP"
    NO_ENTRY_SETUP = "NO_ENTRY_SETUP"
    POSITION_ALREADY_OPEN = "POSITION_ALREADY_OPEN"
    COOLDOWN_ACTIVE = "COOLDOWN_ACTIVE"
    ENTRY_GAP_TOO_LARGE = "ENTRY_GAP_TOO_LARGE"
    BREAKOUT_FAILED_AT_NEXT_OPEN = "BREAKOUT_FAILED_AT_NEXT_OPEN"
    PULLBACK_TRIGGER_FAILED_AT_NEXT_OPEN = "PULLBACK_TRIGGER_FAILED_AT_NEXT_OPEN"
    INVALID_STOP = "INVALID_STOP"
    INSUFFICIENT_CASH = "INSUFFICIENT_CASH"
    BELOW_MIN_NOTIONAL = "BELOW_MIN_NOTIONAL"
    POSITION_NOTIONAL_LIMIT = "POSITION_NOTIONAL_LIMIT"
    GROSS_EXPOSURE_LIMIT = "GROSS_EXPOSURE_LIMIT"
    OPEN_RISK_LIMIT = "OPEN_RISK_LIMIT"
    MAX_OPEN_POSITIONS = "MAX_OPEN_POSITIONS"
    DRAWDOWN_CIRCUIT_BREAKER = "DRAWDOWN_CIRCUIT_BREAKER"
    INVALID_RISK_CONFIG = "INVALID_RISK_CONFIG"
    DUPLICATE_IDEMPOTENCY_KEY = "DUPLICATE_IDEMPOTENCY_KEY"
    # --- execution / lifecycle ---
    ENTRY_CANCELLED_DATA_GAP = "ENTRY_CANCELLED_DATA_GAP"
    EXIT_DELAYED_DATA_GAP = "EXIT_DELAYED_DATA_GAP"
    ENTRY_PENDING = "ENTRY_PENDING"
    EXIT_PENDING = "EXIT_PENDING"
    POSITION_HELD = "POSITION_HELD"
    ACCOUNTING_RECONCILIATION_FAILED = "ACCOUNTING_RECONCILIATION_FAILED"
    # --- exit reasons ---
    STOP_LOSS = "STOP_LOSS"
    STOP_LOSS_GAP = "STOP_LOSS_GAP"
    DONCHIAN_EXIT = "DONCHIAN_EXIT"
    SLOW_TREND_FAILURE = "SLOW_TREND_FAILURE"
    CHANDELIER_EXIT = "CHANDELIER_EXIT"
    HTF_REGIME_EXIT = "HTF_REGIME_EXIT"
    RETURN_TO_MEAN = "RETURN_TO_MEAN"
    RSI_RECOVERY_EXIT = "RSI_RECOVERY_EXIT"
    MAX_HOLDING_PERIOD = "MAX_HOLDING_PERIOD"
    END_OF_DATA = "END_OF_DATA"
    # --- entry setup reasons ---
    TREND_FILTER_PASSED = "TREND_FILTER_PASSED"
    CLOSE_BREAKOUT_CONFIRMED = "CLOSE_BREAKOUT_CONFIRMED"
    UPTREND_REGIME_PASSED = "UPTREND_REGIME_PASSED"
    OVERSOLD_RECOVERY_CONFIRMED = "OVERSOLD_RECOVERY_CONFIRMED"
    MARKET_REGIME_PASSED = "MARKET_REGIME_PASSED"
    HTF_REGIME_PASSED = "HTF_REGIME_PASSED"
    PULLBACK_SETUP_CONFIRMED = "PULLBACK_SETUP_CONFIRMED"
    REVERSAL_CONFIRMED = "REVERSAL_CONFIRMED"


class PositionState(StrEnum):
    FLAT = "FLAT"
    ENTRY_PENDING = "ENTRY_PENDING"
    OPEN = "OPEN"
    EXIT_PENDING = "EXIT_PENDING"
    COOLDOWN = "COOLDOWN"
    ENTRY_PAUSED = "ENTRY_PAUSED"


ALLOWED_TRANSITIONS: dict[PositionState, frozenset[PositionState]] = {
    PositionState.FLAT: frozenset({PositionState.ENTRY_PENDING, PositionState.ENTRY_PAUSED}),
    PositionState.ENTRY_PENDING: frozenset({PositionState.OPEN, PositionState.FLAT}),
    PositionState.OPEN: frozenset(
        {PositionState.EXIT_PENDING, PositionState.COOLDOWN, PositionState.FLAT}
    ),
    PositionState.EXIT_PENDING: frozenset({PositionState.FLAT}),
    PositionState.COOLDOWN: frozenset({PositionState.FLAT, PositionState.ENTRY_PAUSED}),
    PositionState.ENTRY_PAUSED: frozenset({PositionState.FLAT}),
}


class InvalidTransition(RuntimeError):
    pass


def transition(current: PositionState, new: PositionState) -> PositionState:
    if new not in ALLOWED_TRANSITIONS[current]:
        raise InvalidTransition(f"{current} -> {new} is not allowed")
    return new


def idempotency_key(
    *,
    mode: str,
    account: str,
    symbol: str,
    timeframe: str,
    candle_close_utc: datetime,
    strategy_name: str,
    strategy_version: str,
    config_hash: str,
) -> str:
    """Stable key: one decision per account/symbol/timeframe/candle/strategy/version/config."""
    material = "|".join(
        [
            mode,
            account,
            symbol,
            timeframe,
            candle_close_utc.isoformat(),
            strategy_name,
            strategy_version,
            config_hash,
        ]
    )
    return hashlib.sha256(material.encode()).hexdigest()


def clean_float(v: Any) -> float | None:
    """Convert to float, mapping NaN/inf/None to None (unknown is null, never zero)."""
    if v is None:
        return None
    f = float(v)
    return f if math.isfinite(f) else None


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def _no_nan(self) -> _Strict:
        for name, value in self:
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"{name} must be null, not {value}")
        return self


class StrategyRef(_Strict):
    name: str
    version: str
    config_hash: str


class EntryInfo(_Strict):
    earliest_execution: Literal["NEXT_VALID_BAR_OPEN"] = "NEXT_VALID_BAR_OPEN"
    reference_price: float | None = None
    estimated_fill_price: float | None = None


class SizingInfo(_Strict):
    equity_usdt: float | None = None
    risk_budget_usdt: float | None = None
    estimated_loss_per_unit_usdt: float | None = None
    quantity: float | None = None
    notional_usdt: float | None = None
    estimated_entry_fee_usdt: float | None = None
    estimated_stop_loss_usdt: float | None = None
    binding_constraint: str | None = None


class RiskInfo(_Strict):
    status: Literal["APPROVED", "REJECTED", "NOT_EVALUATED"]
    checks_passed: list[str] = Field(default_factory=list)
    checks_failed: list[str] = Field(default_factory=list)


class DataInfo(_Strict):
    quality_status: Literal["VALID", "GAP_BEFORE_BAR", "WARMUP", "INVALID"]
    last_candle_final: bool


class Decision(_Strict):
    decision_id: str
    idempotency_key: str
    mode: Literal["BACKTEST", "PAPER"]
    account: str
    generated_at_utc: datetime
    signal_candle_close_utc: datetime
    symbol: str
    timeframe: Literal["1h", "4h"]
    strategy: StrategyRef
    action: Action
    execution_status: Literal["PENDING_NEXT_OPEN", "NOT_APPLICABLE", "STOP_TRIGGERED"]
    position_state_before: PositionState
    reason_codes: list[ReasonCode] = Field(min_length=1)
    rule_results: dict[str, bool | None] = Field(default_factory=dict)
    features: dict[str, float | None] = Field(default_factory=dict)
    entry: EntryInfo | None = None
    stop_loss_price: float | None = None
    position_sizing: SizingInfo | None = None
    risk: RiskInfo
    data: DataInfo
    warnings: list[str] = Field(default_factory=list)

    @property
    def display_action(self) -> str:
        return DISPLAY_ACTION[self.action]

    @field_validator("generated_at_utc", "signal_candle_close_utc")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None or v.utcoffset() is None or v.utcoffset().total_seconds() != 0:
            raise ValueError("timestamps must be timezone-aware UTC")
        return v

    @field_validator("features")
    @classmethod
    def _features_finite(cls, v: dict[str, float | None]) -> dict[str, float | None]:
        for k, x in v.items():
            if x is not None and not math.isfinite(x):
                raise ValueError(f"feature {k} must be null, not {x}")
        return v

    @model_validator(mode="after")
    def _consistency(self) -> Decision:
        if self.action == Action.ENTER_LONG:
            if self.risk.status != "APPROVED":
                raise ValueError("ENTER_LONG requires risk.status APPROVED")
            if self.execution_status != "PENDING_NEXT_OPEN":
                raise ValueError("ENTER_LONG is an intent for the next open, not a fill")
            if self.entry is None:
                raise ValueError("ENTER_LONG requires entry info")
        if self.action == Action.EXIT_LONG and self.execution_status == "NOT_APPLICABLE":
            raise ValueError("EXIT_LONG must be pending or a triggered stop")
        if self.action == Action.HOLD and self.position_state_before not in (PositionState.OPEN,):
            raise ValueError("HOLD is only valid for an open position")
        return self

    def to_record(self) -> dict[str, Any]:
        d = self.model_dump(mode="json")
        d["display_action"] = self.display_action
        return d


class OrderEvent(_Strict):
    """Append-only order lifecycle event, linked to the decision that requested it."""

    order_id: str
    decision_id: str | None
    mode: Literal["BACKTEST", "PAPER"]
    account: str
    symbol: str
    timeframe: Literal["1h", "4h"]
    side: Literal["BUY", "SELL"]
    status: Literal["FILLED", "CANCELLED"]
    event_time_utc: datetime
    reason_codes: list[ReasonCode] = Field(min_length=1)
    reference_price: float | None = None
    fill_price: float | None = None
    quantity: float | None = None
    notional_usdt: float | None = None
    fee_usdt: float | None = None
    slippage_usdt: float | None = None
