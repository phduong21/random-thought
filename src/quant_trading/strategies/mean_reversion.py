"""Strategy B — trend-filtered mean reversion, baseline v0.1.0 (STRATEGY_SPEC section 5).

Hypothesis: during a broader uptrend, a sharp pullback that closes back inside the lower
Bollinger band with RSI recovering from below 30 may revert toward the mean. Fails in persistent
sell-offs or regime changes; may generate too few trades.

Entry at completed bar t (exact rules, no relaxation):
  uptrend:    close[t] > EMA_slow[t]  AND  EMA_slow[t] > EMA_slow[t - ema_slope_lookback]
  setup t-1:  RSI[t-1] < rsi_oversold  AND  close[t-1] < lower_band[t-1]
  confirm t:  RSI[t] >= rsi_recovery  AND  close[t] > lower_band[t]  AND  close[t] > open[t]
No next-open gap filter in v0.1. Initial stop: entry_fill - initial_stop_atr_multiple * ATR[t].
Close exits: B2 close >= middle band; B3 RSI >= rsi_exit_level (55);
B4 time stop at the close of holding bar ``max_holding_bars`` (entry bar = 1).
"""

from __future__ import annotations

import math

from quant_trading.config import MeanReversionParams, StrategyConfig
from quant_trading.decision.models import ReasonCode
from quant_trading.strategies.base import EntryEvaluation, ExitEvaluation, Row, Strategy

ENTRY_FEATURES = [
    "ema_slow",
    "ema_slow_lag",
    "rsi",
    "rsi_prev",
    "bb_lower",
    "bb_lower_prev",
    "close_prev",
    "atr",
]


def _finite(*vals: object) -> bool:
    return all(isinstance(v, int | float) and math.isfinite(v) for v in vals)


class MeanReversion(Strategy):
    def __init__(self, config: StrategyConfig) -> None:
        if not isinstance(config.parameters, MeanReversionParams):
            raise TypeError("MeanReversion requires MeanReversionParams")
        super().__init__(config)
        self.p: MeanReversionParams = config.parameters

    @property
    def feature_names(self) -> list[str]:
        return [
            "ema_slow",
            "ema_slow_lag",
            "bb_middle",
            "bb_lower",
            "bb_upper",
            "rsi",
            "atr",
            "rsi_prev",
            "close_prev",
            "bb_lower_prev",
        ]

    def evaluate_entry(self, row: Row) -> EntryEvaluation:
        names = [
            "close_above_ema_slow",
            "ema_slow_rising",
            "prev_rsi_below_oversold",
            "prev_close_below_lower_band",
            "rsi_recovered",
            "close_above_lower_band",
            "close_above_open",
        ]
        if not _finite(row["close"], row["open"], *(row[f] for f in ENTRY_FEATURES)):
            return EntryEvaluation(False, {"features_finite": False, **dict.fromkeys(names)})
        p = self.p
        rules = {
            "features_finite": True,
            "close_above_ema_slow": row["close"] > row["ema_slow"],
            "ema_slow_rising": row["ema_slow"] > row["ema_slow_lag"],
            "prev_rsi_below_oversold": row["rsi_prev"] < p.rsi_oversold,
            "prev_close_below_lower_band": row["close_prev"] < row["bb_lower_prev"],
            "rsi_recovered": row["rsi"] >= p.rsi_recovery,
            "close_above_lower_band": row["close"] > row["bb_lower"],
            "close_above_open": row["close"] > row["open"],
        }
        candidate = all(rules.values())
        reasons = (
            [ReasonCode.UPTREND_REGIME_PASSED, ReasonCode.OVERSOLD_RECOVERY_CONFIRMED]
            if candidate
            else []
        )
        return EntryEvaluation(candidate, rules, reasons)

    def stop_distance(self, signal_row: Row) -> float:
        return self.p.initial_stop_atr_multiple * signal_row["atr"]

    def evaluate_exit(self, row: Row, holding_bars: int) -> ExitEvaluation:
        close, mid, rsi = row["close"], row["bb_middle"], row["rsi"]
        mean_hit = bool(_finite(close, mid) and close >= mid)
        rsi_hit = bool(_finite(rsi) and rsi >= self.p.rsi_exit_level)
        time_hit = holding_bars >= self.p.max_holding_bars
        reasons = []
        if mean_hit:
            reasons.append(ReasonCode.RETURN_TO_MEAN)
        if rsi_hit:
            reasons.append(ReasonCode.RSI_RECOVERY_EXIT)
        if time_hit:
            reasons.append(ReasonCode.MAX_HOLDING_PERIOD)
        rules = {
            "close_at_or_above_middle_band": mean_hit if _finite(close, mid) else None,
            "rsi_at_or_above_exit_level": rsi_hit if _finite(rsi) else None,
            "max_holding_bars_reached": time_hit,
        }
        return ExitEvaluation(bool(reasons), reasons, rules)
