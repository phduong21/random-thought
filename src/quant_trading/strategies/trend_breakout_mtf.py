"""Strategy A with a completed higher-timeframe trend filter — variant v0.1.0 (STRATEGY_SPEC 9).

Entry = every Strategy A entry rule AND (latest fully completed higher-timeframe bar):
    htf_close > htf_EMA_slow  AND  htf_EMA_fast > htf_EMA_slow.
Missing or stale higher-timeframe data blocks new entries (values are null). Exits, stops,
next-open checks and sizing are identical to Strategy A.
"""

from __future__ import annotations

from quant_trading.config import StrategyConfig, TrendBreakoutMtfParams
from quant_trading.strategies.base import EntryEvaluation, Row
from quant_trading.strategies.trend_breakout import TrendBreakout, _finite


class TrendBreakoutMtf(TrendBreakout):
    def __init__(self, config: StrategyConfig) -> None:
        if not isinstance(config.parameters, TrendBreakoutMtfParams):
            raise TypeError("TrendBreakoutMtf requires TrendBreakoutMtfParams")
        super().__init__(config)

    @property
    def feature_names(self) -> list[str]:
        return [*super().feature_names, "htf_close", "htf_ema_fast", "htf_ema_slow"]

    def evaluate_entry(self, row: Row) -> EntryEvaluation:
        base = super().evaluate_entry(row)
        hc, hf, hs = row.get("htf_close"), row.get("htf_ema_fast"), row.get("htf_ema_slow")
        if not _finite(hc, hf, hs):
            rules = {
                **base.rule_results,
                "htf_data_available": False,
                "htf_close_above_ema_slow": None,
                "htf_ema_fast_above_ema_slow": None,
            }
            return EntryEvaluation(False, rules)
        rules = {
            **base.rule_results,
            "htf_data_available": True,
            "htf_close_above_ema_slow": hc > hs,
            "htf_ema_fast_above_ema_slow": hf > hs,
        }
        candidate = (
            base.candidate
            and rules["htf_close_above_ema_slow"]
            and rules["htf_ema_fast_above_ema_slow"]
        )
        return EntryEvaluation(bool(candidate), rules, base.reasons if candidate else [])
