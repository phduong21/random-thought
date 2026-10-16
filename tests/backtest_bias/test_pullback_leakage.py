"""Strategy C leakage (PROGRESS P14.2): future 1h bars and the forming 4h bar never change the
past; a 1h decision sees a 4h candle only after it closed."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quant_trading.config import StrategyConfig, load_config
from quant_trading.features.feature_pipeline import compute_features
from tests.fixtures.project import hourly_rows, to_4h
from tests.fixtures.synthetic import candles, single_segment

CFG = Path(__file__).resolve().parents[2] / "configs" / "strategies" / "trend_pullback_1h.yaml"
H = pd.Timedelta(hours=1)


@pytest.fixture(scope="module")
def setup():
    cfg = load_config(CFG, StrategyConfig)
    rows = hourly_rows(24 * 130, seed=21)
    return cfg, rows


def feats(cfg, rows):
    c1, c4 = candles(rows, "1h"), candles(to_4h(rows), "4h")
    return compute_features(c1, cfg, single_segment(c1), htf_candles=c4)


def test_mutating_future_1h_bars_never_changes_earlier_rows(setup):
    cfg, rows = setup
    base = feats(cfg, rows)
    rng = np.random.default_rng(1)
    for k in rng.choice(np.arange(2400, 3000), size=8, replace=False):
        k = int(k - k % 4)  # start of a 4h bucket, so the 4h bar containing k is in the future
        mut = [list(r) for r in rows]
        for r in mut[k:]:
            r[1] *= 2.0
            r[2] *= 3.0
            r[3] *= 1.5
            r[4] *= 2.0
        out = feats(cfg, mut)
        pd.testing.assert_frame_equal(base.iloc[:k], out.iloc[:k])


def test_1h_decision_sees_4h_bar_only_after_its_close(setup):
    cfg, rows = setup
    f = feats(cfg, rows)
    c4 = candles(to_4h(rows), "4h")
    k = 600
    close4 = c4["close_time_utc"].iloc[k]
    before = f.index[f["close_time_utc"] == close4 - H][0]
    at = f.index[f["close_time_utc"] == close4][0]
    assert f.loc[before, "htf_close"] == c4["close"].iloc[k - 1]
    assert f.loc[at, "htf_close"] == c4["close"].iloc[k]
