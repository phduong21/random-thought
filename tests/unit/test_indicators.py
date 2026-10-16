"""Indicator values against small hand-computed examples (STRATEGY_SPEC 3.2, requirements 6.3)."""

import math

import numpy as np
import pandas as pd
import pytest

from quant_trading.features.indicators import (
    atr,
    bollinger,
    ema,
    prior_high,
    prior_low,
    rsi,
    true_range,
)


def s(values):
    return pd.Series(values, dtype="float64")


def assert_series(actual, expected):
    np.testing.assert_allclose(actual.to_numpy(), np.array(expected, dtype=float), equal_nan=True)


# --- EMA ---------------------------------------------------------------------------------


def test_ema_hand_computed():
    # alpha = 2/(3+1) = 0.5, seeded with first value: 1, 1.5, 2.25, 3.125, 4.0625
    assert_series(ema(s([1, 2, 3, 4, 5]), 3), [np.nan, np.nan, 2.25, 3.125, 4.0625])


def test_ema_constant_series_is_constant():
    assert_series(ema(s([7.0] * 6), 3)[2:], [7.0] * 4)


def test_ema_rejects_bad_period():
    with pytest.raises(ValueError):
        ema(s([1, 2]), 0)


# --- True range / ATR --------------------------------------------------------------------

HIGH = [10, 11, 15, 12]
LOW = [8, 9, 13, 7]
CLOSE = [9, 10, 14, 8]


def test_true_range_uses_previous_close_and_is_undefined_at_start():
    # t1: max(2, |11-9|, |9-9|) = 2; t2: max(2, |15-10|, |13-10|) = 5
    # t3: max(5, |12-14|, |7-14|) = 7
    assert_series(true_range(s(HIGH), s(LOW), s(CLOSE)), [np.nan, 2, 5, 7])


def test_atr_wilder_hand_computed():
    # first ATR at row n=2: mean(TR1, TR2) = 3.5; then (3.5*1 + 7)/2 = 5.25
    assert_series(atr(s(HIGH), s(LOW), s(CLOSE), 2), [np.nan, np.nan, 3.5, 5.25])


def test_atr_too_short_is_all_nan():
    assert atr(s(HIGH[:2]), s(LOW[:2]), s(CLOSE[:2]), 2).isna().all()


# --- RSI ---------------------------------------------------------------------------------


def test_rsi_wilder_hand_computed():
    # deltas 1,-1,2,0; first avg (n=2): gain .5, loss .5 -> 50
    # t3: gain (0.5+2)/2 = 1.25, loss 0.25 -> RS 5 -> 83.333; t4: 0.625 / 0.125 -> 83.333
    out = rsi(s([10, 11, 10, 12, 12]), 2)
    assert_series(out, [np.nan, np.nan, 50.0, 100 - 100 / 6, 100 - 100 / 6])


def test_rsi_zero_loss_is_100():
    assert_series(rsi(s([1, 2, 3, 4]), 2), [np.nan, np.nan, 100.0, 100.0])


def test_rsi_flat_is_50():
    assert_series(rsi(s([5, 5, 5, 5]), 2), [np.nan, np.nan, 50.0, 50.0])


def test_rsi_zero_gain_is_0():
    assert_series(rsi(s([4, 3, 2, 1]), 2), [np.nan, np.nan, 0.0, 0.0])


def test_rsi_bounded():
    rng = np.random.default_rng(0)
    out = rsi(s(100 + rng.normal(0, 1, 500).cumsum()), 14).dropna()
    assert ((out >= 0) & (out <= 100)).all()


# --- Bollinger ---------------------------------------------------------------------------


def test_bollinger_population_std():
    bb = bollinger(s([1, 2, 3, 4]), 3, 2.0)
    sd = math.sqrt(2 / 3)  # ddof=0 over (1,2,3)
    assert_series(bb["bb_middle"], [np.nan, np.nan, 2.0, 3.0])
    assert_series(bb["bb_upper"], [np.nan, np.nan, 2 + 2 * sd, 3 + 2 * sd])
    assert_series(bb["bb_lower"], [np.nan, np.nan, 2 - 2 * sd, 3 - 2 * sd])


# --- Donchian ----------------------------------------------------------------------------


def test_prior_high_and_low_exclude_current_bar():
    assert_series(prior_high(s([1, 5, 3, 4, 2]), 2), [np.nan, np.nan, 5, 5, 4])
    assert_series(prior_low(s([5, 1, 3, 2, 4]), 2), [np.nan, np.nan, 1, 1, 2])


def test_changing_current_high_does_not_change_its_threshold():
    highs = [1.0, 5.0, 3.0, 4.0, 2.0]
    base = prior_high(s(highs), 3)
    for t in range(len(highs)):
        mutated = list(highs)
        mutated[t] = 1_000.0
        out = prior_high(s(mutated), 3)
        # threshold at t (and before) must be unchanged
        assert_series(out[: t + 1], base[: t + 1].to_numpy())


# --- causality of every indicator --------------------------------------------------------


def test_all_indicators_are_causal():
    rng = np.random.default_rng(1)
    n = 300
    close = 100 + rng.normal(0, 1, n).cumsum()
    high = close + rng.uniform(0, 1, n)
    low = close - rng.uniform(0, 1, n)
    df = pd.DataFrame({"high": high, "low": low, "close": close})

    def compute(d):
        return pd.concat(
            [
                ema(d["close"], 20).rename("ema"),
                atr(d["high"], d["low"], d["close"], 14).rename("atr"),
                rsi(d["close"], 14).rename("rsi"),
                bollinger(d["close"], 20, 2.0),
                prior_high(d["high"], 24).rename("ph"),
                prior_low(d["low"], 12).rename("pl"),
            ],
            axis=1,
        )

    full = compute(df)
    cut = 200
    future_spike = df.copy()
    future_spike.loc[cut:, ["high", "close"]] *= 10
    future_spike.loc[cut:, "low"] *= 0.1
    spiked = compute(future_spike)
    truncated = compute(df.iloc[:cut])
    pd.testing.assert_frame_equal(full.iloc[:cut], spiked.iloc[:cut])
    pd.testing.assert_frame_equal(full.iloc[:cut], truncated)
