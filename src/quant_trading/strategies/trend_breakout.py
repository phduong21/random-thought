"""Strategy A — trend-following breakout, baseline v0.1.0 (STRATEGY_SPEC section 4).

Hypothesis: after an uptrend is established, a close above the prior rolling high may indicate
continuation. It fails if breakouts are mostly false, entries are late, costs consume the move,
or returns depend on a few outlier trades.

Entry at completed bar t (engine already checked: no position, data ready, not after a gap,
no cooldown, idempotency):  close > EMA_slow  AND  EMA_fast > EMA_slow  AND
close > prior_high(breakout_lookback) (current bar excluded, strict >).
Next-open checks: cancel if open < breakout level, or open > close + max_entry_gap_atr * ATR[t].
Initial stop: entry_fill - initial_stop_atr_multiple * ATR[t] (fixed for the trade).
Close exits: A2 close < prior_low(exit_channel_lookback); A3 close < EMA_slow.
"""

from __future__ import annotations

import math

from quant_trading.config import StrategyConfig, TrendBreakoutParams
from quant_trading.decision.models import ReasonCode
from quant_trading.strategies.base import (
    EntryEvaluation,
    ExitEvaluation,
    OpenCheck,
    Row,
    Strategy,
)


def _finite(*vals: object) -> bool:
    return all(isinstance(v, int | float) and math.isfinite(v) for v in vals)


class TrendBreakout(Strategy):
    def __init__(self, config: StrategyConfig) -> None:
        if not isinstance(config.parameters, TrendBreakoutParams):
            raise TypeError("TrendBreakout requires TrendBreakoutParams")
        super().__init__(config)
        self.p: TrendBreakoutParams = config.parameters

    @property
    def feature_names(self) -> list[str]:
        return ["ema_fast", "ema_slow", "atr", "breakout_level", "exit_channel_low"]

    def evaluate_entry(self, row: Row) -> EntryEvaluation:
        close, fast, slow, level = (
            row["close"],
            row["ema_fast"],
            row["ema_slow"],
            row["breakout_level"],
        )
        if not _finite(close, fast, slow, level, row["atr"]):
            return EntryEvaluation(
                False,
                {
                    "features_finite": False,
                    "close_above_ema_slow": None,
                    "ema_fast_above_ema_slow": None,
                    "close_above_breakout_level": None,
                },
            )
        rules = {
            "features_finite": True,
            "close_above_ema_slow": close > slow,
            "ema_fast_above_ema_slow": fast > slow,
            "close_above_breakout_level": close > level,
        }
        candidate = all(rules.values())
        reasons = (
            [ReasonCode.TREND_FILTER_PASSED, ReasonCode.CLOSE_BREAKOUT_CONFIRMED]
            if candidate
            else []
        )
        return EntryEvaluation(candidate, rules, reasons)

    def check_entry_at_open(self, signal_row: Row, next_open: float) -> OpenCheck:
        level = signal_row["breakout_level"]
        max_open = signal_row["close"] + self.p.max_entry_gap_atr * signal_row["atr"]
        details = {"next_open": next_open, "breakout_level": level, "max_entry_open": max_open}
        if next_open < level:
            return OpenCheck(False, ReasonCode.BREAKOUT_FAILED_AT_NEXT_OPEN, details)
        if next_open > max_open:
            return OpenCheck(False, ReasonCode.ENTRY_GAP_TOO_LARGE, details)
        return OpenCheck(True, None, details)

    def stop_distance(self, signal_row: Row) -> float:
        return self.p.initial_stop_atr_multiple * signal_row["atr"]

    def evaluate_exit(self, row: Row, holding_bars: int) -> ExitEvaluation:
        close, low_ch, slow = row["close"], row["exit_channel_low"], row["ema_slow"]
        donchian = bool(_finite(close, low_ch) and close < low_ch)
        trend_fail = bool(_finite(close, slow) and close < slow)
        reasons = []
        if donchian:
            reasons.append(ReasonCode.DONCHIAN_EXIT)
        if trend_fail:
            reasons.append(ReasonCode.SLOW_TREND_FAILURE)
        rules = {
            "close_below_exit_channel_low": donchian if _finite(close, low_ch) else None,
            "close_below_ema_slow": trend_fail if _finite(close, slow) else None,
        }
        return ExitEvaluation(bool(reasons), reasons, rules)
