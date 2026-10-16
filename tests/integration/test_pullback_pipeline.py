"""Strategy C end to end on the synthetic project (PROGRESS P14.2)."""

import pandas as pd
import pytest
import yaml

from quant_trading.backtest.runner import Research, RunSpec
from quant_trading.decision.models import ReasonCode
from tests.fixtures.project import build_project

SMALL_C = {
    "name": "trend_pullback",
    "version": "0.1.0",
    "timeframe": "1h",
    "symbols": ["BTC/USDT", "ETH/USDT"],
    "parameters": {
        "htf_timeframe": "4h",
        "htf_ema_fast_period": 5,
        "htf_ema_slow_period": 20,
        "rsi_period": 3,
        "rsi_oversold": 15,
        "setup_window": 3,
        "atr_period": 14,
        "max_entry_gap_atr": 0.5,
        "initial_stop_atr_multiple": 2.0,
        "exit_channel_lookback": 12,
        "max_holding_bars": 72,
        "cooldown_after_stop_bars": 3,
    },
}


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("pullback")
    cfg = build_project(tmp)
    path = cfg / "strategies" / "small_pullback_1h.yaml"
    path.write_text(yaml.safe_dump(SMALL_C))
    r = Research(cfg)
    return r, r.run(RunSpec(str(path), ("BTC/USDT",), "development"))


def test_pipeline_runs_and_reconciles(run):
    _, out = run
    assert out.status == "COMPLETED"
    assert out.metrics["trades"]["closed_trades"] > 0
    assert out.metrics["reconciliation"]["difference"] == pytest.approx(0, abs=1e-6)


def test_entries_follow_the_rules_and_fill_after_the_signal(run):
    _, out = run
    decisions = {d.decision_id: d for d in out.result.decisions}
    buys = [o for o in out.result.orders if o.side == "BUY" and o.status == "FILLED"]
    assert buys
    for o in buys:
        d = decisions[o.decision_id]
        assert pd.Timestamp(o.event_time_utc) >= pd.Timestamp(d.signal_candle_close_utc)
        assert ReasonCode.PULLBACK_SETUP_CONFIRMED in d.reason_codes
        f = d.features
        assert f["htf_close"] > f["htf_ema_slow"] and f["rsi_min_setup"] <= 15
    exits = {c for t in out.result.trades for c in [t.exit_time]}
    assert exits
    for t in out.result.trades:
        assert t.holding_seconds <= 72 * 3600 + 3600  # time stop at bar 72, filled next open


def test_random_twin_calibrates_trade_count_and_is_reproducible(run, tmp_path):
    from quant_trading.backtest.costs import CostModel
    from quant_trading.config import StrategyConfig, load_config
    from quant_trading.data.schema import timeframe_delta
    from quant_trading.evaluation.benchmark_tests import (
        Setup,
        random_entry_percentile,
        window_frames,
    )

    r, _ = run
    cfg = load_config(r.configs_dir / "strategies" / "small_pullback_1h.yaml", StrategyConfig)
    start, end = r.boundaries.window("development")
    frames = window_frames(
        {"BTC/USDT": r.features("BTC/USDT", cfg)}, start, end, timeframe_delta("1h")
    )
    setup = Setup(
        cfg,
        frames,
        r.risk_cfg,
        CostModel.from_config(r.costs_cfg),
        {"BTC/USDT": r.markets_cfg.markets["BTC/USDT"]},
        10_000.0,
        start,
        end,
    )
    kw = dict(n=10, pilot=10, max_iterations=6, tolerance=0.05)
    a = random_entry_percentile(setup, workers=1, **kw)
    b = random_entry_percentile(setup, workers=2, **kw)
    pd.testing.assert_frame_equal(a["sims"], b["sims"])
    cal = a["calibration"]
    if cal["converged"]:
        assert abs(cal["mean_trades"] - a["strategy_trades"]) <= 0.05 * a["strategy_trades"]
    assert 0 <= a["percentile_expectancy"] <= 100
