"""Strategy C — trend pullback on 1h, baseline v0.1.0 (PROGRESS D-11).

Hypothesis: inside a completed higher-timeframe (4h) uptrend, short 1h sell-offs are mostly
noise; buying the first reversal after a short-term oversold reading enters at a better price
than a breakout, more often, and lets the winner run with a trailing exit. Fails when the trend
breaks or crashes, in a sideways 4h market, or when the average win is too small for costs.

Entry at completed bar t (engine already checked: no position, data ready, not after a gap,
no cooldown, idempotency):
  regime   htf_close > htf_EMA_slow  AND  htf_EMA_fast > htf_EMA_slow  (latest closed 4h bar)
  setup    min(RSI[t-setup_window .. t-1]) <= rsi_oversold
  reversal close[t] > high[t-1]  AND  close[t] > open[t]
Next-open checks: cancel if open > close[t] + max_entry_gap_atr * ATR[t] (gap) or
open <= low[t] (the reversal already failed). Initial stop: fill - k * ATR[t].
Close exits: C2 close < prior_low(exit_channel_lookback); C3 htf_close < htf_EMA_slow;
C4 time stop at holding bar ``max_holding_bars`` (entry bar = 1). Stop C1 is the engine's.
"""

from __future__ import annotations

import math

from quant_trading.config import StrategyConfig, TrendPullbackParams
from quant_trading.decision.models import ReasonCode
from quant_trading.strategies.base import (
    EntryEvaluation,
    ExitEvaluation,
    OpenCheck,
    Row,
    Strategy,
)

ENTRY_FEATURES = ["atr", "rsi_min_setup", "high_prev", "htf_close", "htf_ema_fast", "htf_ema_slow"]
RULES = [
    "htf_close_above_ema_slow",
    "htf_ema_fast_above_ema_slow",
    "oversold_setup",
    "close_above_prev_high",
    "close_above_open",
]


def _finite(*vals: object) -> bool:
    return all(isinstance(v, int | float) and math.isfinite(v) for v in vals)


class TrendPullback(Strategy):
    def __init__(self, config: StrategyConfig) -> None:
        if not isinstance(config.parameters, TrendPullbackParams):
            raise TypeError("TrendPullback requires TrendPullbackParams")
        super().__init__(config)
        self.p: TrendPullbackParams = config.parameters

    @property
    def feature_names(self) -> list[str]:
        return [
            "atr",
            "rsi",
            "rsi_min_setup",
            "high_prev",
            "exit_channel_low",
            "htf_close",
            "htf_ema_fast",
            "htf_ema_slow",
        ]

    def regime(self, row: Row) -> dict[str, bool | None]:
        hc, hf, hs = row.get("htf_close"), row.get("htf_ema_fast"), row.get("htf_ema_slow")
        if not _finite(hc, hf, hs):
            return {"htf_close_above_ema_slow": None, "htf_ema_fast_above_ema_slow": None}
        return {"htf_close_above_ema_slow": hc > hs, "htf_ema_fast_above_ema_slow": hf > hs}

    def evaluate_entry(self, row: Row) -> EntryEvaluation:
        if not _finite(row["close"], row["open"], *(row.get(f) for f in ENTRY_FEATURES)):
            return EntryEvaluation(False, {"features_finite": False, **dict.fromkeys(RULES)})
        rules = {
            "features_finite": True,
            **self.regime(row),
            "oversold_setup": row["rsi_min_setup"] <= self.p.rsi_oversold,
            "close_above_prev_high": row["close"] > row["high_prev"],
            "close_above_open": row["close"] > row["open"],
        }
        candidate = all(rules.values())
        reasons = (
            [
                ReasonCode.HTF_REGIME_PASSED,
                ReasonCode.PULLBACK_SETUP_CONFIRMED,
                ReasonCode.REVERSAL_CONFIRMED,
            ]
            if candidate
            else []
        )
        return EntryEvaluation(bool(candidate), rules, reasons)

    def check_entry_at_open(self, signal_row: Row, next_open: float) -> OpenCheck:
        max_open = signal_row["close"] + self.p.max_entry_gap_atr * signal_row["atr"]
        low = signal_row["low"]
        details = {"next_open": next_open, "signal_low": low, "max_entry_open": max_open}
        if next_open > max_open:
            return OpenCheck(False, ReasonCode.ENTRY_GAP_TOO_LARGE, details)
        if next_open <= low:
            return OpenCheck(False, ReasonCode.PULLBACK_TRIGGER_FAILED_AT_NEXT_OPEN, details)
        return OpenCheck(True, None, details)

    def stop_distance(self, signal_row: Row) -> float:
        return self.p.initial_stop_atr_multiple * signal_row["atr"]

    def evaluate_exit(self, row: Row, holding_bars: int) -> ExitEvaluation:
        close, low_ch = row["close"], row["exit_channel_low"]
        hc, hs = row.get("htf_close"), row.get("htf_ema_slow")
        channel = bool(_finite(close, low_ch) and close < low_ch)
        regime_broken = bool(_finite(hc, hs) and hc < hs)
        time_hit = holding_bars >= self.p.max_holding_bars
        reasons = []
        if channel:
            reasons.append(ReasonCode.DONCHIAN_EXIT)
        if regime_broken:
            reasons.append(ReasonCode.HTF_REGIME_EXIT)
        if time_hit:
            reasons.append(ReasonCode.MAX_HOLDING_PERIOD)
        rules = {
            "close_below_exit_channel_low": channel if _finite(close, low_ch) else None,
            "htf_close_below_ema_slow": regime_broken if _finite(hc, hs) else None,
            "max_holding_bars_reached": time_hit,
        }
        return ExitEvaluation(bool(reasons), reasons, rules)
