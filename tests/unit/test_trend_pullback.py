"""Strategy C trend_pullback v0.1.0 rules (PROGRESS D-11, P14.2)."""

from pathlib import Path

import numpy as np
import pytest

from quant_trading.config import ConfigError, StrategyConfig, load_config, parse_config
from quant_trading.decision.models import ReasonCode
from quant_trading.features.feature_pipeline import compute_features, warmup_bars
from quant_trading.strategies import build_strategy
from tests.fixtures.project import hourly_rows, to_4h
from tests.fixtures.synthetic import candles, single_segment

CFG = Path(__file__).resolve().parents[2] / "configs" / "strategies" / "trend_pullback_1h.yaml"


@pytest.fixture(scope="module")
def strat():
    return build_strategy(load_config(CFG, StrategyConfig))


def row(**kw):
    base = {
        "open": 100.0,
        "high": 103.0,
        "low": 99.0,
        "close": 102.0,
        "atr": 2.0,
        "rsi": 40.0,
        "rsi_min_setup": 10.0,
        "high_prev": 101.0,
        "exit_channel_low": 95.0,
        "htf_close": 110.0,
        "htf_ema_fast": 105.0,
        "htf_ema_slow": 100.0,
    }
    base.update(kw)
    return base


def test_config_is_the_predeclared_baseline():
    cfg = load_config(CFG, StrategyConfig)
    p = cfg.parameters
    assert (cfg.name, cfg.version, cfg.timeframe) == ("trend_pullback", "0.2.0", "1h")
    assert (p.htf_timeframe, p.htf_ema_fast_period, p.htf_ema_slow_period) == ("4h", 20, 100)
    assert (p.rsi_period, p.rsi_oversold, p.setup_window) == (3, 15, 3)
    assert (p.atr_period, p.max_entry_gap_atr, p.initial_stop_atr_multiple) == (14, 0.5, 2.0)
    assert (p.exit_channel_lookback, p.max_holding_bars, p.cooldown_after_stop_bars) == (12, 240, 3)
    assert len(cfg.symbols) == 14 and "LUNA/USDT" not in cfg.symbols
    assert warmup_bars(cfg) == 2000  # 5 x EMA100 on 4h = 500 4h bars = 2000 1h bars


def test_htf_must_be_higher_than_decision_timeframe():
    data = load_config(CFG, StrategyConfig).model_dump(mode="json")
    data["timeframe"] = "4h"
    with pytest.raises(ConfigError):
        parse_config(data, StrategyConfig)


def test_entry_needs_regime_setup_and_reversal(strat):
    ok = strat.evaluate_entry(row())
    assert ok.candidate
    assert ok.reasons == [
        ReasonCode.HTF_REGIME_PASSED,
        ReasonCode.PULLBACK_SETUP_CONFIRMED,
        ReasonCode.REVERSAL_CONFIRMED,
    ]
    for broken, rule in [
        ({"htf_close": 99.0}, "htf_close_above_ema_slow"),
        ({"htf_ema_fast": 99.0}, "htf_ema_fast_above_ema_slow"),
        ({"rsi_min_setup": 15.01}, "oversold_setup"),
        ({"close": 101.0}, "close_above_prev_high"),  # not strictly above the prior high
        ({"open": 102.5}, "close_above_open"),  # red bar
    ]:
        ev = strat.evaluate_entry(row(**broken))
        assert not ev.candidate and ev.rule_results[rule] is False and ev.reasons == []
    assert strat.evaluate_entry(row(rsi_min_setup=15.0)).candidate  # threshold inclusive


def test_missing_or_stale_4h_context_blocks_entry(strat):
    ev = strat.evaluate_entry(row(htf_close=float("nan")))
    assert not ev.candidate and ev.rule_results["features_finite"] is False


def test_next_open_checks(strat):
    sig = row()  # close 102, atr 2 -> max open 103; signal low 99
    assert strat.check_entry_at_open(sig, 102.5).ok
    gap = strat.check_entry_at_open(sig, 103.01)
    assert not gap.ok and gap.reason == ReasonCode.ENTRY_GAP_TOO_LARGE
    failed = strat.check_entry_at_open(sig, 99.0)
    assert not failed.ok and failed.reason == ReasonCode.PULLBACK_TRIGGER_FAILED_AT_NEXT_OPEN
    assert strat.stop_distance(sig) == 4.0


def test_exits_merge_reasons_and_count_the_entry_bar_as_one(strat):
    assert not strat.evaluate_exit(row(), 1).exit
    ch = strat.evaluate_exit(row(close=94.0), 5)
    assert ch.reasons == [ReasonCode.DONCHIAN_EXIT]
    reg = strat.evaluate_exit(row(htf_close=99.0), 5)
    assert reg.reasons == [ReasonCode.HTF_REGIME_EXIT]
    assert not strat.evaluate_exit(row(), 239).exit
    t = strat.evaluate_exit(row(), 240)
    assert t.reasons == [ReasonCode.MAX_HOLDING_PERIOD]
    allr = strat.evaluate_exit(row(close=94.0, htf_close=99.0), 240)
    assert allr.reasons == [
        ReasonCode.DONCHIAN_EXIT,
        ReasonCode.HTF_REGIME_EXIT,
        ReasonCode.MAX_HOLDING_PERIOD,
    ]
    # missing 4h data never forces an exit by itself
    assert not strat.evaluate_exit(row(htf_close=float("nan")), 5).exit


def test_features_match_hand_computation():
    cfg = load_config(CFG, StrategyConfig)
    r1 = hourly_rows(24 * 120, seed=8)
    c1, c4 = candles(r1, "1h"), candles(to_4h(r1), "4h")
    f = compute_features(c1, cfg, single_segment(c1), htf_candles=c4)
    i = 2500
    assert f["rsi_min_setup"].iloc[i] == pytest.approx(f["rsi"].iloc[i - 3 : i].min())
    assert f["high_prev"].iloc[i] == c1["high"].iloc[i - 1]
    assert f["exit_channel_low"].iloc[i] == pytest.approx(c1["low"].iloc[i - 12 : i].min())
    assert not f["features_ready"].iloc[1998] and f["features_ready"].iloc[2100]
    assert np.isfinite(f.loc[f["features_ready"], ["htf_close", "htf_ema_slow"]]).all().all()
