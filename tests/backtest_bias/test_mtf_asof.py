"""Higher-timeframe as-of join must never expose an unfinished 4h candle (STRATEGY_SPEC 9,
12.3 #10)."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quant_trading.config import StrategyConfig, load_config
from quant_trading.features.feature_pipeline import compute_features, htf_asof, warmup_bars
from quant_trading.strategies import build_strategy
from tests.fixtures.project import hourly_rows, to_4h
from tests.fixtures.synthetic import candles

CFG = Path(__file__).resolve().parents[2] / "configs" / "strategies" / "trend_breakout_mtf_1h.yaml"
H = pd.Timedelta(hours=1)


@pytest.fixture(scope="module")
def data():
    r1 = hourly_rows(24 * 200, seed=5)
    return candles(r1, "1h"), candles(to_4h(r1), "4h")


def test_1h_decision_sees_4h_candle_only_after_its_close(data):
    c1, c4 = data
    seg4 = [(c4["open_time_utc"].min(), c4["open_time_utc"].max())]
    out = htf_asof(c1, c4, "4h", 20, 100, seg4)
    k = 150  # some 4h bar
    open4, close4 = c4["open_time_utc"].iloc[k], c4["close_time_utc"].iloc[k]
    before = c1.index[c1["close_time_utc"] == close4 - H][0]  # 1h decision at close4 - 1h
    at = c1.index[c1["close_time_utc"] == close4][0]
    assert out.loc[before, "htf_close_time_utc"] == open4  # previous 4h bar (closes at open4)
    assert out.loc[at, "htf_close_time_utc"] == close4
    assert out.loc[at, "htf_close"] == c4["close"].iloc[k]
    assert out.loc[before, "htf_close"] == c4["close"].iloc[k - 1]


def test_changing_forming_4h_candle_does_not_change_earlier_1h_features(data):
    c1, c4 = data
    strat = load_config(CFG, StrategyConfig)
    base = compute_features(
        c1, strat, [(c1["open_time_utc"].min(), c1["open_time_utc"].max())], htf_candles=c4
    )
    k = 300
    close4 = c4["close_time_utc"].iloc[k]
    c4m = c4.copy()
    c4m.loc[k, ["open", "high", "low", "close"]] *= 5
    mod = compute_features(
        c1, strat, [(c1["open_time_utc"].min(), c1["open_time_utc"].max())], htf_candles=c4m
    )
    earlier = base["close_time_utc"] < close4
    pd.testing.assert_frame_equal(base[earlier], mod[earlier])
    assert not base.loc[~earlier, "htf_close"].equals(mod.loc[~earlier, "htf_close"])


def test_missing_4h_candle_makes_htf_stale_and_blocks_entry(data):
    c1, c4 = data
    k = 400
    gap_close = c4["close_time_utc"].iloc[k]
    c4g = c4.drop(index=k).reset_index(drop=True)
    seg4 = [(c4g["open_time_utc"].min(), c4g["open_time_utc"].max())]
    out = htf_asof(c1, c4g, "4h", 20, 100, seg4)
    i = c1.index[c1["close_time_utc"] == gap_close][0]
    assert np.isnan(out.loc[i, "htf_close"])  # the 4h bar that should be visible is missing
    strat = build_strategy(load_config(CFG, StrategyConfig))
    row = {
        "close": 1e9,
        "ema_fast": 2,
        "ema_slow": 1,
        "breakout_level": 0,
        "atr": 1,
        "htf_close": np.nan,
        "htf_ema_fast": 1,
        "htf_ema_slow": 1,
    }
    ev = strat.evaluate_entry(row)
    assert not ev.candidate and ev.rule_results["htf_data_available"] is False


def test_htf_filter_rules():
    strat = build_strategy(load_config(CFG, StrategyConfig))
    ok = {
        "close": 105,
        "ema_fast": 101,
        "ema_slow": 100,
        "breakout_level": 104,
        "atr": 2,
        "htf_close": 50,
        "htf_ema_fast": 49,
        "htf_ema_slow": 48,
    }
    assert strat.evaluate_entry(ok).candidate
    assert not strat.evaluate_entry({**ok, "htf_close": 47}).candidate
    assert not strat.evaluate_entry({**ok, "htf_ema_fast": 47.5}).candidate
    assert strat.name == "trend_breakout_mtf" and strat.version == "0.1.0"


def test_mtf_warmup_covers_htf_slow_ema():
    strat = load_config(CFG, StrategyConfig)
    assert warmup_bars(strat) == 5 * 100 * 4  # 2000 1h bars = 5 x 4h EMA(100)


def test_htf_must_be_higher_than_decision_timeframe():
    from quant_trading.config import ConfigError, load_yaml, parse_config

    d = load_yaml(CFG)
    d["parameters"]["htf_timeframe"] = "4h"
    d["timeframe"] = "4h"
    with pytest.raises(ConfigError, match="higher"):
        parse_config(d, StrategyConfig)
