"""Typed, validated configuration.

Every parameter, cost, threshold and risk limit lives in YAML under ``configs/`` and is
validated here at startup. Missing or invalid critical configuration raises ``ConfigError``
and must stop the run (requirements NFR-09). Models are frozen and reject unknown keys so a
typo cannot silently fall back to a default.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

# Spot pairs quoted in USDT. Which ones a run may use is decided by the data/markets configs
# and each strategy's eligibility list, not by this type.
Symbol = Annotated[str, Field(pattern=r"^[A-Z0-9]{2,15}/USDT$")]
# Portfolio pool: any Binance USDT spot base, including non-ASCII names (e.g. a Chinese meme
# coin was in the top 30 by volume in 2025-2026).
PoolSymbol = Annotated[str, Field(pattern=r"^[^/\s]{1,20}/USDT$")]
DecisionTimeframe = Literal["1h", "4h"]
Timeframe = Literal["1h", "4h", "1d"]  # 1d is only used as higher-timeframe context

Fraction = Annotated[float, Field(ge=0.0, le=1.0)]
PositiveFraction = Annotated[float, Field(gt=0.0, le=1.0)]
PositiveInt = Annotated[int, Field(gt=0)]
NonNegativeInt = Annotated[int, Field(ge=0)]
PositiveFloat = Annotated[float, Field(gt=0.0)]


class ConfigError(Exception):
    """Configuration is missing or invalid; the run must stop."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --------------------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------------------


class FetchConfig(_Model):
    page_limit: Annotated[int, Field(gt=0, le=1000)] = 1000
    max_retries: NonNegativeInt = 5
    backoff_base_seconds: PositiveFloat = 1.0
    backoff_max_seconds: PositiveFloat = 30.0
    request_timeout_ms: PositiveInt = 30_000


class QualityConfig(_Model):
    # Maximum share of expected bars that may be missing before a dataset is rejected.
    max_missing_bar_fraction: Fraction = 0.005
    # Missing bars are always reported and excluded (never forward-filled). A gap longer than this
    # many hours of elapsed time additionally splits the series into independent segments, each of
    # which needs a fresh indicator warm-up. Expressed in time (not bars) so the same exchange
    # outage is treated identically on 1h and 4h.
    segment_split_gap_hours: PositiveFloat = 24.0
    # (high - low) / low above this is flagged as a suspicious candle (warning, not an error).
    suspicious_range_fraction: PositiveFloat = 0.25
    # Repairs/interpolation of tradable OHLCV are disabled by default (requirements 5.3).
    allow_repair: Literal[False] = False


