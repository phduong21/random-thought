"""Causal technical indicators — the single implementation used everywhere (STRATEGY_SPEC 3.2).

Every value at index ``t`` depends only on rows ``<= t``. Values that are not yet defined are NaN;
callers must never treat NaN as a number. Initialization conventions are pinned and unit-tested:

- ``ema``: alpha = 2/(n+1), recursive (pandas ``adjust=False``), seeded with the first value;
  undefined (NaN) for the first ``n-1`` rows.
- ``true_range``: undefined at row 0 (needs the previous close).
- ``atr`` (Wilder): first value at row ``n`` = mean(TR[1..n]); then
  ``ATR[t] = (ATR[t-1]*(n-1) + TR[t]) / n``.
- ``rsi`` (Wilder): first averages at row ``n`` = mean of gains/losses over changes 1..n; then
  Wilder smoothing. avg_loss == 0 -> 100 (if avg_gain > 0); both zero -> 50.
- ``bollinger``: rolling mean and population std (``ddof=0``) over ``n`` rows.
- ``prior_high`` / ``prior_low``: extreme of rows ``t-n .. t-1`` (current row excluded).
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def _check_period(n: int) -> None:
    if not isinstance(n, int | np.integer) or n < 1:
        raise ValueError(f"period must be a positive integer, got {n!r}")


def ema(values: pd.Series, n: int) -> pd.Series:
    _check_period(n)
    return values.astype("float64").ewm(span=n, adjust=False, min_periods=n).mean()


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(
        axis=1, skipna=False
    )
    tr.iloc[:1] = np.nan
    return tr.astype("float64")


def _wilder(values: np.ndarray, n: int) -> np.ndarray:
    """Wilder smoothing of ``values`` where ``values[0]`` is undefined.

    Output[n] = mean(values[1..n]); output[t] = (output[t-1]*(n-1) + values[t]) / n.
    """
    out = np.full(len(values), np.nan)
    if len(values) <= n:
        return out
    avg = float(np.mean(values[1 : n + 1]))
    out[n] = avg
    for t in range(n + 1, len(values)):
        avg = (avg * (n - 1) + values[t]) / n
        out[t] = avg
    return out


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int) -> pd.Series:
    _check_period(n)
    tr = true_range(high, low, close).to_numpy()
    return pd.Series(_wilder(tr, n), index=close.index, name=f"atr_{n}")


def rsi(close: pd.Series, n: int) -> pd.Series:
    _check_period(n)
    delta = close.astype("float64").diff().to_numpy()
    gains = np.where(delta > 0, delta, 0.0)
    losses = np.where(delta < 0, -delta, 0.0)
    gains[0] = losses[0] = np.nan
    avg_gain = _wilder(gains, n)
    avg_loss = _wilder(losses, n)
    out = np.full(len(close), np.nan)
    defined = ~np.isnan(avg_gain)
    g, lo = avg_gain[defined], avg_loss[defined]
    with np.errstate(divide="ignore", invalid="ignore"):
        val = 100.0 - 100.0 / (1.0 + g / lo)
    val = np.where(lo == 0, np.where(g == 0, 50.0, 100.0), val)
    out[defined] = val
    return pd.Series(out, index=close.index, name=f"rsi_{n}")


def bollinger(close: pd.Series, n: int, k: float) -> pd.DataFrame:
    _check_period(n)
    roll = close.astype("float64").rolling(n, min_periods=n)
    mid = roll.mean()
    std = roll.std(ddof=0)
    return pd.DataFrame({"bb_middle": mid, "bb_upper": mid + k * std, "bb_lower": mid - k * std})


def prior_high(high: pd.Series, n: int) -> pd.Series:
    """max(high[t-n .. t-1]); the current bar is excluded via an explicit shift."""
    _check_period(n)
    return high.astype("float64").rolling(n, min_periods=n).max().shift(1)


def prior_low(low: pd.Series, n: int) -> pd.Series:
    """min(low[t-n .. t-1]); the current bar is excluded via an explicit shift."""
    _check_period(n)
    return low.astype("float64").rolling(n, min_periods=n).min().shift(1)
