"""Strategy A with a chandelier exit — variant V3 v0.1.0 (PROGRESS D-10).

Identical to Strategy A except exit A2: instead of close < prior_low(exit_channel_lookback),
exit when close < max(high over the last ``chandelier_lookback`` bars incl. t) - k * ATR[t].
A3 (close < EMA_slow) and the fixed initial stop are unchanged.
"""

from __future__ import annotations

from quant_trading.config import StrategyConfig, TrendBreakoutChandelierParams
from quant_trading.decision.models import ReasonCode
from quant_trading.strategies.base import ExitEvaluation, Row
from quant_trading.strategies.trend_breakout import TrendBreakout, _finite


class TrendBreakoutChandelier(TrendBreakout):
    def __init__(self, config: StrategyConfig) -> None:
        if not isinstance(config.parameters, TrendBreakoutChandelierParams):
            raise TypeError("TrendBreakoutChandelier requires TrendBreakoutChandelierParams")
        super().__init__(config)

    @property
    def feature_names(self) -> list[str]:
        return [*super().feature_names, "chandelier_level"]

    def evaluate_exit(self, row: Row, holding_bars: int) -> ExitEvaluation:
        close, level, slow = row["close"], row["chandelier_level"], row["ema_slow"]
        chandelier = bool(_finite(close, level) and close < level)
        trend_fail = bool(_finite(close, slow) and close < slow)
        reasons = []
        if chandelier:
            reasons.append(ReasonCode.CHANDELIER_EXIT)
        if trend_fail:
            reasons.append(ReasonCode.SLOW_TREND_FAILURE)
        rules = {
            "close_below_chandelier_level": chandelier if _finite(close, level) else None,
            "close_below_ema_slow": trend_fail if _finite(close, slow) else None,
        }
        return ExitEvaluation(bool(reasons), reasons, rules)
