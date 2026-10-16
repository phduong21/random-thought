"""Strategy registry."""

from __future__ import annotations

from quant_trading.config import StrategyConfig
from quant_trading.strategies.base import Strategy


def build_strategy(config: StrategyConfig) -> Strategy:
    if config.name == "trend_breakout":
        from quant_trading.strategies.trend_breakout import TrendBreakout

        return TrendBreakout(config)
    if config.name == "trend_breakout_mtf":
        from quant_trading.strategies.trend_breakout_mtf import TrendBreakoutMtf

        return TrendBreakoutMtf(config)
    if config.name == "mean_reversion":
        from quant_trading.strategies.mean_reversion import MeanReversion

        return MeanReversion(config)
    if config.name == "trend_breakout_mkt":
        from quant_trading.strategies.trend_breakout_mkt import TrendBreakoutMarket

        return TrendBreakoutMarket(config)
    if config.name == "trend_breakout_chandelier":
        from quant_trading.strategies.trend_breakout_chandelier import TrendBreakoutChandelier

        return TrendBreakoutChandelier(config)
    if config.name == "trend_pullback":
        from quant_trading.strategies.trend_pullback import TrendPullback

        return TrendPullback(config)
    raise ValueError(f"unknown strategy {config.name}")