class DataConfig(_Model):
    exchange: Literal["binance"]
    symbols: list[Symbol] = Field(min_length=1)
    timeframes: list[Timeframe] = Field(min_length=1)
    history_start_utc: datetime
    data_dir: str = "data"
    fetch: FetchConfig = FetchConfig()
    quality: QualityConfig = QualityConfig()

    @field_validator("history_start_utc")
    @classmethod
    def _must_be_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None or v.utcoffset() is None or v.utcoffset().total_seconds() != 0:
            raise ValueError("history_start_utc must be an explicit UTC timestamp (suffix Z)")
        return v

    @field_validator("symbols", "timeframes")
    @classmethod
    def _unique(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("duplicate entries are not allowed")
        return v


class UniverseConfig(_Model):
    """Predeclared coin-selection rule for expanding beyond BTC/ETH (PROGRESS D-08)."""

    quote: Literal["USDT"] = "USDT"
    rank_window_start_utc: datetime
    rank_window_end_utc: datetime
    listed_on_or_before_utc: datetime
    top_n: PositiveInt
    already_traded: list[str]
    excluded_bases: list[str]
    stable_price_band: tuple[PositiveFloat, PositiveFloat]

    @model_validator(mode="after")
    def _ordered(self) -> UniverseConfig:
        if not self.listed_on_or_before_utc < self.rank_window_start_utc < self.rank_window_end_utc:
            raise ValueError("need listed_on_or_before < rank_window_start < rank_window_end")
        lo, hi = self.stable_price_band
        if not lo < 1.0 < hi:
            raise ValueError("stable_price_band must bracket 1.0")
        return self


class VariantHoldoutGate(_Model):
    min_closed_trades: PositiveInt
    stress_slippage_rate: Annotated[float, Field(ge=0.0, lt=0.05)]
    max_drawdown_pct: PositiveFraction
    max_largest_winner_profit_share: PositiveFraction
    max_block_bootstrap_prob_le_zero: PositiveFraction
    block_bootstrap_samples: PositiveInt
    block_bootstrap_seed: int


class VariantPlanConfig(_Model):
    """Predeclared strategy variants judged on one untouched holdout (PROGRESS D-10)."""

    name: str = Field(min_length=1)
    symbols: list[Symbol] = Field(min_length=1)
    risk_overrides: dict[str, Any] = Field(default_factory=dict)
    variants: dict[str, str] = Field(min_length=1)
    holdout_gate: VariantHoldoutGate


class PullbackValidationGate(_Model):
    min_closed_trades: PositiveInt
    stress_slippage_rate: Annotated[float, Field(ge=0.0, lt=0.05)]
    min_gross_to_cost_ratio: PositiveFloat
    max_block_bootstrap_prob_le_zero: PositiveFraction
    max_drawdown_pct: PositiveFraction
    max_largest_winner_profit_share: PositiveFraction
    net_positive_without_top_n: PositiveInt
    min_positive_walk_forward_fraction: Fraction
    min_usable_walk_forward_windows: PositiveInt
    min_random_entry_percentile: Annotated[float, Field(ge=0.0, le=100.0)]


class PullbackHoldoutGate(_Model):
    min_closed_trades: PositiveInt
    stress_slippage_rate: Annotated[float, Field(ge=0.0, lt=0.05)]
    max_drawdown_pct: PositiveFraction
    max_largest_winner_profit_share: PositiveFraction
    net_positive_without_top_n: PositiveInt
    min_random_entry_percentile: Annotated[float, Field(ge=0.0, le=100.0)]


class PooledGate(_Model):
    max_block_bootstrap_prob_le_zero: PositiveFraction


class CleanHoldoutCheck(_Model):
    symbols: list[Symbol] = Field(min_length=1)
    max_block_bootstrap_prob_le_zero: PositiveFraction
    stress_slippage_rate: Annotated[float, Field(ge=0.0, lt=0.05)]


class RandomEntrySettings(_Model):
    simulations: PositiveInt
    pilot: PositiveInt
    max_iterations: PositiveInt
    tolerance: PositiveFraction


class BlockBootstrapSettings(_Model):
    samples: PositiveInt
    seed: int


class StrategyProtocolConfig(_Model):
    """Per-strategy evaluation protocol (Strategy C, PROGRESS D-11)."""

    strategy: str
    universe: list[Symbol] = Field(min_length=1)
    validation_gate: PullbackValidationGate
    pooled_validation: PooledGate
    clean_holdout: CleanHoldoutCheck
    holdout_gate: PullbackHoldoutGate
    random_entry: RandomEntrySettings
    block_bootstrap: BlockBootstrapSettings

    @model_validator(mode="after")
    def _clean_in_universe(self) -> StrategyProtocolConfig:
        if not set(self.clean_holdout.symbols) <= set(self.universe):
            raise ValueError("clean holdout symbols must be part of the universe")
        return self


# --------------------------------------------------------------------------------------
# Market specifications (exchange precision / minimums)
# --------------------------------------------------------------------------------------


class MarketSpec(_Model):
    """Exchange filters as exact decimals. Quantities are always rounded DOWN to ``qty_step``."""

    tick_size: Decimal = Field(gt=0)
    qty_step: Decimal = Field(gt=0)
    min_qty: Decimal = Field(gt=0)
    max_qty: Decimal = Field(gt=0)
    min_notional: Decimal = Field(ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> MarketSpec:
        if self.min_qty > self.max_qty:
            raise ValueError("min_qty must be <= max_qty")
        return self


class MarketsConfig(_Model):
    source: str = Field(min_length=1)
    fetched_at_utc: datetime
    markets: dict[Symbol, MarketSpec]


# --------------------------------------------------------------------------------------
# Costs
# --------------------------------------------------------------------------------------


class CostsConfig(_Model):
    fee_rate_per_side: Annotated[float, Field(ge=0.0, lt=0.05)]
    # Human-readable label so reports never present the placeholder as the user's real fee.
    fee_assumption: str = Field(min_length=1)
    slippage_rate_per_side: Annotated[float, Field(ge=0.0, lt=0.05)]
    stress_slippage_rates: list[Annotated[float, Field(ge=0.0, lt=0.05)]] = Field(min_length=1)

    @model_validator(mode="after")
    def _stress_is_higher(self) -> CostsConfig:
        if any(r <= self.slippage_rate_per_side for r in self.stress_slippage_rates):
            raise ValueError("stress_slippage_rates must all exceed slippage_rate_per_side")
        return self


# --------------------------------------------------------------------------------------
# Risk
# --------------------------------------------------------------------------------------


class RiskConfig(_Model):
    risk_per_trade_pct: Annotated[float, Field(gt=0.0, le=0.05)]
    max_portfolio_open_risk_pct: Annotated[float, Field(gt=0.0, le=0.2)]
    max_position_notional_pct: PositiveFraction
    max_gross_exposure_pct: PositiveFraction  # <= 1.0: spot, no leverage
    max_drawdown_pct: Annotated[float, Field(gt=0.0, lt=1.0)]
    max_open_positions: PositiveInt
    cooldown_after_stop_bars: NonNegativeInt
    # Optional paper-monitoring guardrails; reset at 00:00 UTC (daily) / Monday 00:00 UTC (weekly).
    max_daily_loss_pct: Annotated[float, Field(gt=0.0, lt=1.0)] | None = None
    max_weekly_loss_pct: Annotated[float, Field(gt=0.0, lt=1.0)] | None = None
    drawdown_high_water_mark: Literal["daily_close_utc"] = "daily_close_utc"
    allow_leverage: Literal[False] = False
    allow_short: Literal[False] = False
    allow_pyramiding: Literal[False] = False

    @model_validator(mode="after")
    def _consistent(self) -> RiskConfig:
        if self.risk_per_trade_pct > self.max_portfolio_open_risk_pct:
            raise ValueError("risk_per_trade_pct cannot exceed max_portfolio_open_risk_pct")
        if self.max_position_notional_pct > self.max_gross_exposure_pct:
            raise ValueError("max_position_notional_pct cannot exceed max_gross_exposure_pct")
        return self


# --------------------------------------------------------------------------------------
# Backtest / execution
# --------------------------------------------------------------------------------------


class ExecutionConfig(_Model):
    entry_fill: Literal["next_valid_bar_open"] = "next_valid_bar_open"
    close_signal_exit_fill: Literal["next_valid_bar_open"] = "next_valid_bar_open"
    stop_gap_policy: Literal["fill_at_open_when_open_beyond_stop"] = (
        "fill_at_open_when_open_beyond_stop"
    )
    ambiguous_intrabar_policy: Literal["stop_first"] = "stop_first"
    # Backtest behaviour when a pending exit meets a missing bar (STRATEGY_SPEC 6.5).
    pending_exit_data_gap: Literal["invalidate_segment"] = "invalidate_segment"
    mark_to_market: Literal["bar_close"] = "bar_close"


class BacktestConfig(_Model):
    initial_equity_usdt: PositiveFloat
    execution: ExecutionConfig = ExecutionConfig()
    reports_dir: str = "reports"


# --------------------------------------------------------------------------------------
# Evaluation (splits, walk-forward, provisional promotion gates)
# --------------------------------------------------------------------------------------


class SplitConfig(_Model):
    development: PositiveFraction
    validation: PositiveFraction
    holdout: PositiveFraction

    @model_validator(mode="after")
    def _sum_to_one(self) -> SplitConfig:
        total = self.development + self.validation + self.holdout
        if abs(total - 1.0) > 1e-9:
            raise ValueError(f"split fractions must sum to 1.0 (got {total})")
        return self


class FrozenSplits(_Model):
    """Fixed split boundaries; once present they override fraction-based splits."""

    start: datetime
    development_end: datetime
    validation_end: datetime
    end: datetime

    @model_validator(mode="after")
    def _ordered(self) -> FrozenSplits:
        if not (self.start < self.development_end < self.validation_end < self.end):
            raise ValueError("split boundaries must be strictly increasing")
        return self


class WalkForwardConfig(_Model):
    window: Literal["rolling", "expanding"] = "rolling"
    train_months: PositiveInt = 24
    test_months: PositiveInt = 3
    step_months: PositiveInt = 3
    # Walk-forward covers development + validation only; the final holdout stays separate.
    include_holdout: Literal[False] = False


class GateConfig(_Model):
    """Provisional screening thresholds (STRATEGY_SPEC 10.7). Not universal statistical laws."""

    provisional: Literal[True] = True
    min_oos_closed_trades: PositiveInt = 30
    require_positive_base_cost_expectancy: bool = True
    min_positive_walk_forward_fraction: Annotated[float, Field(gt=0.0, le=1.0)] = 0.5
    # A walk-forward test window is "usable" when it has at least one closed trade.
    min_usable_walk_forward_windows: PositiveInt = 4
    max_drawdown_pct: Annotated[float, Field(gt=0.0, lt=1.0)] = 0.15
    max_largest_winner_profit_share: Annotated[float, Field(gt=0.0, le=1.0)] = 0.5
    stress_slippage_rate_for_gate: Annotated[float, Field(ge=0.0, lt=0.05)] = 0.001


class EvaluationConfig(_Model):
    splits: SplitConfig
    walk_forward: WalkForwardConfig = WalkForwardConfig()
    gates: GateConfig = GateConfig()


class CostScenarios(_Model):
    base: Annotated[float, Field(ge=0.0, lt=0.05)]
    stress: list[Annotated[float, Field(ge=0.0, lt=0.05)]] = Field(min_length=1)


class HorizonVariant(_Model):
    timeframe: DecisionTimeframe
    parameters: dict[str, float | int]


class RobustnessConfig(_Model):
    """Predeclared, frozen sensitivity matrix (STRATEGY_SPEC 10.6)."""

    cost_scenarios: CostScenarios
    walk_forward_selection_score: Literal["net_pnl"] = "net_pnl"
    variants: dict[str, dict[DecisionTimeframe, list[dict[str, float | int]]]]
    horizon_normalized: dict[str, dict[str, HorizonVariant]] = Field(default_factory=dict)


class HoldoutGateConfig(_Model):
    """Final single-use holdout rules, frozen with the candidates before the holdout is opened."""

    min_holdout_closed_trades: PositiveInt = 10
    require_positive_base_cost_expectancy: bool = True
    require_positive_stress_cost_expectancy: bool = True
    max_drawdown_pct: Annotated[float, Field(gt=0.0, lt=1.0)] = 0.15
    max_largest_winner_profit_share: Annotated[float, Field(gt=0.0, le=1.0)] = 0.5


# --------------------------------------------------------------------------------------
# Paper
# --------------------------------------------------------------------------------------


class PaperStrategy(_Model):
    strategy_path: str
    symbols: list[Symbol] = Field(min_length=1)
    # candidate = passed the frozen protocol; observation = shown for comparison only (REJECTED
    # or never evaluated), never evidence for the strategy (PROGRESS P12.8).
    role: Literal["candidate", "observation"] = "candidate"
    # Short name of this virtual account on the dashboard (defaults to its symbols).
    label: str | None = None
    # This account's own simulation start (UTC). Set it to the time the account is added, so a
    # new account never replays candles that closed before it existed. Null = the global
    # ``paper_start_utc`` (kept for the accounts created before this option existed).
    paper_start_utc: datetime | None = None
    # Shown on the dashboard next to every suggestion: what the evidence for this candidate is.
    evidence_note: str | None = None


class PaperPortfolio(_Model):
    """A daily target-weight portfolio account (PROGRESS D-12, P19.1)."""

    config_path: str
    universe: str = "U2"
    funding_overlay: bool = False
    # coin pool synced and ranked in paper (frozen with the portfolio protocol)
    symbols: list[PoolSymbol] = Field(min_length=1)
    role: Literal["candidate", "observation"] = "observation"
    label: str | None = None
    paper_start_utc: datetime
    evidence_note: str | None = None
    # daily candles kept before the paper start: covers every trailing window (<= 372 days)
    history_days: Annotated[int, Field(ge=400)] = 500


def _require_utc(v: datetime | None) -> datetime | None:
    if v is not None and (v.tzinfo is None or v.utcoffset().total_seconds() != 0):
        raise ValueError("paper_start_utc must be an explicit UTC timestamp (suffix Z)")
    return v


class PaperConfig(_Model):
    mode: Literal["PAPER"] = "PAPER"
    initial_equity_usdt: PositiveFloat
    state_dir: str = "state"
    poll_interval_seconds: PositiveInt = 60
    # Local dashboard (always bound to 127.0.0.1).
    dashboard_port: Annotated[int, Field(ge=1024, le=65535)] = 8765
    # A decision timeframe's latest final candle older than this many bar lengths is stale.
    stale_after_bars: PositiveFloat = 1.5
    # Simulation starts after this time; null = the latest closed candle at the first cycle.
    paper_start_utc: datetime | None = None
    # Frozen candidates only (Phase 8). Each runs in its own isolated virtual account.
    strategies: list[PaperStrategy] = Field(default_factory=list)
    portfolios: list[PaperPortfolio] = Field(default_factory=list)

    @field_validator("paper_start_utc")
    @classmethod
    def _start_utc(cls, v: datetime | None) -> datetime | None:
        return _require_utc(v)

    @model_validator(mode="after")
    def _account_starts_utc(self) -> PaperConfig:
        for ps in [*self.strategies, *self.portfolios]:
            _require_utc(ps.paper_start_utc)
        return self


# --------------------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------------------


class TrendBreakoutParams(_Model):
    ema_fast_period: PositiveInt
    ema_slow_period: PositiveInt
    breakout_lookback: PositiveInt
    exit_channel_lookback: PositiveInt
    atr_period: PositiveInt
    initial_stop_atr_multiple: PositiveFloat
    max_entry_gap_atr: Annotated[float, Field(ge=0.0)]
    cooldown_after_stop_bars: NonNegativeInt

    @model_validator(mode="after")
    def _fast_below_slow(self) -> TrendBreakoutParams:
        if self.ema_fast_period >= self.ema_slow_period:
            raise ValueError("ema_fast_period must be < ema_slow_period")
        return self


class MeanReversionParams(_Model):
    ema_slow_period: PositiveInt
    ema_slope_lookback: PositiveInt
    bb_period: Annotated[int, Field(gt=1)]
    bb_stddev: PositiveFloat
    rsi_period: PositiveInt
    rsi_oversold: Annotated[float, Field(gt=0.0, lt=100.0)]
    rsi_recovery: Annotated[float, Field(gt=0.0, lt=100.0)]
    # Exit B3 level. STRATEGY_SPEC 5.5 fixes it at 55; exposed so it is part of experiment identity.
    rsi_exit_level: Annotated[float, Field(gt=0.0, lt=100.0)] = 55.0
    atr_period: PositiveInt
    initial_stop_atr_multiple: PositiveFloat
    max_holding_bars: PositiveInt
    cooldown_after_stop_bars: NonNegativeInt

    @model_validator(mode="after")
    def _thresholds(self) -> MeanReversionParams:
        if self.rsi_recovery < self.rsi_oversold:
            raise ValueError("rsi_recovery must be >= rsi_oversold")
        return self


class TrendBreakoutMtfParams(TrendBreakoutParams):
    """Strategy A plus a completed higher-timeframe trend filter (STRATEGY_SPEC 9)."""

    htf_timeframe: Literal["4h", "1d"]
    htf_ema_fast_period: PositiveInt
    htf_ema_slow_period: PositiveInt

    @model_validator(mode="after")
    def _htf_fast_below_slow(self) -> TrendBreakoutMtfParams:
        if self.htf_ema_fast_period >= self.htf_ema_slow_period:
            raise ValueError("htf_ema_fast_period must be < htf_ema_slow_period")
        return self


class TrendBreakoutMarketParams(TrendBreakoutParams):
    """Strategy A plus a market-wide regime filter on another symbol at the same timeframe
    (PROGRESS D-10, variant V2): entries only while e.g. BTC itself is in an uptrend."""

    market_symbol: Symbol
    market_ema_fast_period: PositiveInt
    market_ema_slow_period: PositiveInt

    @model_validator(mode="after")
    def _market_fast_below_slow(self) -> TrendBreakoutMarketParams:
        if self.market_ema_fast_period >= self.market_ema_slow_period:
            raise ValueError("market_ema_fast_period must be < market_ema_slow_period")
        return self


class TrendBreakoutChandelierParams(TrendBreakoutParams):
    """Strategy A with exit A2 replaced by a chandelier exit (PROGRESS D-10, variant V3):
    close < max(high over the last ``chandelier_lookback`` bars incl. t) - k * ATR[t]."""

    chandelier_lookback: PositiveInt
    chandelier_atr_multiple: PositiveFloat


class TrendPullbackParams(_Model):
    """Strategy C: buy the first reversal after a short 1h oversold dip inside a completed
    higher-timeframe uptrend (PROGRESS D-11)."""

    htf_timeframe: Literal["4h", "1d"]
    htf_ema_fast_period: PositiveInt
    htf_ema_slow_period: PositiveInt
    rsi_period: PositiveInt
    rsi_oversold: Annotated[float, Field(gt=0.0, lt=100.0)]
    setup_window: PositiveInt
    atr_period: PositiveInt
    max_entry_gap_atr: Annotated[float, Field(ge=0.0)]
    initial_stop_atr_multiple: PositiveFloat
    exit_channel_lookback: PositiveInt
    max_holding_bars: PositiveInt
    cooldown_after_stop_bars: NonNegativeInt

    @model_validator(mode="after")
    def _htf_fast_below_slow(self) -> TrendPullbackParams:
        if self.htf_ema_fast_period >= self.htf_ema_slow_period:
            raise ValueError("htf_ema_fast_period must be < htf_ema_slow_period")
        return self


_PARAM_MODELS: dict[str, type[_Model]] = {
    "trend_breakout": TrendBreakoutParams,
    "trend_breakout_mtf": TrendBreakoutMtfParams,
    "mean_reversion": MeanReversionParams,
    "trend_breakout_mkt": TrendBreakoutMarketParams,
    "trend_breakout_chandelier": TrendBreakoutChandelierParams,
    "trend_pullback": TrendPullbackParams,
}


class StrategyConfig(_Model):
    name: Literal[
        "trend_breakout",
        "trend_breakout_mtf",
        "mean_reversion",
        "trend_breakout_mkt",
        "trend_breakout_chandelier",
        "trend_pullback",
    ]
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    timeframe: DecisionTimeframe
    symbols: list[Symbol] = Field(min_length=1)
    parameters: (
        TrendBreakoutMtfParams
        | TrendBreakoutMarketParams
        | TrendBreakoutChandelierParams
        | TrendBreakoutParams
        | MeanReversionParams
        | TrendPullbackParams
    )

    @model_validator(mode="before")
    @classmethod
    def _parse_params(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("parameters"), dict):
            model = _PARAM_MODELS.get(data.get("name"))
            if model is not None:
                data = {**data, "parameters": model.model_validate(data["parameters"])}
        return data

    @model_validator(mode="after")
    def _params_match_name(self) -> StrategyConfig:
        if type(self.parameters) is not _PARAM_MODELS[self.name]:
            raise ValueError(f"parameters do not match strategy {self.name}")
        htf = getattr(self.parameters, "htf_timeframe", None)
        if htf is not None:
            order = {"1h": 1, "4h": 4, "1d": 24}
            if order[htf] <= order[self.timeframe]:
                raise ValueError("htf_timeframe must be higher than the decision timeframe")
        return self


# --------------------------------------------------------------------------------------
# Systematic daily portfolio (PROGRESS D-12)
# --------------------------------------------------------------------------------------


class PortfolioUniverse(_Model):
    min_history_days: PositiveInt
    adv_window_days: PositiveInt
    min_adv_usdt: Annotated[float, Field(ge=0.0)]
    stable_vol_window_days: PositiveInt
    stable_max_daily_vol: PositiveFloat
    fixed_u1: list[Symbol] = Field(min_length=1)
    top_n: dict[str, PositiveInt]
    gate_universe: str

    @model_validator(mode="after")
    def _gate_known(self) -> PortfolioUniverse:
        if self.gate_universe not in {"U1", *self.top_n}:
            raise ValueError("gate_universe must be U1 or a key of top_n")
        return self


Rebalance = Literal["weekly", "biweekly"]


class PortfolioSignals(_Model):
    s1_lookbacks: list[PositiveInt] = Field(min_length=1)
    s2_window: PositiveInt
    s2_skip_days: NonNegativeInt
    s2_top_fraction: PositiveFraction
    s2_min_holdings: PositiveInt
    vol_window_days: Annotated[int, Field(gt=1)]
    cov_window_days: Annotated[int, Field(gt=1)]
    target_vol: PositiveFloat
    rebalance: Rebalance
    funding_overlay: bool
    funding_window_days: PositiveInt
    funding_lookback_days: PositiveInt
    funding_quantile: PositiveFraction
    funding_min_history_days: PositiveInt
    funding_cut: Fraction


class PortfolioGrid(_Model):
    s1_lookbacks: list[list[PositiveInt]] = Field(min_length=1)
    s2_window: list[PositiveInt] = Field(min_length=1)
    rebalance: list[Rebalance] = Field(min_length=1)
    target_vol: list[PositiveFloat] = Field(min_length=1)


class PortfolioConstraints(_Model):
    max_weight_per_coin: PositiveFraction
    max_gross: Annotated[float, Field(gt=0.0, le=1.0)]  # no leverage
    rebalance_buffer: Fraction
    min_order_usdt: Annotated[float, Field(ge=0.0)]
    breaker_drawdown: Annotated[float, Field(gt=0.0, lt=1.0)]
    initial_equity_usdt: PositiveFloat


class LiquidityCosts(_Model):
    fee_rate: Annotated[float, Field(ge=0.0, lt=0.05)]
    base_slippage: Annotated[float, Field(ge=0.0, lt=0.05)]
    impact_coefficient: Annotated[float, Field(ge=0.0, lt=0.1)]
    max_slippage: Annotated[float, Field(ge=0.0, lt=0.05)]
    stress_multiplier: Annotated[float, Field(ge=1.0)]


class PortfolioGates(_Model):
    min_dsr: Fraction
    min_trials: PositiveInt
    max_pbo: Fraction
    pbo_blocks: Annotated[int, Field(ge=4)]
    max_bootstrap_prob_sharpe_not_better: Fraction
    bootstrap_samples: PositiveInt
    bootstrap_seed: int
    max_dd_ratio_to_equal_weight: PositiveFloat
    max_drawdown: PositiveFraction
    max_cost_share_of_gross: PositiveFraction
    min_random_percentile: Annotated[float, Field(ge=0.0, le=100.0)]
    random_portfolios: PositiveInt
    random_seed_offset: NonNegativeInt
    regime_month_threshold: PositiveFraction
    max_bull_shortfall: Fraction
    max_survivorship_sharpe_gap: PositiveFloat
    min_rebalances: PositiveInt

    @field_validator("pbo_blocks")
    @classmethod
    def _even(cls, v: int) -> int:
        if v % 2:
            raise ValueError("pbo_blocks must be even (CSCV splits blocks in halves)")
        return v


class PortfolioConfig(_Model):
    name: str = Field(min_length=1)
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    universe: PortfolioUniverse
    signals: PortfolioSignals
    grid: PortfolioGrid
    constraints: PortfolioConstraints
    costs: LiquidityCosts
    splits: dict[Literal["development", "validation", "pseudo_oos"], tuple[datetime, datetime]]
    gates: PortfolioGates
    benchmarks: dict[str, float]

    @model_validator(mode="after")
    def _ordered_splits(self) -> PortfolioConfig:
        prev = None
        for k in ("development", "validation", "pseudo_oos"):
            if k not in self.splits:
                raise ValueError(f"missing split {k}")
            a, b = self.splits[k]
            for t in (a, b):
                _require_utc(t)
            if not a < b or (prev is not None and a < prev):
                raise ValueError("splits must be increasing and non-overlapping")
            prev = b
        return self


# --------------------------------------------------------------------------------------
# Loading, hashing and cross-file checks
# --------------------------------------------------------------------------------------

M = TypeVar("M", bound=BaseModel)


def load_yaml(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"config file not found: {p}")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {p}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"config file {p} must contain a mapping at top level")
    return data


def parse_config(data: dict[str, Any], model: type[M], source: str = "<dict>") -> M:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid {model.__name__} in {source}:\n{exc}") from exc


def load_config(path: str | Path, model: type[M]) -> M:
    return parse_config(load_yaml(path), model, source=str(path))


def canonical_json(obj: BaseModel | dict[str, Any]) -> str:
    payload = obj.model_dump(mode="json") if isinstance(obj, BaseModel) else obj
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def config_hash(*objs: BaseModel | dict[str, Any]) -> str:
    """Stable SHA-256 of one or more fully resolved configs (key order independent)."""
    h = hashlib.sha256()
    for obj in objs:
        h.update(canonical_json(obj).encode("ascii"))
        h.update(b"\x1e")
    return h.hexdigest()


def check_strategy_against_risk(strategy: StrategyConfig, risk: RiskConfig) -> None:
    """The risk config owns cooldown; a strategy may not silently disagree (PROGRESS N-04)."""
    if strategy.parameters.cooldown_after_stop_bars != risk.cooldown_after_stop_bars:
        raise ConfigError(
            f"{strategy.name} {strategy.timeframe}: cooldown_after_stop_bars="
            f"{strategy.parameters.cooldown_after_stop_bars} differs from risk config "
            f"({risk.cooldown_after_stop_bars})"
        )
