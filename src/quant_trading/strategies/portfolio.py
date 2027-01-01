"""Daily portfolio signals (PROGRESS D-12, P17.1): S1 TSMOM, S2 XSMOM, risk-parity blend P,
optional S3 funding overlay. Long/flat spot weights only.

All inputs are trailing windows computed once over the whole panel (pandas rolling / shift are
causal), then read at the rebalance close ``t``: nothing at ``t`` depends on data after ``t``.

- S1: score = mean(1[r_k > 0]) over the lookbacks; raw weight = score / sigma.
- S2: rank by close[t - skip] / close[t - skip - window] - 1; hold the top
  n = min(N, max(min_holdings, ceil(top_fraction * N))) with a positive value; raw = 1 / sigma.
- Each sleeve is scaled so its ex-ante volatility (covariance of the last ``cov_window_days``
  daily returns, annualised by 365) equals ``target_vol``.
- P: a * S1 + b * S2 with a * vol(S1) = b * vol(S2), a + b = 1; an empty sleeve leaves the
  other; then scaled to the target again, capped per coin, then the gross capped pro rata.
- S3: if a coin's 7-day mean funding is above the 90th percentile of its own 7-day means over
  the previous 365 days (>= 180 values), its weight is multiplied by ``funding_cut``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from quant_trading.backtest.rebalance import Target, enforce_caps
from quant_trading.config import PortfolioConstraints, PortfolioSignals
from quant_trading.data.universe_pit import Matrices

ANNUAL = 365.0


@dataclass
class SignalInputs:
    m: Matrices
    universe: pd.DataFrame  # bool membership (close time x symbol)
    funding_hot: pd.DataFrame | None = None  # bool: 7-day funding above its trailing p90


class PortfolioSignalModel:
    """Precomputes the trailing features once; ``target(t, kind)`` reads one row."""

    def __init__(
        self, cfg: PortfolioSignals, inputs: SignalInputs, limits: PortfolioConstraints
    ) -> None:
        self.cfg = cfg
        self.limits = limits
        self.inp = inputs
        m = inputs.m
        self.ret = m.returns()
        vw = cfg.vol_window_days
        self.sigma = self.ret.rolling(vw, min_periods=vw).std(ddof=1) * math.sqrt(ANNUAL)
        self.r = {k: m.close / m.close.shift(k) - 1.0 for k in cfg.s1_lookbacks}
        sk, w = cfg.s2_skip_days, cfg.s2_window
        self.mom = m.close.shift(sk) / m.close.shift(sk + w) - 1.0

    # --- sleeves ------------------------------------------------------------------------

    def members(self, t: pd.Timestamp) -> list[str]:
        row = self.inp.universe.loc[t]
        return [s for s in row.index if bool(row[s])]

    def _sig(self, t: pd.Timestamp, s: str) -> float:
        v = self.sigma.at[t, s]
        return float(v) if np.isfinite(v) and v > 0 else math.nan

    def s1_raw(self, t: pd.Timestamp, members: list[str]) -> tuple[dict[str, float], dict]:
        raw, diag = {}, {}
        for s in members:
            rs = [self.r[k].at[t, s] for k in self.cfg.s1_lookbacks]
            sig = self._sig(t, s)
            if not all(np.isfinite(rs)) or not math.isfinite(sig):
                diag[s] = {"s1_score": None}
                continue
            score = float(np.mean([x > 0 for x in rs]))
            ks = self.cfg.s1_lookbacks
            diag[s] = {
                "s1_score": score,
                **{f"r{k}": float(x) for k, x in zip(ks, rs, strict=True)},
            }
            if score > 0:
                raw[s] = score / sig
        return raw, diag

    def s2_raw(self, t: pd.Timestamp, members: list[str]) -> tuple[dict[str, float], dict]:
        vals = []
        for s in members:
            v, sig = self.mom.at[t, s], self._sig(t, s)
            if np.isfinite(v) and math.isfinite(sig):
                vals.append((-float(v), s))
        vals.sort()
        n_all = len(members)
        keep = min(
            n_all, max(self.cfg.s2_min_holdings, math.ceil(self.cfg.s2_top_fraction * n_all))
        )
        raw, diag = {}, {}
        for rank, (neg, s) in enumerate(vals, start=1):
            chosen = rank <= keep and -neg > 0
            diag[s] = {"s2_rank": rank, "s2_momentum": -neg, "s2_selected": chosen}
            if chosen:
                raw[s] = 1.0 / self._sig(t, s)
        return raw, diag

    # --- risk -----------------------------------------------------------------------------

    def cov(self, t: pd.Timestamp, symbols: list[str]) -> pd.DataFrame:
        """Annualised covariance of the last ``cov_window_days`` daily returns up to ``t``;
        days with a missing return for any of these coins are dropped; too few days falls
        back to the diagonal of the sigma estimates."""
        w = self.cfg.cov_window_days
        win = self.ret.loc[:t, symbols].iloc[-w:].dropna()
        if len(win) >= max(2, int(w * 2 / 3)):
            return win.cov(ddof=1) * ANNUAL
        d = [self._sig(t, s) ** 2 for s in symbols]
        return pd.DataFrame(np.diag(d), index=symbols, columns=symbols)

    def vol(self, w: dict[str, float], cov: pd.DataFrame) -> float:
        if not w:
            return 0.0
        s = list(w)
        v = np.array([w[x] for x in s])
        var = float(v @ cov.loc[s, s].to_numpy() @ v)
        return math.sqrt(max(var, 0.0))

    def scale(self, w: dict[str, float], cov: pd.DataFrame) -> dict[str, float]:
        v = self.vol(w, cov)
        if v <= 0:
            return {}
        k = self.cfg.target_vol / v
        return {s: x * k for s, x in w.items()}

    # --- targets --------------------------------------------------------------------------

    def target(self, t: pd.Timestamp, kind: str = "P") -> Target:
        members = self.members(t)
        r1, d1 = self.s1_raw(t, members)
        r2, d2 = self.s2_raw(t, members)
        syms = sorted(set(r1) | set(r2))
        cov = self.cov(t, syms) if syms else pd.DataFrame()
        w1 = self.scale(r1, cov) if r1 else {}
        w2 = self.scale(r2, cov) if r2 else {}
        if kind == "S1":
            w = w1
        elif kind == "S2":
            w = w2
        else:
            v1, v2 = self.vol(w1, cov), self.vol(w2, cov)
            if w1 and w2:
                a = v2 / (v1 + v2)
                blend = {s: a * w1.get(s, 0.0) + (1 - a) * w2.get(s, 0.0) for s in syms}
            else:
                blend = w1 or w2
            w = self.scale({s: x for s, x in blend.items() if x > 0}, cov) if blend else {}
        diag = {s: {"in_universe": True, "sigma": _nz(self._sig(t, s))} for s in members}
        for d in (d1, d2):
            for s, x in d.items():
                diag.setdefault(s, {}).update(x)
        for s in members:
            diag[s]["s1_weight"] = w1.get(s, 0.0)
            diag[s]["s2_weight"] = w2.get(s, 0.0)
        w = enforce_caps(w, self.limits.max_weight_per_coin, self.limits.max_gross)
        if self.cfg.funding_overlay and self.inp.funding_hot is not None:
            hot = self.inp.funding_hot
            for s in list(w):
                flag = bool(s in hot.columns and t in hot.index and hot.at[t, s])
                diag.setdefault(s, {})["funding_hot"] = flag
                if flag:
                    w[s] *= self.cfg.funding_cut
        return Target(w, diag)


def _nz(x: float) -> float | None:
    return None if x is None or not math.isfinite(x) else float(x)


def funding_hot_matrix(
    funding: dict[str, pd.DataFrame],
    index: pd.DatetimeIndex,
    window_days: int,
    lookback_days: int,
    quantile: float,
    min_history_days: int,
) -> pd.DataFrame:
    """True where the coin's mean funding over (t - window, t] exceeds the ``quantile`` of
    its own daily window means over [t - lookback, t - 1d]. A funding row at time tau is first
    used at the first daily close >= tau (strictly after it unless tau is exactly midnight)."""
    out = {}
    for sym, df in funding.items():
        if df.empty:
            continue
        day = df["funding_time_utc"].dt.ceil("D")
        g = df.groupby(day)["funding_rate"].agg(["sum", "count"]).reindex(index, fill_value=0)
        s = g["sum"].rolling(window_days, min_periods=1).sum()
        c = g["count"].rolling(window_days, min_periods=1).sum()
        f7 = (s / c).where(c > 0)
        # before the first funding row there is no history at all
        f7[index < day.min()] = np.nan
        thr = f7.shift(1).rolling(lookback_days, min_periods=min_history_days).quantile(quantile)
        out[sym] = (f7 > thr) & thr.notna()
    return pd.DataFrame(out, index=index).fillna(False).astype(bool)
