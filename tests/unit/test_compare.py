import numpy as np
import pandas as pd
import pytest

from quant_trading.evaluation.compare import return_correlation


def _eq(returns, start="2024-01-01"):
    idx = pd.date_range(start, periods=len(returns) + 1, freq="D", tz="UTC")
    return pd.Series(1000 * np.cumprod(np.r_[1.0, 1 + np.asarray(returns)]), index=idx)


def test_identical_series_correlate_perfectly():
    r = np.random.default_rng(0).normal(0, 0.01, 50)
    out = return_correlation(_eq(r), _eq(r))
    assert out["daily_return_correlation"] == pytest.approx(1.0)
    assert out["common_days"] == 50


def test_opposite_series_and_flat_series():
    r = np.random.default_rng(1).normal(0, 0.01, 50)
    assert return_correlation(_eq(r), _eq(-r))["daily_return_correlation"] == pytest.approx(
        -1.0, abs=1e-3
    )
    flat = return_correlation(_eq(r), _eq(np.zeros(50)))
    assert flat["daily_return_correlation"] is None  # undefined, not zero
    assert flat["active_days_b"] == 0
