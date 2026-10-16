"""Benchmarks over the exact strategy window (requirements 6.2 Strategy 0, STRATEGY_SPEC 10.2).

- ``cash``: stays in USDT; no trading, no costs.
- ``buy_and_hold``: full exposure, bought at the open of the first bar in the window with the
  same entry slippage + fee as the strategy, held without rebalancing, marked at each close and
  sold at the final close with exit slippage + fee.
- ``equal_weight``: the initial equity is split evenly across symbols, then buy-and-hold each
  (no rebalancing).
"""

from __future__ import annotations

import pandas as pd

from quant_trading.backtest.costs import CostModel


def _window(frame: pd.DataFrame, start: pd.Timestamp | None, end: pd.Timestamp | None):
    f = frame.sort_values("open_time_utc")
    ct = f["close_time_utc"]
    mask = pd.Series(True, index=f.index)
    if start is not None:
        mask &= ct > start
    if end is not None:
        mask &= ct <= end
    return f[mask]


def cash_curve(index: pd.DatetimeIndex, equity: float) -> pd.Series:
    return pd.Series(equity, index=index, name="cash")


def buy_and_hold_curve(
    frame: pd.DataFrame,
    equity: float,
    costs: CostModel,
    start: pd.Timestamp | None = None,
    end: pd.Timestamp | None = None,
) -> pd.Series:
    w = _window(frame, start, end)
    if w.empty:
        return pd.Series(dtype="float64")
    entry_ref = float(w["open"].iloc[0])
    fill = costs.buy_fill_price(entry_ref)
    qty = equity / (fill * (1 + costs.fee_rate_per_side))
    cash_left = equity - qty * fill - costs.fee(qty * fill)
    values = cash_left + qty * w["close"].to_numpy()
    last_ref = float(w["close"].iloc[-1])
    sell_notional = qty * costs.sell_fill_price(last_ref)
    values[-1] = cash_left + sell_notional - costs.fee(sell_notional)
    return pd.Series(values, index=pd.DatetimeIndex(w["close_time_utc"]), name="buy_and_hold")


def equal_weight_curve(
    frames: dict[str, pd.DataFrame],
    equity: float,
    costs: CostModel,
    start: pd.Timestamp | None = None,
    end: pd.Timestamp | None = None,
) -> pd.Series:
    parts = [
        buy_and_hold_curve(f, equity / len(frames), costs, start, end) for f in frames.values()
    ]
    df = pd.concat(parts, axis=1).sort_index().ffill()
    return df.sum(axis=1, min_count=len(parts)).dropna().rename("equal_weight")
