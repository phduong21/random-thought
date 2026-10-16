"""Strategy A tests — STRATEGY_SPEC 12.1 #1-#10."""

import ast
import inspect
from pathlib import Path

import pandas as pd
import pytest

from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.engine import BacktestEngine, EngineConfig
from quant_trading.config import StrategyConfig, load_config
from quant_trading.decision.models import Action, ReasonCode
from quant_trading.features import indicators as ind
from quant_trading.strategies import build_strategy, trend_breakout
from quant_trading.strategies.base import EntryEvaluation, ExitEvaluation
from tests.fixtures.engine_stubs import T0, FixedRisk, flat, frame

CONFIGS = Path(__file__).resolve().parents[2] / "configs" / "strategies"
H = pd.Timedelta(hours=1)


@pytest.fixture
def strat():
    return build_strategy(load_config(CONFIGS / "trend_breakout_1h.yaml", StrategyConfig))


def row(**kw):
    base = dict(
        open=100.0,
        high=106.0,
        low=99.0,
        close=105.0,
        ema_fast=101.0,
        ema_slow=100.0,
        atr=2.0,
        breakout_level=104.0,
        exit_channel_low=98.0,
        close_time_utc=pd.Timestamp(T0),
    )
    base.update(kw)
    return base


# --- P4.1 interface ------------------------------------------------------------------------


def test_strategy_returns_intents_only(strat):
    assert isinstance(strat.evaluate_entry(row()), EntryEvaluation)
    assert isinstance(strat.evaluate_exit(row(), 1), ExitEvaluation)
    assert strat.name == "trend_breakout" and strat.version == "0.1.0"
    assert len(strat.config_hash) == 64


def test_strategy_module_has_no_exchange_or_portfolio_dependency():
    tree = ast.parse(inspect.getsource(trend_breakout))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
    forbidden = {
        "ccxt",
        "quant_trading.data.exchange_adapter",
        "quant_trading.backtest.portfolio",
        "quant_trading.risk",
    }
    assert not (imported & forbidden), imported


# --- P4.3 entry rules (#1-#4) ---------------------------------------------------------------


def test_valid_setup_is_candidate_with_reasons(strat):
    ev = strat.evaluate_entry(row())
    assert ev.candidate
    assert ev.reasons == [ReasonCode.TREND_FILTER_PASSED, ReasonCode.CLOSE_BREAKOUT_CONFIRMED]
    assert all(ev.rule_results.values())


def test_1_close_equal_to_prior_high_is_not_breakout(strat):
    ev = strat.evaluate_entry(row(close=104.0))
    assert not ev.candidate and ev.rule_results["close_above_breakout_level"] is False


def test_2_breakout_but_close_not_above_slow_ema(strat):
    ev = strat.evaluate_entry(row(close=105.0, ema_slow=105.0, ema_fast=106.0))
    assert not ev.candidate and ev.rule_results["close_above_ema_slow"] is False


def test_3_breakout_but_fast_not_above_slow(strat):
    ev = strat.evaluate_entry(row(ema_fast=100.0, ema_slow=100.0))
    assert not ev.candidate and ev.rule_results["ema_fast_above_ema_slow"] is False


def test_4_current_high_does_not_change_threshold():
    highs = pd.Series([100.0, 103.0, 101.0, 102.0, 150.0])
    level = ind.prior_high(highs, 3)
    highs2 = highs.copy()
    highs2.iloc[4] = 999.0
    assert ind.prior_high(highs2, 3).iloc[4] == level.iloc[4] == 103.0


def test_wick_above_level_but_close_below_does_not_qualify(strat):
    ev = strat.evaluate_entry(row(high=110.0, close=103.9))
    assert not ev.candidate


def test_nan_feature_never_creates_entry(strat):
    assert not strat.evaluate_entry(row(ema_fast=float("nan"))).candidate


# --- P4.4 next-open checks (#5-#6) and stop ----------------------------------------------------


def test_5_next_open_below_breakout_cancels(strat):
    oc = strat.check_entry_at_open(row(), next_open=103.99)
    assert not oc.ok and oc.reason == ReasonCode.BREAKOUT_FAILED_AT_NEXT_OPEN


def test_6_next_open_gap_above_close_plus_half_atr_cancels(strat):
    # close 105 + 0.5 * ATR 2 = 106
    assert strat.check_entry_at_open(row(), next_open=106.0).ok
    oc = strat.check_entry_at_open(row(), next_open=106.01)
    assert not oc.ok and oc.reason == ReasonCode.ENTRY_GAP_TOO_LARGE


def test_stop_distance_is_two_atr_at_signal(strat):
    assert strat.stop_distance(row(atr=3.0)) == 6.0


# --- engine-level scenarios with Strategy A ----------------------------------------------------


def a_frame(bars, **feature_overrides):
    f = frame(bars)
    f["ema_fast"] = 101.0
    f["ema_slow"] = 100.0
    f["atr"] = 2.0
    f["breakout_level"] = 1000.0  # no breakout by default
    f["exit_channel_low"] = 90.0
    for col, values in feature_overrides.items():
        for i, v in values.items():
            f.loc[i, col] = v
    return f


def run_a(strat, f, risk=None):
    eng = BacktestEngine(
        strat, risk or FixedRisk(qty=1.0), CostModel(0.001, 0.0005), EngineConfig("a", 10_000.0)
    )
    return eng.run({"BTC/USDT": f})


