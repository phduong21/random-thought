"""Statistics against self-deception (PROGRESS D-12, P16.3).

- ``sharpe``: mean / std (ddof=1) of daily returns, annualised by sqrt(365), risk-free 0.
- ``deflated_sharpe``: Bailey & Lopez de Prado (2014). The probability that the true Sharpe
  exceeds the expected maximum of ``n_trials`` unskilled trials, given the variance of the
  trials' Sharpe ratios, the sample length, skewness and kurtosis. All in per-period units.
- ``pbo_cscv``: probability of backtest overfitting by combinatorially symmetric
  cross-validation (Bailey, Borwein, Lopez de Prado, Zhu 2017) on a T x N return matrix.
- ``weekly_block_bootstrap``: resample whole weeks (blocks of daily returns) with replacement.
"""

from __future__ import annotations

import itertools
import math
from statistics import NormalDist

import numpy as np
import pandas as pd

EULER_GAMMA = 0.5772156649015329
ANNUAL = 365.0
_N = NormalDist()


def sharpe(r: np.ndarray | pd.Series, periods: float = ANNUAL) -> float | None:
    x = np.asarray(r, dtype="float64")
    x = x[np.isfinite(x)]
    if len(x) < 2:
        return None
    sd = x.std(ddof=1)
    return float(x.mean() / sd * math.sqrt(periods)) if sd > 0 else None


def moments(r: np.ndarray) -> tuple[float, float]:
    """Sample skewness and (non-excess) kurtosis, population formulas as in the paper."""
    x = np.asarray(r, dtype="float64")
    d = x - x.mean()
    m2 = float((d**2).mean())
    if m2 <= 0:
        return 0.0, 3.0
    return float((d**3).mean() / m2**1.5), float((d**4).mean() / m2**2)


def expected_max_sharpe(sr_variance: float, n_trials: int) -> float:
    """E[max SR] of ``n_trials`` independent zero-skill trials (per-period units)."""
    if n_trials < 2 or sr_variance <= 0:
        return 0.0
    a = _N.inv_cdf(1 - 1 / n_trials)
    b = _N.inv_cdf(1 - 1 / (n_trials * math.e))
    return math.sqrt(sr_variance) * ((1 - EULER_GAMMA) * a + EULER_GAMMA * b)


def deflated_sharpe(
    sr: float, sr_variance: float, n_trials: int, n_obs: int, skew: float, kurt: float
) -> dict[str, float]:
    """``sr`` and ``sr_variance`` per period (e.g. daily); ``kurt`` is non-excess."""
    sr0 = expected_max_sharpe(sr_variance, n_trials)
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr**2
    z = (sr - sr0) * math.sqrt(n_obs - 1) / math.sqrt(denom) if denom > 0 else math.nan
    return {
        "sr": sr,
        "sr0_expected_max": sr0,
        "n_trials": n_trials,
        "n_obs": n_obs,
        "skew": skew,
        "kurtosis": kurt,
        "dsr": _N.cdf(z) if math.isfinite(z) else math.nan,
    }


def deflated_sharpe_of(returns: np.ndarray, trial_sharpes: list[float], n_trials: int) -> dict:
    """DSR of a daily return series; ``trial_sharpes`` are the annualised Sharpe ratios of
    every trial on the same window (their variance is converted to per-period units)."""
    x = np.asarray(returns, dtype="float64")
    x = x[np.isfinite(x)]
    sd = x.std(ddof=1)
    sr = float(x.mean() / sd) if sd > 0 else 0.0
    per = np.asarray([s for s in trial_sharpes if s is not None], dtype="float64") / math.sqrt(
        ANNUAL
    )
    var = float(per.var(ddof=1)) if len(per) > 1 else 0.0
    skew, kurt = moments(x)
    out = deflated_sharpe(sr, var, max(n_trials, 1), len(x), skew, kurt)
    out["sr_annualised"] = sr * math.sqrt(ANNUAL)
    out["trial_sharpe_std_annualised"] = math.sqrt(var * ANNUAL)
    return out


