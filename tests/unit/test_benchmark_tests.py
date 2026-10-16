"""Measurement tools of PROGRESS D-10 priority 1 (P13.2-P13.3): random-entry benchmark,
cash with yield, monthly block bootstrap."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quant_trading.config import StrategyConfig, load_config
from quant_trading.decision.models import ReasonCode
from quant_trading.evaluation.benchmark_tests import (
    RAND_COL,
    RandomEntryTrend,
    block_bootstrap,
    cash_views,
    interpret,
    percentile,
)

A4H = Path(__file__).resolve().parents[2] / "configs" / "strategies" / "trend_breakout_4h.yaml"


def row(**kw):
    base = {
        "close": 110.0,
        "ema_fast": 105.0,
        "ema_slow": 100.0,
        "breakout_level": 200.0,  # far above: Strategy A itself would NOT enter
        "atr": 2.0,
        "exit_channel_low": 101.0,
        RAND_COL: 0.01,
    }
    base.update(kw)
    return base


def test_random_entry_replaces_only_the_breakout_with_a_draw():
    s = RandomEntryTrend(load_config(A4H, StrategyConfig), probability=0.05)
    ev = s.evaluate_entry(row())
    assert ev.candidate and ev.reasons == [ReasonCode.TREND_FILTER_PASSED]
    assert "close_above_breakout_level" not in ev.rule_results
    assert not s.evaluate_entry(row(**{RAND_COL: 0.5})).candidate  # draw fails
    assert not s.evaluate_entry(row(close=99.0)).candidate  # trend filter still applies
    assert not s.evaluate_entry(row(ema_fast=99.0)).candidate
    # A's gap rule is kept; the breakout-level open check is not (no breakout level)
    assert s.check_entry_at_open(row(), 111.0).ok
    gap = s.check_entry_at_open(row(), 111.5)
    assert not gap.ok and gap.reason == ReasonCode.ENTRY_GAP_TOO_LARGE
    # exits and stop are Strategy A's
    assert s.stop_distance(row()) == 4.0
    assert s.evaluate_exit(row(close=100.5), 3).reasons == [ReasonCode.DONCHIAN_EXIT]


def test_percentile_and_verdict():
    sample = np.arange(100, dtype=float)
    assert percentile(95.0, sample) == pytest.approx(95.5)
    assert percentile(1000.0, sample) == 100.0
    assert interpret(96) == "ENTRY_HAS_VALUE"
    assert interpret(80) == "WEAK_INCONCLUSIVE"
    assert interpret(50) == "NO_EVIDENCE_OVER_RANDOM"
    assert interpret(float("nan")) == "NO_DATA"


def test_block_bootstrap_resamples_whole_months():
    trades = pd.DataFrame(
        {
            "exit_time_utc": ["2024-01-03", "2024-01-20", "2024-02-02", "2024-03-09"],
            "net_pnl": [10.0, -4.0, -1.0, 7.0],
        }
    )
    out = block_bootstrap(trades, samples=2000, seed=1)
    assert out["months"] == 3 and out["trades"] == 4
    assert out["mean_net_pnl"] == pytest.approx(3.0)
    assert 0.0 < out["prob_mean_le_zero"] < 0.5
    # only losing months -> certainly <= 0
    losing = block_bootstrap(trades.assign(net_pnl=-1.0), samples=100, seed=1)
    assert losing["prob_mean_le_zero"] == 1.0
    assert block_bootstrap(trades.iloc[0:0], 10, 1)["prob_mean_le_zero"] is None


def test_cash_views_two_ways():
    t = pd.date_range("2024-01-01", periods=366, freq="D", tz="UTC")
    curve = pd.DataFrame(
        {"close_time_utc": t, "equity": np.linspace(10_000, 10_200, 366), "cash": 9_000.0}
    )
    (r0,) = cash_views(curve, t[0], t[-1], 10_000, [0.0])
    assert r0["strategy_return"] == pytest.approx(0.02)
    assert r0["cash_only_return"] == 0 and r0["b_excess_vs_cash"] == pytest.approx(0.02)
    (r4,) = cash_views(curve, t[0], t[-1], 10_000, [0.04])
    years = r4["years"]
    assert r4["cash_only_return"] == pytest.approx(1.04**years - 1, rel=1e-3)
    assert r4["a_excess_vs_cash"] == pytest.approx(0.02 - (1.04**years - 1), rel=1e-3)
    # (b): 9,000 idle USDT earn ~4% for ~1 year -> ~+3.6% on 10,000 of equity
    assert r4["strategy_plus_idle_yield"] == pytest.approx(0.02 + 0.036, abs=0.002)


def test_random_twin_of_strategy_c_keeps_regime_gap_stop_and_exits():
    from quant_trading.evaluation.benchmark_tests import RandomEntryPullback, make_random

    cfg = load_config(A4H.parent / "trend_pullback_1h.yaml", StrategyConfig)
    s = make_random(cfg, 0.05)
    assert isinstance(s, RandomEntryPullback)
    r = {
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.5,
        "atr": 2.0,
        "rsi_min_setup": 80.0,  # no oversold setup: C itself would not enter
        "high_prev": 105.0,  # no reversal either
        "exit_channel_low": 95.0,
        "htf_close": 110.0,
        "htf_ema_fast": 105.0,
        "htf_ema_slow": 100.0,
        RAND_COL: 0.01,
    }
    assert s.evaluate_entry(r).candidate
    assert not s.evaluate_entry({**r, RAND_COL: 0.9}).candidate
    assert not s.evaluate_entry({**r, "htf_close": 99.0}).candidate  # 4h regime still required
    assert s.check_entry_at_open(r, 98.0).ok  # C's "open <= low" trigger rule is not applied
    assert not s.check_entry_at_open(r, 101.6).ok  # gap rule kept
    assert s.stop_distance(r) == 4.0
    assert s.evaluate_exit({**r, "close": 94.0}, 3).reasons == [ReasonCode.DONCHIAN_EXIT]
