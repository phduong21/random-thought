"""Calm leaders on HOSE: low volatility plus closeness to the one-year high (PROGRESS D-14).

Two effects with a reason to exist in a market of individual traders. Calm stocks are underpriced
because buyers overpay for lottery-like ones; stocks near their high keep rising because holders
sell winners too early. Each stock gets the average of its two percentile ranks among liquid
stocks; the best ones are held in equal weights and kept until they fall clearly out of the top.
While VNINDEX closes below its 50-day average only part of the book is invested.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from quant_trading.data.vn import EQUITY, NET_INCOME
from quant_trading.strategies.vn_momentum import VnPanel, VnSignals, Weights


class LeaderSignals(VnSignals):
    def __init__(self, p: VnPanel, universe: dict[str, Any], signals: dict[str, Any]) -> None:
        super().__init__(p, universe, {"regime_sma_days": signals["market_sma_days"], **signals})
        adj = pd.DataFrame(p.adj_close).ffill(limit=5)
        w = signals["high_window_days"]
        high = adj.rolling(w, min_periods=w * 4 // 5).max()
        self.near_high = (adj / high).to_numpy()

    def score(self, t: int, idx: np.ndarray) -> np.ndarray:
        calm = pd.Series(-self.vol[t][idx]).rank(pct=True)
        near = pd.Series(self.near_high[t][idx]).rank(pct=True)
        return ((calm + near) / 2).to_numpy()

    def eligible(self, t: int) -> np.ndarray:
        idx = self.members(t)
        return idx[np.isfinite(self.near_high[t][idx])]

    def ranking(self, t: int) -> list[tuple[int, float]]:
        idx = self.eligible(t)
        score = self.score(t, idx)
        order = np.argsort(-score, kind="stable")
        return [(int(idx[k]), float(score[k])) for k in order]

    def select(self, t: int, before: list[int]) -> list[int]:
        """Keep what is still in the top ``keep_rank``, then fill up with the best others."""
        ranked = [i for i, _ in self.ranking(t)]
        safe = set(ranked[: self.s["keep_rank"]])
        kept = [i for i in before if i in safe]
        fresh = [i for i in ranked if i not in kept]
        return (kept + fresh)[: self.s["holdings"]]

    def exposure(self, t: int) -> float:
        return 1.0 if self.risk_on(t) else float(self.s["weak_market_exposure"])

    def follow(self):
        """A weight function for one run; it remembers the previous review's names."""
        before: list[int] = []

        def target(t: int) -> Weights:
            nonlocal before
            before = self.select(t, before)
            return dict.fromkeys(before, self.exposure(t) / self.s["holdings"])

        return target

    def follow_random(self, rng: np.random.Generator, replace: float):
        """Same market exposure and number of names; random names, replaced at the same rate."""
        before: list[int] = []

        def target(t: int) -> Weights:
            nonlocal before
            pool = [int(i) for i in self.eligible(t)]
            kept = [i for i in before if i in set(pool) and rng.random() >= replace]
            rest = [i for i in pool if i not in kept]
            n = min(self.s["holdings"] - len(kept), len(rest))
            before = kept + [int(i) for i in rng.choice(rest, size=max(n, 0), replace=False)]
            return dict.fromkeys(before, self.exposure(t) / self.s["holdings"])

        return target


def profit_growth(
    fundamentals: pd.DataFrame, codes: list[str], dates: pd.DatetimeIndex, lag_days: int
) -> np.ndarray:
    """Date x stock: latest quarter's profit minus the same quarter a year earlier, over equity.

    A quarter counts only ``lag_days`` after it ends, well past the legal reporting deadline."""
    f = fundamentals.assign(quarter=pd.to_datetime(fundamentals["quarter"]))
    wide = {
        item: f[f["item"] == item].pivot(index="quarter", columns="code", values="value")
        for item in (NET_INCOME, EQUITY)
    }
    quarters = pd.date_range(f["quarter"].min(), f["quarter"].max(), freq="QE")
    income = wide[NET_INCOME].reindex(index=quarters, columns=codes)
    equity = wide[EQUITY].reindex(index=quarters, columns=codes)
    growth = ((income - income.shift(4)) / equity.where(equity > 0)).to_numpy()
    known = np.searchsorted(quarters + pd.Timedelta(days=lag_days), dates, side="right") - 1
    return np.where((known >= 4)[:, None], growth[np.maximum(known, 0)], np.nan)


class BlendSignals(LeaderSignals):
    """Three families that fail at different times (PROGRESS D-15): growing profits, a steady
    uptrend near the one-year high, and calm prices. The score is the mean of the three ranks."""

    def __init__(
        self,
        p: VnPanel,
        universe: dict[str, Any],
        signals: dict[str, Any],
        fundamentals: pd.DataFrame,
    ) -> None:
        super().__init__(p, universe, signals)
        self.growth = profit_growth(fundamentals, p.codes, p.dates, signals["report_lag_days"])
        ret = pd.DataFrame(p.adj_close).ffill(limit=5).pct_change(fill_method=None)
        w = signals["trend_window_days"]
        window = ret.rolling(w, min_periods=w * 4 // 5)
        self.smooth = (window.mean() / window.std()).to_numpy()

    def parts(self, t: int, idx: np.ndarray) -> dict[str, np.ndarray]:
        def rank(x: np.ndarray) -> np.ndarray:
            return pd.Series(x[t][idx]).rank(pct=True).fillna(0.5).to_numpy()

        return {
            "growth": rank(self.growth),
            "trend": (rank(self.near_high) + rank(self.smooth)) / 2,
            "calm": rank(-self.vol),
        }

    def score(self, t: int, idx: np.ndarray) -> np.ndarray:
        return np.mean(list(self.parts(t, idx).values()), axis=0)