def pbo_cscv(returns: np.ndarray, blocks: int = 16) -> dict[str, float]:
    """``returns``: T x N (rows = time, columns = configurations). Rows are cut into ``blocks``
    contiguous blocks (the last remainder rows are dropped). For every way to pick half of the
    blocks as in-sample, the in-sample best configuration's out-of-sample Sharpe rank gives
    lambda = logit(rank / (N + 1)); PBO = share of lambda <= 0."""
    m = np.asarray(returns, dtype="float64")
    t, n = m.shape
    if n < 2 or blocks % 2 or t < blocks * 2:
        raise ValueError("need N >= 2 configurations, an even number of blocks, enough rows")
    size = t // blocks
    m = m[: size * blocks]
    sums = m.reshape(blocks, size, n).sum(axis=1)
    sq = (m**2).reshape(blocks, size, n).sum(axis=1)

    def sr(idx: tuple[int, ...]) -> np.ndarray:
        k = len(idx) * size
        s, q = sums[list(idx)].sum(axis=0), sq[list(idx)].sum(axis=0)
        mean = s / k
        var = (q - k * mean**2) / (k - 1)
        sd = np.sqrt(np.maximum(var, 0))
        return np.where(sd > 0, mean / np.where(sd > 0, sd, 1), 0.0)

    lams, degr = [], []
    every = set(range(blocks))
    for ins in itertools.combinations(range(blocks), blocks // 2):
        oos = tuple(sorted(every - set(ins)))
        a, b = sr(ins), sr(oos)
        best = int(np.argmax(a))
        rank = 1 + int((b < b[best]).sum()) + 0.5 * int((b == b[best]).sum() - 1)
        w = rank / (n + 1)
        lams.append(math.log(w / (1 - w)))
        degr.append(float(b[best]))
    lam = np.array(lams)
    return {
        "pbo": float((lam <= 0).mean()),
        "combinations": int(len(lam)),
        "blocks": blocks,
        "rows_per_block": size,
        "configurations": n,
        "median_logit": float(np.median(lam)),
        "mean_oos_sharpe_of_is_best_daily": float(np.mean(degr)),
    }


def week_ids(index: pd.DatetimeIndex) -> np.ndarray:
    """Week of each daily close (weeks start at a Monday 00:00 UTC close)."""
    anchor = pd.Timestamp("2018-01-01", tz="UTC")
    return np.asarray((index - anchor) // pd.Timedelta(days=7), dtype="int64")


def weekly_block_bootstrap(
    a: pd.Series, b: pd.Series | None, samples: int, seed: int
) -> dict[str, float | None]:
    """Resample whole weeks of the aligned daily return series; statistic = Sharpe(a) or
    Sharpe(a) - Sharpe(b). Returns P(statistic <= 0) and a 90% interval."""
    df = pd.DataFrame({"a": a}) if b is None else pd.DataFrame({"a": a, "b": b})
    df = df.dropna()
    if len(df) < 14:
        return {"weeks": 0, "prob_le_zero": None}
    wk = week_ids(pd.DatetimeIndex(df.index))
    groups = [np.flatnonzero(wk == w) for w in np.unique(wk)]
    rng = np.random.default_rng(seed)
    arr = df.to_numpy()
    stats = np.empty(samples)
    for i in range(samples):
        pick = rng.integers(0, len(groups), size=len(groups))
        rows = np.concatenate([groups[j] for j in pick])
        x = arr[rows]
        sa = _sr_np(x[:, 0])
        stats[i] = sa if b is None else sa - _sr_np(x[:, 1])
    point = sharpe(df["a"]) if b is None else (sharpe(df["a"]) or 0) - (sharpe(df["b"]) or 0)
    return {
        "weeks": len(groups),
        "statistic": point,
        "ci_5": float(np.percentile(stats, 5)),
        "ci_95": float(np.percentile(stats, 95)),
        "prob_le_zero": float((stats <= 0).mean()),
        "assumption": "weeks independent; days within a week may be correlated",
    }


def _sr_np(x: np.ndarray) -> float:
    sd = x.std(ddof=1)
    return float(x.mean() / sd * math.sqrt(ANNUAL)) if sd > 0 else 0.0
