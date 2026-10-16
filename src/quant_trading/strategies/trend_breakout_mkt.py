"""Strategy A with a market-wide regime filter — variant V2 v0.1.0 (PROGRESS D-10).

Entry = every Strategy A entry rule AND, for the market symbol (e.g. BTC) at the same bar close:
    market_close > market_EMA_slow  AND  market_EMA_fast > market_EMA_slow.
A missing market bar blocks new entries (values are null). Exits, stops, next-open checks and
sizing are identical to Strategy A.
"""

from __future__ import annotations

from quant_trading.config import StrategyConfig, TrendBreakoutMarketParams
from quant_trading.decision.models import ReasonCode
from quant_trading.strategies.base import EntryEvaluation, Row
from quant_trading.strategies.trend_breakout import TrendBreakout, _finite


class TrendBreakoutMarket(TrendBreakout):
    def __init__(self, config: StrategyConfig) -> None:
        if not isinstance(config.parameters, TrendBreakoutMarketParams):
            raise TypeError("TrendBreakoutMarket requires TrendBreakoutMarketParams")
        super().__init__(config)

    @property
    def feature_names(self) -> list[str]:
        return [*super().feature_names, "market_close", "market_ema_fast", "market_ema_slow"]

    def evaluate_entry(self, row: Row) -> EntryEvaluation:
        base = super().evaluate_entry(row)
        mc, mf, ms = row.get("market_close"), row.get("market_ema_fast"), row.get("market_ema_slow")
        if not _finite(mc, mf, ms):
            rules = {
                **base.rule_results,
                "market_data_available": False,
                "market_close_above_ema_slow": None,
                "market_ema_fast_above_ema_slow": None,
            }
            return EntryEvaluation(False, rules)
        rules = {
            **base.rule_results,
            "market_data_available": True,
            "market_close_above_ema_slow": mc > ms,
            "market_ema_fast_above_ema_slow": mf > ms,
        }
        candidate = (
            base.candidate
            and rules["market_close_above_ema_slow"]
            and rules["market_ema_fast_above_ema_slow"]
        )
        reasons = [*base.reasons, ReasonCode.MARKET_REGIME_PASSED] if candidate else []
        return EntryEvaluation(bool(candidate), rules, reasons)
