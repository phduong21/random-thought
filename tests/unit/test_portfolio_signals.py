"""S1 / S2 / P / S3 formulas by hand, and leakage of the portfolio weights (P17.1)."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from quant_trading.config import PortfolioConfig, load_config
from quant_trading.data.universe_pit import build_matrices
from quant_trading.strategies.portfolio import (
    PortfolioSignalModel,
    SignalInputs,
    funding_hot_matrix,
)
from tests.fixtures.portfolio import daily_frame, gbm, panel

CFG = load_config("configs/portfolio.yaml", PortfolioConfig)


def _model(p, sig=None, universe=None, hot=None):
    m = build_matrices(p)
    u = universe if universe is not None else pd.DataFrame(True, index=m.index, columns=m.symbols)
    return PortfolioSignalModel(sig or CFG.signals, SignalInputs(m, u, hot), CFG.constraints), m


def test_s1_score_and_inverse_vol_by_hand():
    n = 300
    up = daily_frame(100 * np.exp(np.linspace(0, 1, n)) * (1 + 0.01 * np.sin(np.arange(n))))
    down = daily_frame(100 * np.exp(np.linspace(0, -1, n)) * (1 + 0.01 * np.cos(np.arange(n))))
    mod, m = _model({"UP/USDT": up, "DN/USDT": down, "X/USDT": daily_frame(gbm(n, 4))})
    t = m.index[-1]
    raw, diag = mod.s1_raw(t, ["UP/USDT", "DN/USDT", "X/USDT"])
    assert diag["UP/USDT"]["s1_score"] == 1.0 and diag["DN/USDT"]["s1_score"] == 0.0
    assert "DN/USDT" not in raw
    c = m.close["X/USDT"]
    rs = [c.iloc[-1] / c.iloc[-1 - k] - 1 for k in (20, 60, 120)]
    assert diag["X/USDT"]["s1_score"] == pytest.approx(np.mean([x > 0 for x in rs]))
    r = c.pct_change().iloc[-60:]
    sig = r.std(ddof=1) * math.sqrt(365)
    if "X/USDT" in raw:
        assert raw["X/USDT"] == pytest.approx(diag["X/USDT"]["s1_score"] / sig)
    assert raw["UP/USDT"] == pytest.approx(1.0 / mod._sig(t, "UP/USDT"))


def test_s2_selects_top_fraction_with_positive_momentum():
    mod, m = _model(panel(12, 300, seed=5))
    t = m.index[-1]
    members = m.symbols
    raw, diag = mod.s2_raw(t, members)
    c = m.close
    mom = {s: c[s].iloc[-2] / c[s].iloc[-30] - 1 for s in members}
    order = sorted(members, key=lambda s: -mom[s])
    expect = [s for s in order[:3] if mom[s] > 0]  # max(3, ceil(0.2 * 12)) = 3
    assert sorted(raw) == sorted(expect)
    assert diag[order[0]]["s2_rank"] == 1


def test_sleeves_are_scaled_to_the_target_and_blended_by_risk_parity():
    mod, m = _model(panel(8, 400, seed=2))
    t = m.index[-1]
    members = m.symbols
    r1, _ = mod.s1_raw(t, members)
    r2, _ = mod.s2_raw(t, members)
    cov = mod.cov(t, sorted(set(r1) | set(r2)))
    for raw in (r1, r2):
        if raw:
            assert mod.vol(mod.scale(raw, cov), cov) == pytest.approx(CFG.signals.target_vol)
    w = mod.target(t, "P").weights
    assert all(0 < v <= CFG.constraints.max_weight_per_coin + 1e-12 for v in w.values())
    assert sum(w.values()) <= 1 + 1e-12
    if r1 and r2:
        w1, w2 = mod.scale(r1, cov), mod.scale(r2, cov)
        a = mod.vol(w2, cov) / (mod.vol(w1, cov) + mod.vol(w2, cov))
        assert a == pytest.approx(0.5)


def test_weights_never_read_after_t():
    p = panel(8, 500, seed=9)
    mod, m = _model(p)
    t = m.index[400]
    before = mod.target(t, "P")
    changed = {}
    for s, df in p.items():
        df = df.copy()
        late = df["close_time_utc"] > t
        df.loc[late, ["open", "high", "low", "close"]] *= np.linspace(0.3, 3, late.sum())[:, None]
        changed[s] = df
    after, _ = _model(changed)
    cut, _ = _model({s: df[df["close_time_utc"] <= t] for s, df in p.items()})
    for other in (after, cut):
        assert other.target(t, "P").weights == pytest.approx(before.weights)


def test_funding_overlay_timing_and_history_requirement():
    idx = pd.date_range("2020-01-02", periods=400, freq="D", tz="UTC")
    times = pd.date_range("2020-01-01 00:00:00.006", periods=1200, freq="8h", tz="UTC")
    rates = np.full(len(times), 0.0001)
    spike = 1100  # one high reading late in the sample
    rates[spike] = 0.01
    df = pd.DataFrame({"funding_time_utc": times, "funding_rate": rates})
    hot = funding_hot_matrix({"A/USDT": df}, idx, 7, 365, 0.9, 180)["A/USDT"]
    first_use = times[spike].ceil("D")
    assert not hot.loc[: first_use - pd.Timedelta(days=1)].any()
    assert hot.loc[first_use]
    assert hot.loc[first_use : first_use + pd.Timedelta(days=6)].all()
    assert not hot.loc[first_use + pd.Timedelta(days=7) :].any()
    # fewer than 180 days of history: never applied
    short = funding_hot_matrix({"A/USDT": df.iloc[:400]}, idx, 7, 365, 0.9, 180)["A/USDT"]
    assert not short.any()


def test_overlay_halves_flagged_weights():
    p = panel(6, 400, seed=3)
    m = build_matrices(p)
    hot = pd.DataFrame(True, index=m.index, columns=m.symbols)
    off, _ = _model(p)
    on, _ = _model(p, sig=CFG.signals.model_copy(update={"funding_overlay": True}), hot=hot)
    t = m.index[-1]
    a, b = off.target(t, "P").weights, on.target(t, "P").weights
    assert b == pytest.approx({s: v * 0.5 for s, v in a.items()})