def test_signal_fills_next_open_and_stop_set_from_fill(strat):
    bars = flat(12, 104.5)
    bars[3] = (104.0, 106.0, 103.5, 105.0)  # signal close 105 > level 104
    bars[4] = (105.5, 106.0, 105.0, 105.8)
    f = a_frame(bars, breakout_level={3: 104.0})
    res = run_a(strat, f)
    buy = next(o for o in res.orders if o.side == "BUY")
    assert buy.status == "FILLED" and buy.reference_price == 105.5
    fill = 105.5 * 1.0005
    pos_stop = res.trades[0].stop_price if res.trades else None
    assert pos_stop == pytest.approx(fill - 4.0)


def test_7_entry_bar_low_hits_new_stop(strat):
    bars = flat(12, 104.5)
    bars[3] = (104.0, 106.0, 103.5, 105.0)
    bars[4] = (105.5, 106.0, 101.0, 105.0)  # stop = 105.55 - 4 = 101.55; low 101 hits
    res = run_a(strat, a_frame(bars, breakout_level={3: 104.0}))
    t = res.trades[0]
    assert t.entry_time == t.exit_time
    assert t.exit_reasons == ("STOP_LOSS",)
    assert t.exit_reference_price == pytest.approx(105.5 * 1.0005 - 4.0)
    assert t.exit_fill_price == pytest.approx(t.exit_reference_price * (1 - 0.0005))


def test_8_close_below_exit_channel_creates_one_exit_for_next_open(strat):
    bars = flat(12, 104.5)
    bars[3] = (104.0, 106.0, 103.5, 105.0)
    bars[6] = (104.0, 104.5, 102.9, 103.0)  # close 103 < exit channel low 103.5
    bars[7] = (102.5, 103.0, 102.0, 102.8)
    f = a_frame(bars, breakout_level={3: 104.0}, exit_channel_low={6: 103.5})
    res = run_a(strat, f)
    exits = [d for d in res.decisions if d.action == Action.EXIT_LONG]
    assert len(exits) == 1
    assert exits[0].reason_codes == [ReasonCode.DONCHIAN_EXIT]
    assert exits[0].execution_status == "PENDING_NEXT_OPEN"
    sell = next(o for o in res.orders if o.side == "SELL")
    assert sell.reference_price == 102.5  # next open, not the signal close 103
    assert pd.Timestamp(sell.event_time_utc) == pd.Timestamp(T0) + 7 * H


def test_a2_and_a3_together_create_single_intent_with_both_reasons(strat):
    bars = flat(12, 104.5)
    bars[3] = (104.0, 106.0, 103.5, 105.0)
    bars[6] = (104.0, 104.5, 99.0, 99.5)  # below channel low and below EMA slow (100)
    # ATR 4 at signal -> stop = 105.55 - 8 = 97.55, below the bar-6 low, so no stop
    f = a_frame(bars, breakout_level={3: 104.0}, exit_channel_low={6: 103.5}, atr={3: 4.0})
    res = run_a(strat, f)
    exits = [d for d in res.decisions if d.action == Action.EXIT_LONG]
    assert len(exits) == 1
    assert set(exits[0].reason_codes) == {ReasonCode.DONCHIAN_EXIT, ReasonCode.SLOW_TREND_FAILURE}
    assert sum(1 for o in res.orders if o.side == "SELL") == 1


def test_9_stop_and_close_exit_same_bar_only_stop_executes(strat):
    bars = flat(12, 104.5)
    bars[3] = (104.0, 106.0, 103.5, 105.0)
    bars[6] = (104.0, 104.5, 100.0, 100.5)  # low 100 < stop 101.55; close < channel low
    f = a_frame(bars, breakout_level={3: 104.0}, exit_channel_low={6: 103.5})
    res = run_a(strat, f)
    assert len(res.trades) == 1
    assert res.trades[0].exit_reasons == ("STOP_LOSS",)
    assert not [
        d
        for d in res.decisions
        if d.execution_status == "PENDING_NEXT_OPEN" and d.action == Action.EXIT_LONG
    ]


def test_10_stop_starts_cooldown(strat):
    bars = flat(14, 104.5)
    bars[3] = (104.0, 106.0, 103.5, 105.0)
    bars[4] = (105.5, 106.0, 101.0, 105.0)  # stopped in bar k=4
    # every later bar is a breakout setup
    f = a_frame(bars, breakout_level={i: 104.0 for i in range(3, 14)})
    for i in range(5, 14):
        f.loc[i, ["open", "high", "low", "close"]] = [104.5, 106.0, 104.2, 105.0]
    res = run_a(strat, f, risk=FixedRisk(qty=1.0, cooldown=3))
    by_bar = {
        pd.Timestamp(d.signal_candle_close_utc) - H - pd.Timestamp(T0): d for d in res.decisions
    }
    for k in (5, 6, 7):
        assert by_bar[k * H].action == Action.NO_TRADE
        assert by_bar[k * H].reason_codes[-1] == ReasonCode.COOLDOWN_ACTIVE
    assert res.block_counts["COOLDOWN_ACTIVE"] == 3  # three blocked candidate entries
    assert by_bar[8 * H].action == Action.ENTER_LONG


def test_breakout_failed_at_next_open_in_engine(strat):
    bars = flat(10, 104.5)
    bars[3] = (104.0, 106.0, 103.5, 105.0)
    bars[4] = (103.0, 104.0, 102.0, 103.5)  # opens below level 104
    res = run_a(strat, a_frame(bars, breakout_level={3: 104.0}))
    assert res.orders[0].status == "CANCELLED"
    assert res.orders[0].reason_codes == [ReasonCode.BREAKOUT_FAILED_AT_NEXT_OPEN]
