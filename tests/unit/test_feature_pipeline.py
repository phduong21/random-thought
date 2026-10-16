import json
from pathlib import Path

import numpy as np
import pandas as pd

from quant_trading.config import StrategyConfig, load_config
from quant_trading.features import indicators as ind
from quant_trading.features.feature_pipeline import (
    compute_features,
    export_features,
    feature_metadata,
    warmup_bars,
)
from tests.fixtures.synthetic import candles, random_walk_rows, single_segment

CONFIGS = Path(__file__).resolve().parents[2] / "configs" / "strategies"


def strat(name):
    return load_config(CONFIGS / f"{name}.yaml", StrategyConfig)


def test_warmup_is_five_times_longest_ema():
    assert warmup_bars(strat("trend_breakout_1h")) == 1000
    assert warmup_bars(strat("trend_breakout_4h")) == 500
    assert warmup_bars(strat("mean_reversion_1h")) == 1000
    assert warmup_bars(strat("mean_reversion_4h")) == 500


def test_metadata_reports_bars_and_hours():
    meta = feature_metadata(strat("trend_breakout_4h"))
    assert meta["warmup_hours"] == 2000
    bl = next(f for f in meta["features"] if f["name"] == "breakout_level")
    assert bl["bars"] == 20 and bl["approx_hours"] == 80


def test_trend_features_match_indicator_functions():
    s = strat("trend_breakout_4h")
    df = candles(random_walk_rows(800, "4h"), "4h")
    f = compute_features(df, s, single_segment(df))
    np.testing.assert_allclose(f["ema_slow"], ind.ema(df["close"], 100), equal_nan=True)
    np.testing.assert_allclose(f["breakout_level"], ind.prior_high(df["high"], 20), equal_nan=True)
    np.testing.assert_allclose(f["exit_channel_low"], ind.prior_low(df["low"], 10), equal_nan=True)


def test_mean_reversion_prev_columns_are_lagged():
    s = strat("mean_reversion_4h")
    df = candles(random_walk_rows(800, "4h"), "4h")
    f = compute_features(df, s, single_segment(df))
    np.testing.assert_allclose(f["rsi_prev"][1:], f["rsi"][:-1], equal_nan=True)
    np.testing.assert_allclose(f["close_prev"][1:], f["close"][:-1])
    np.testing.assert_allclose(f["ema_slow_lag"][5:], f["ema_slow"][:-5], equal_nan=True)


def test_features_ready_only_after_warmup_and_finite():
    s = strat("trend_breakout_4h")
    df = candles(random_walk_rows(800, "4h"), "4h")
    f = compute_features(df, s, single_segment(df))
    ready = f["features_ready"].to_numpy()
    assert not ready[:499].any()
    assert ready[499:].all()
    names = ["ema_fast", "ema_slow", "atr", "breakout_level", "exit_channel_low"]
    assert np.isfinite(f.loc[f["features_ready"], names].to_numpy()).all()


def test_non_finite_feature_blocks_readiness():
    s = strat("trend_breakout_4h")
    rows = random_walk_rows(800, "4h")
    rows[700][2] = np.nan  # corrupt a high -> prior_high NaN for the following window
    df = candles(rows, "4h")
    f = compute_features(df, s, single_segment(df))
    assert not f.loc[701:720, "features_ready"].any()


def test_indicators_restart_in_each_segment():
    s = strat("trend_breakout_4h")
    df = candles(random_walk_rows(1500, "4h"), "4h")
    opens = df["open_time_utc"]
    segs = [(opens[0], opens[699]), (opens[700], opens[1499])]
    f = compute_features(df, s, segs)
    assert f.loc[700, "bar_in_segment"] == 0
    assert np.isnan(f.loc[700, "ema_slow"])  # restarts, no carry-over
    assert not f.loc[700:1198, "features_ready"].any()
    assert f.loc[1199:, "features_ready"].all()
    second = compute_features(df.iloc[700:], s, [segs[1]])
    np.testing.assert_allclose(f["ema_slow"][700:], second["ema_slow"], equal_nan=True)


def test_after_gap_flag_marks_bar_following_missing_bar():
    s = strat("trend_breakout_4h")
    rows = random_walk_rows(600, "4h")
    del rows[550]
    df = candles(rows, "4h")
    f = compute_features(df, s, single_segment(df))
    assert f["after_gap"].sum() == 1
    assert f.loc[550, "after_gap"]  # the row after the missing bar


def test_export_writes_parquet_and_metadata(tmp_path):
    s = strat("mean_reversion_1h")
    df = candles(random_walk_rows(1200, "1h"), "1h")
    f = compute_features(df, s, single_segment(df))
    path = export_features(f, s, tmp_path / "features" / "x.parquet")
    back = pd.read_parquet(path)
    assert list(back.columns) == list(f.columns)
    meta = json.loads(path.with_suffix(".meta.json").read_text())
    assert meta["timeframe"] == "1h" and meta["warmup_bars"] == 1000
