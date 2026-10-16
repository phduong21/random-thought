"""Execution rules shared by backtest and paper simulation (STRATEGY_SPEC 6.2, 6.5)."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from quant_trading.decision.models import ReasonCode


@dataclass(frozen=True)
class StopResult:
    triggered: bool
    reference_price: float | None = None  # price before sell-side slippage
    reason: ReasonCode | None = None


def check_stop(bar_open: float, bar_low: float, stop_price: float) -> StopResult:
    """Long stop on an OHLC bar.

    - open <= stop: gap through the stop -> execute at the (worse) open, never at the stop.
    - else low <= stop: the stop was touched -> execute at the stop price.
    - else: not triggered.
    Sell-side slippage is applied afterwards by the cost model, exactly once.
    """
    if bar_open <= stop_price:
        return StopResult(True, float(bar_open), ReasonCode.STOP_LOSS_GAP)
    if bar_low <= stop_price:
        return StopResult(True, float(stop_price), ReasonCode.STOP_LOSS)
    return StopResult(False)


def is_expected_next_bar(
    bar_open_time: pd.Timestamp,
    expected_open_time: pd.Timestamp,
    bar_segment: int,
    expected_segment: int,
) -> bool:
    """A pending order may only use the immediately following bar of the same data segment."""
    return bar_open_time == expected_open_time and bar_segment == expected_segment
