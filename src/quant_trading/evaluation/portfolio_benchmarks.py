"""Benchmarks for the daily portfolio (PROGRESS D-12, P16.4).

Fixed: BTC buy-and-hold (bought once at the first open), equal-weight universe rebalanced on
the same schedule, liquidity-weighted universe (weights proportional to ADV30), cash at a
fixed yield. All run through the same engine and cost model as the strategy (no per-coin cap).

Random portfolios: same universe and schedule; at each rebalance, with probability ``q``,
new Dirichlet(1) weights scaled to a fixed total exposure (the strategy's mean exposure) and
capped per coin, otherwise the previous targets are kept (a coin leaving the universe forces
a redraw). ``q`` is calibrated on pilot runs so the mean turnover matches the strategy's
(turnover only, never returns). Each simulation has its own seed, so results do not depend on
the number of worker processes.
"""

from __future__ import annotations

import multiprocessing as mp
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from quant_trading.backtest.costs import LiquidityCostModel
from quant_trading.backtest.rebalance import RebalanceSettings, Target, run_rebalance
from quant_trading.data.universe_pit import Matrices
from quant_trading.evaluation.overfitting import sharpe


def equal_weight_fn(universe: pd.DataFrame):
    def fn(t: pd.Timestamp) -> Target:
        row = universe.loc[t]
        mem = [s for s in row.index if bool(row[s])]
        return Target({s: 1.0 / len(mem) for s in mem} if mem else {})

    return fn


def liquidity_weight_fn(universe: pd.DataFrame, adv: pd.DataFrame):
    def fn(t: pd.Timestamp) -> Target:
        row = universe.loc[t]
        mem = [s for s in row.index if bool(row[s])]
        v = {s: float(adv.at[t, s]) for s in mem if np.isfinite(adv.at[t, s])}
        tot = sum(v.values())
        return Target({s: x / tot for s, x in v.items()} if tot > 0 else {})

    return fn


def cash_curve(index: pd.DatetimeIndex, equity0: float, rate: float) -> pd.Series:
    days = np.arange(1, len(index) + 1)
    return pd.Series(equity0 * (1 + rate) ** (days / 365.0), index=index, name="equity")


def capped_dirichlet(rng: np.random.Generator, n: int, total: float, cap: float) -> np.ndarray:
    if n == 0:
        return np.zeros(0)
    if total >= n * cap:
        return np.full(n, cap)
    w = rng.dirichlet(np.ones(n)) * total
    for _ in range(100):
        over = w > cap + 1e-12
        if not over.any():
            break
        excess = float((w[over] - cap).sum())
        w[over] = cap
        free = w < cap - 1e-12
        w[free] += excess * w[free] / w[free].sum()
    return w


class RandomWeights:
    def __init__(self, universe: pd.DataFrame, exposure: float, q: float, cap: float, seed: int):
        self.u = universe
        self.exposure, self.q, self.cap = exposure, q, cap
        self.rng = np.random.default_rng(seed)
        self.prev: dict[str, float] | None = None

    def __call__(self, t: pd.Timestamp) -> Target:
        row = self.u.loc[t]
        mem = [s for s in row.index if bool(row[s])]
        keep = self.prev is not None and set(self.prev) <= set(mem) and self.rng.random() >= self.q
        if not keep:
            w = capped_dirichlet(self.rng, len(mem), self.exposure, self.cap)
            self.prev = {s: float(x) for s, x in zip(mem, w, strict=True) if x > 0}
        return Target(dict(self.prev))


@dataclass
class RandomSetup:
    m: Matrices
    adv: pd.DataFrame
    universe: pd.DataFrame
    dates: pd.DatetimeIndex
    start: pd.Timestamp
    end: pd.Timestamp
    settings: RebalanceSettings
    costs: LiquidityCostModel
    exposure: float


def turnover_per_year(orders: pd.DataFrame, curve: pd.DataFrame) -> float:
    if curve.empty:
        return 0.0
    years = len(curve) / 365.0
    traded = float(orders["notional"].sum()) if len(orders) else 0.0
    return traded / float(curve["equity"].mean()) / years


def run_one(setup: RandomSetup, q: float, seed: int) -> dict[str, Any]:
    fn = RandomWeights(setup.universe, setup.exposure, q, setup.settings.max_weight, seed)
    res = run_rebalance(
        setup.m, setup.adv, fn, setup.dates, setup.start, setup.end, setup.settings, setup.costs
    )
    eq = res.equity_curve.set_index("close_time_utc")["equity"]
    r = eq / eq.shift(1).fillna(setup.settings.initial_equity) - 1
    return {
        "seed": seed,
        "sharpe": sharpe(r),
        "net_return": float(eq.iloc[-1] / setup.settings.initial_equity - 1),
        "turnover_per_year": turnover_per_year(res.orders, res.equity_curve),
    }


_SETUP: RandomSetup | None = None


def _init(setup: RandomSetup) -> None:
    global _SETUP
    _SETUP = setup


def _work(args: tuple[float, int]) -> dict[str, Any]:
    assert _SETUP is not None
    return run_one(_SETUP, *args)


def run_many(setup: RandomSetup, q: float, seeds: list[int], workers: int) -> list[dict]:
    if workers <= 1:
        return [run_one(setup, q, s) for s in seeds]
    with mp.get_context("spawn").Pool(workers, _init, (setup,)) as pool:
        return pool.map(_work, [(q, s) for s in seeds], chunksize=4)


def calibrate_q(
    setup: RandomSetup,
    target_turnover: float,
    *,
    pilot: int,
    offset: int,
    workers: int,
    max_iterations: int = 6,
    tolerance: float = 0.10,
) -> dict[str, Any]:
    """Rescale ``q`` until the pilot's mean turnover is within ``tolerance`` of the target."""
    q, hist = 0.5, []
    for _ in range(max_iterations):
        runs = run_many(setup, q, [offset + i for i in range(pilot)], workers)
        tv = float(np.mean([r["turnover_per_year"] for r in runs]))
        hist.append({"q": q, "pilot_turnover": tv})
        if abs(tv - target_turnover) <= tolerance * target_turnover:
            break
        nq = float(np.clip(q * target_turnover / max(tv, 1e-9), 0.01, 1.0))
        if nq == q:
            break
        q = nq
    return {"q": q, "history": hist, "target_turnover": target_turnover}
