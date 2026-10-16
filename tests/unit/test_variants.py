"""A 4h variants V2 (BTC regime filter) and V3 (chandelier exit), PROGRESS D-10 / P13.5."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quant_trading.config import StrategyConfig, load_config
from quant_trading.decision.models import ReasonCode
from quant_trading.features.feature_pipeline import compute_features, warmup_bars
from quant_trading.strategies import build_strategy
from tests.fixtures.synthetic import candles, random_walk_rows, single_segment

STRATS = Path(__file__).resolve().parents[2] / "configs" / "strategies"
BASE = STRATS / "trend_breakout_4h.yaml"
V2 = STRATS / "trend_breakout_4h_btcfilter.yaml"
V3 = STRATS / "trend_breakout_4h_chandelier.yaml"
ALTS = STRATS / "trend_breakout_4h_alts.yaml"


@pytest.mark.parametrize("path", [V2, V3])
def test_variants_keep_strategy_a_parameters_and_the_frozen_coins(path):
    base = load_config(BASE, StrategyConfig).parameters.model_dump()
    var = load_config(path, StrategyConfig)
    assert {k: v for k, v in var.parameters.model_dump().items() if k in base} == base
    assert var.version == "0.1.0" and var.timeframe == "4h"
    assert sorted(var.symbols) == sorted(
        s for s in load_config(ALTS, StrategyConfig).symbols if s != "LUNA/USDT"
    )


def a_row(**kw):
    row = {
        "close": 110.0,
        "ema_fast": 105.0,
        "ema_slow": 100.0,
        "breakout_level": 108.0,
        "atr": 2.0,
        "exit_channel_low": 101.0,
        "market_close": 50_000.0,
        "market_ema_fast": 48_000.0,
        "market_ema_slow": 45_000.0,
        "chandelier_level": 104.0,
    }
    row.update(kw)
    return row


def test_v2_needs_strategy_a_and_btc_uptrend():
    s = build_strategy(load_config(V2, StrategyConfig))
    ok = s.evaluate_entry(a_row())
    assert ok.candidate and ReasonCode.MARKET_REGIME_PASSED in ok.reasons
    assert not s.evaluate_entry(a_row(market_close=44_000.0)).candidate  # BTC below EMA slow
    assert not s.evaluate_entry(a_row(market_ema_fast=44_000.0)).candidate
    assert not s.evaluate_entry(a_row(close=107.0)).candidate  # no A breakout
    missing = s.evaluate_entry(a_row(market_close=float("nan")))
    assert not missing.candidate and missing.rule_results["market_data_available"] is False


def test_v3_replaces_donchian_exit_with_chandelier():
    s = build_strategy(load_config(V3, StrategyConfig))
    # below the old Donchian low but above the chandelier level: no exit any more
    hold = s.evaluate_exit(a_row(close=105.0, exit_channel_low=106.0, chandelier_level=104.0), 3)
    assert not hold.exit
    out = s.evaluate_exit(a_row(close=103.0, chandelier_level=104.0), 3)
    assert out.exit and out.reasons == [ReasonCode.CHANDELIER_EXIT]
    both = s.evaluate_exit(a_row(close=99.0, chandelier_level=104.0), 3)
    assert both.reasons == [ReasonCode.CHANDELIER_EXIT, ReasonCode.SLOW_TREND_FAILURE]


def test_chandelier_level_uses_bars_up_to_t_only():
    cfg = load_config(V3, StrategyConfig)
    rows = random_walk_rows(900, "4h", seed=3)
    df = candles(rows, "4h", "SOL/USDT")
    f = compute_features(df, cfg, single_segment(df))
    i = 700
    expected = df["high"].iloc[i - 21 : i + 1].max() - 3.0 * f["atr"].iloc[i]
    assert f["chandelier_level"].iloc[i] == pytest.approx(expected)
    spiked = [list(r) for r in rows]
    for r in spiked[i + 1 :]:
        r[2] *= 3  # future highs explode
    g = compute_features(candles(spiked, "4h", "SOL/USDT"), cfg, single_segment(df))
    pd.testing.assert_frame_equal(f.iloc[: i + 1], g.iloc[: i + 1])


def test_market_context_is_same_close_time_only_and_never_future():
    cfg = load_config(V2, StrategyConfig)
    alt = candles(random_walk_rows(900, "4h", seed=4), "4h", "SOL/USDT")
    btc_rows = random_walk_rows(900, "4h", seed=9)
    btc = candles(btc_rows, "4h", "BTC/USDT")
    f = compute_features(alt, cfg, single_segment(alt), market_candles=btc)
    i = 600
    assert f["market_close"].iloc[i] == btc["close"].iloc[i]
    assert f["close_time_utc"].iloc[i] == btc["close_time_utc"].iloc[i]
    # a missing BTC bar gives nulls (not the previous bar) and the row is not entry-ready
    gap = btc.drop(index=i).reset_index(drop=True)
    g = compute_features(alt, cfg, single_segment(alt), market_candles=gap)
    assert np.isnan(g["market_close"].iloc[i]) and not g["features_ready"].iloc[i]
    # changing future BTC bars never changes past rows
    fut = [list(r) for r in btc_rows]
    for r in fut[i + 1 :]:
        r[4] *= 4
    h = compute_features(
        alt, cfg, single_segment(alt), market_candles=candles(fut, "4h", "BTC/USDT")
    )
    pd.testing.assert_frame_equal(f.iloc[: i + 1], h.iloc[: i + 1])
    assert warmup_bars(cfg) == warmup_bars(load_config(BASE, StrategyConfig))


def test_real_variant_plan_is_valid_and_matches_d10():
    from quant_trading.config import RiskConfig, VariantPlanConfig, parse_config
    from quant_trading.evaluation.variants import plan_content

    root = STRATS.parents[1]
    plan = load_config(root / "configs" / "variants_a4h.yaml", VariantPlanConfig)
    content = plan_content(root / "configs" / "variants_a4h.yaml")
    assert set(content["strategies"]) == {"V1_basket", "V2_btc_filter", "V3_chandelier"}
    assert "LUNA/USDT" not in plan.symbols and len(plan.symbols) == 7
    risk = load_config(root / "configs" / "risk.yaml", RiskConfig).model_dump(mode="json")
    wider = parse_config({**risk, **plan.risk_overrides}, RiskConfig)
    assert wider.max_open_positions == 4 and wider.max_portfolio_open_risk_pct == 0.02
    g = plan.holdout_gate
    assert g.min_closed_trades == 30
    assert g.max_block_bootstrap_prob_le_zero == pytest.approx(0.1 / 3, abs=1e-4)
