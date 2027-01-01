"""DSR, PBO/CSCV, weekly block bootstrap, random portfolios and the gate labels (P16.3-P16.4)."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from quant_trading.backtest.costs import LiquidityCostModel
from quant_trading.backtest.rebalance import RebalanceSettings
from quant_trading.config import PortfolioConfig, load_config
from quant_trading.data.universe_pit import adv30, build_matrices, rebalance_dates
from quant_trading.evaluation.overfitting import (
    deflated_sharpe,
    deflated_sharpe_of,
    expected_max_sharpe,
    moments,
    pbo_cscv,
    sharpe,
    weekly_block_bootstrap,
)
from quant_trading.evaluation.portfolio_benchmarks import (
    RandomSetup,
    capped_dirichlet,
    equal_weight_fn,
    run_many,
)
from quant_trading.evaluation.portfolio_eval import apply_gates
from tests.fixtures.portfolio import panel


def test_sharpe_by_hand():
    r = np.array([0.01, -0.005, 0.02, 0.0])
    assert sharpe(r) == pytest.approx(r.mean() / r.std(ddof=1) * math.sqrt(365))
    assert sharpe(np.zeros(5)) is None


def test_deflated_sharpe_matches_the_paper_example():
    # Bailey & Lopez de Prado (2014): annual SR 2.5, 1250 daily obs, skew -3, kurtosis 10,
    # variance of annual SR across 100 trials 0.5 -> SR0 = 0.1132, DSR = 0.9004
    out = deflated_sharpe(2.5 / math.sqrt(250), 0.5 / 250, 100, 1250, -3.0, 10.0)
    assert out["sr0_expected_max"] == pytest.approx(0.1132, abs=1e-4)
    assert out["dsr"] == pytest.approx(0.9004, abs=1e-4)
    assert expected_max_sharpe(0.01, 1) == 0.0


def test_dsr_penalises_more_trials_and_moments_of_a_normal():
    rng = np.random.default_rng(0)
    r = rng.normal(0.001, 0.02, 2000)
    s, k = moments(r)
    assert abs(s) < 0.2 and abs(k - 3) < 0.3
    few = deflated_sharpe_of(r, [1.0, 0.5, 1.5], 3)["dsr"]
    many = deflated_sharpe_of(r, [1.0, 0.5, 1.5], 300)["dsr"]
    assert many < few


def test_pbo_is_about_half_on_noise_and_zero_with_a_real_signal():
    pbos = []
    for seed in range(12):
        m = np.random.default_rng(seed).normal(0, 0.01, (800, 10))
        pbos.append(pbo_cscv(m, 8)["pbo"])
    assert 0.3 < np.mean(pbos) < 0.7
    m = np.random.default_rng(1).normal(0, 0.01, (800, 10))
    m[:, 4] += 0.004
    assert pbo_cscv(m, 8)["pbo"] == 0.0
    with pytest.raises(ValueError):
        pbo_cscv(m, 7)


def test_weekly_block_bootstrap_is_seeded_and_directional():
    idx = pd.date_range("2020-01-06", periods=700, freq="D", tz="UTC")
    rng = np.random.default_rng(3)
    good = pd.Series(rng.normal(0.003, 0.02, 700), index=idx)
    bad = pd.Series(rng.normal(-0.001, 0.02, 700), index=idx)
    a = weekly_block_bootstrap(good, bad, 500, 7)
    assert a == weekly_block_bootstrap(good, bad, 500, 7)
    assert a["weeks"] == 100 and a["prob_le_zero"] < 0.05
    assert weekly_block_bootstrap(bad, good, 500, 7)["prob_le_zero"] > 0.95


def test_capped_dirichlet():
    rng = np.random.default_rng(0)
    for n in (4, 10):
        w = capped_dirichlet(rng, n, 0.6, 0.25)
        assert w.sum() == pytest.approx(0.6) and (w <= 0.25 + 1e-9).all()
    assert capped_dirichlet(rng, 2, 0.9, 0.25).tolist() == [0.25, 0.25]


def _setup():
    m = build_matrices(panel(6, 400))
    u = pd.DataFrame(True, index=m.index, columns=m.symbols)
    return RandomSetup(
        m=m,
        adv=adv30(m, 30),
        universe=u,
        dates=rebalance_dates(m.index, "weekly"),
        start=m.index[100],
        end=m.index[-1],
        settings=RebalanceSettings(10_000.0, 0.25, 1.0, 0.02, 5.0, 0.25),
        costs=LiquidityCostModel(0.001, 0.0005, 0.001, 0.005),
        exposure=0.5,
    )


def test_random_portfolios_identical_sequential_and_parallel():
    s = _setup()
    a = run_many(s, 0.5, [0, 1, 2, 3], workers=1)
    b = run_many(s, 0.5, [0, 1, 2, 3], workers=2)
    assert a == b
    assert len({x["sharpe"] for x in a}) == 4
    lazy = run_many(s, 0.05, [0, 1, 2], workers=1)
    busy = run_many(s, 1.0, [0, 1, 2], workers=1)
    assert np.mean([x["turnover_per_year"] for x in lazy]) < np.mean(
        [x["turnover_per_year"] for x in busy]
    )


def test_equal_weight_benchmark():
    s = _setup()
    t = s.m.index[200]
    w = equal_weight_fn(s.universe)(t).weights
    assert w == {k: pytest.approx(1 / 6) for k in s.m.symbols}


GATES = load_config("configs/portfolio.yaml", PortfolioConfig).gates


def _ev(**kw):
    ev = {
        "rebalances": 100,
        "dsr": {"dsr": 0.97, "n_trials": 36},
        "pbo": {"pbo": 0.1},
        "sharpe": 1.5,
        "benchmark_sharpe": 1.0,
        "sharpe_diff_bootstrap": {"prob_le_zero": 0.05},
        "max_drawdown": -0.15,
        "benchmark_max_drawdown": -0.5,
        "cost_share_of_gross": 0.1,
        "random_percentile": 95.0,
        "regimes": {
            "bull_months": 5,
            "bear_months": 4,
            "p_bull_mean": 0.10,
            "b_bull_mean": 0.15,
            "p_bear_mean": -0.02,
            "b_bear_mean": -0.10,
        },
        "survivorship_sharpe_gap": 0.2,
    }
    ev.update(kw)
    return ev


def test_gate_labels():
    assert apply_gates(GATES, _ev())["label"] == "PAPER_CANDIDATE"
    for bad in (
        {"dsr": {"dsr": 0.9, "n_trials": 36}},
        {"pbo": {"pbo": 0.25}},
        {"sharpe": 0.9},
        {"sharpe_diff_bootstrap": {"prob_le_zero": 0.2}},
        {"max_drawdown": -0.36, "benchmark_max_drawdown": -0.9},
        {"max_drawdown": -0.31},  # > 60% of the 50% equal-weight drawdown
        {"cost_share_of_gross": 0.25},
        {"cost_share_of_gross": None},
        {"random_percentile": 80.0},
    ):
        g = apply_gates(GATES, _ev(**bad))
        assert g["label"] == "REJECTED", bad
    reg = _ev()["regimes"] | {"p_bull_mean": 0.02}
    assert apply_gates(GATES, _ev(regimes=reg))["label"] == "REJECTED"
    reg = _ev()["regimes"] | {"p_bear_mean": -0.12}
    assert apply_gates(GATES, _ev(regimes=reg))["label"] == "REJECTED"
    assert apply_gates(GATES, _ev(survivorship_sharpe_gap=0.6))["label"] == "INSUFFICIENT_EVIDENCE"
    assert apply_gates(GATES, _ev(rebalances=10))["label"] == "INSUFFICIENT_EVIDENCE"
