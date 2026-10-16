"""Leakage regression tests for the feature pipeline (STRATEGY_SPEC 12.4)."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quant_trading.config import StrategyConfig, load_config
from quant_trading.features.feature_pipeline import compute_features
from tests.fixtures.synthetic import candles, random_walk_rows, single_segment

CONFIGS = Path(__file__).resolve().parents[2] / "configs" / "strategies"
STRATS = ["trend_breakout_1h", "trend_breakout_4h", "mean_reversion_1h", "mean_reversion_4h"]
N = 1400
CUT = 1100


def _features(rows, strat, tf):
    df = candles(rows, tf)
    return compute_features(df, strat, single_segment(df))


@pytest.mark.parametrize("name", STRATS)
def test_future_spike_does_not_change_past_features(name):
    strat = load_config(CONFIGS / f"{name}.yaml", StrategyConfig)
    tf = strat.timeframe
    rows = random_walk_rows(N, tf, seed=7)
    base = _features(rows, strat, tf)
    spiked = [list(r) for r in rows]
    for r in spiked[CUT:]:
        r[1] *= 5
        r[2] *= 6
        r[3] *= 4
        r[4] *= 5
    spiked_f = _features(spiked, strat, tf)
    pd.testing.assert_frame_equal(base.iloc[:CUT], spiked_f.iloc[:CUT])


@pytest.mark.parametrize("name", STRATS)
def test_appending_future_bars_does_not_change_past_features(name):
    strat = load_config(CONFIGS / f"{name}.yaml", StrategyConfig)
    tf = strat.timeframe
    rows = random_walk_rows(N, tf, seed=3)
    short = _features(rows[:CUT], strat, tf)
    full = _features(rows, strat, tf)
    # segment bounds differ (single_segment of a longer frame) but must not affect the past
    pd.testing.assert_frame_equal(short, full.iloc[:CUT])


def test_mutating_future_candles_one_by_one_never_changes_earlier_rows():
    strat = load_config(CONFIGS / "trend_breakout_4h.yaml", StrategyConfig)
    rows = random_walk_rows(700, "4h", seed=11)
    base = _features(rows, strat, "4h")
    rng = np.random.default_rng(0)
    for k in rng.choice(np.arange(520, 700), size=15, replace=False):
        mutated = [list(r) for r in rows]
        mutated[k][2] *= 3.0  # high
        mutated[k][4] *= 2.0  # close
        mutated[k][1] *= 2.0  # open
        out = _features(mutated, strat, "4h")
        pd.testing.assert_frame_equal(base.iloc[:k], out.iloc[:k])
