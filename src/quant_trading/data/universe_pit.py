"""Point-in-time portfolio universe (PROGRESS D-12, P15.4).

At a daily close ``t`` a coin is eligible when, using only candles closed at or before ``t``:
it has a candle closing at ``t``, at least ``min_history_days`` stored candles, a 30-day mean
USDT quote volume of at least ``min_adv_usdt``, a 30-day std of daily returns of at least
``stable_max_daily_vol`` (below it the coin behaves like a stablecoin), and its base is not in
the static exclusion list. Eligible coins are ranked by that volume: U2 = top 10, U3 = top 30;
U1 is BTC+ETH. Every statistic is a trailing window, so no value at ``t`` reads data after ``t``.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from quant_trading.config import PortfolioUniverse

DAY = pd.Timedelta(days=1)


@dataclass(frozen=True)
class Matrices:
    """Daily panel aligned on a complete calendar of close times (missing days are NaN)."""

    open: pd.DataFrame
    high: pd.DataFrame
    low: pd.DataFrame
    close: pd.DataFrame
    quote_volume: pd.DataFrame

    @property
    def index(self) -> pd.DatetimeIndex:
        return self.close.index

    @property
    def symbols(self) -> list[str]:
        return list(self.close.columns)

    def returns(self) -> pd.DataFrame:
        return self.close / self.close.shift(1) - 1.0

    def until(self, t: pd.Timestamp) -> Matrices:
        """Rows with close time <= t (for leakage tests and the paper replay)."""
        return Matrices(*(getattr(self, f).loc[:t] for f in _FIELDS))


_FIELDS = ("open", "high", "low", "close", "quote_volume")


def utc(t) -> pd.Timestamp:
    """Timestamp in pandas' own UTC zone (pydantic datetimes carry a different tzinfo)."""
    ts = pd.Timestamp(t)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def build_matrices(panel: dict[str, pd.DataFrame], end: pd.Timestamp | None = None) -> Matrices:
    syms = sorted(s for s, df in panel.items() if not df.empty)
    if not syms:
        raise ValueError("empty panel")
    first = min(panel[s]["close_time_utc"].min() for s in syms)
    last = max(panel[s]["close_time_utc"].max() for s in syms)
    if end is not None:
        last = min(last, utc(end))
    idx = pd.date_range(first, last, freq="D", name="close_time_utc")
    out = {}
    for f in _FIELDS:
        cols = {s: panel[s].set_index("close_time_utc")[f] for s in syms}
        out[f] = pd.DataFrame(cols).reindex(idx).astype("float64")
    return Matrices(**out)


def base_of(symbol: str) -> str:
    return symbol.split("/")[0]


def eligibility(m: Matrices, cfg: PortfolioUniverse, excluded_bases: list[str]) -> pd.DataFrame:
    present = m.close.notna()
    history = present.cumsum()
    adv = adv30(m, cfg.adv_window_days)
    w = cfg.stable_vol_window_days
    dvol = m.returns().rolling(w, min_periods=w).std(ddof=1)
    excluded = [s for s in m.symbols if base_of(s) in set(excluded_bases)]
    ok = (
        present
        & (history >= cfg.min_history_days)
        & (adv >= cfg.min_adv_usdt)
        & (dvol >= cfg.stable_max_daily_vol)
    )
    ok[excluded] = False
    return ok


def adv30(m: Matrices, window: int) -> pd.DataFrame:
    return m.quote_volume.rolling(window, min_periods=window).mean()


def universes(
    m: Matrices, cfg: PortfolioUniverse, excluded_bases: list[str]
) -> dict[str, pd.DataFrame]:
    """Boolean membership matrices (close time x symbol) for U1 and every ``top_n`` universe."""
    ok = eligibility(m, cfg, excluded_bases)
    adv = adv30(m, cfg.adv_window_days).where(ok)
    # ties broken by column (symbol) order, so the ranking is deterministic
    rank = adv.rank(axis=1, ascending=False, method="first")
    out = {"U1": ok & pd.DataFrame({s: s in cfg.fixed_u1 for s in m.symbols}, index=m.index)}
    for name, n in cfg.top_n.items():
        out[name] = (rank <= n).fillna(False).astype(bool)
    return out


def members(mask: pd.DataFrame, t: pd.Timestamp) -> list[str]:
    row = mask.loc[t]
    return [s for s, v in row.items() if bool(v)]


def rebalance_dates(index: pd.DatetimeIndex, rebalance: str) -> pd.DatetimeIndex:
    """Monday 00:00 UTC closes; biweekly counts weeks from Monday 2018-01-01."""
    mondays = index[index.dayofweek == 0]
    if rebalance == "weekly":
        return mondays
    anchor = pd.Timestamp("2018-01-01", tz="UTC")
    weeks = ((mondays - anchor) // pd.Timedelta(days=7)).astype("int64")
    return mondays[np.asarray(weeks) % 2 == 0]


def ever_members(mask: pd.DataFrame, dates: pd.DatetimeIndex) -> list[str]:
    sub = mask.loc[mask.index.intersection(dates)]
    return sorted(s for s in sub.columns if bool(sub[s].any()))
