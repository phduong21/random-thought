"""Strategy B tests — STRATEGY_SPEC 12.2 #1-#8."""

from pathlib import Path

import pandas as pd
import pytest

from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.engine import BacktestEngine, EngineConfig
from quant_trading.config import StrategyConfig, load_config
from quant_trading.decision.models import Action, ReasonCode
from quant_trading.strategies import build_strategy
from tests.fixtures.engine_stubs import T0, FixedRisk, flat, frame

CONFIGS = Path(__file__).resolve().parents[2] / "configs" / "strategies"
H = pd.Timedelta(hours=1)


@pytest.fixture
def strat():
    return build_strategy(load_config(CONFIGS / "mean_reversion_1h.yaml", StrategyConfig))


def row(**kw):
    """A row that satisfies every Strategy B entry rule by default."""
    base = dict(
        open=99.0,
        high=101.0,
        low=98.5,
        close=100.0,
        ema_slow=95.0,
        ema_slow_lag=94.0,
        bb_middle=103.0,
        bb_lower=98.0,
        bb_upper=108.0,
        rsi=32.0,
        rsi_prev=25.0,
        close_prev=96.0,
        bb_lower_prev=97.0,
        atr=2.0,
        close_time_utc=pd.Timestamp(T0),
    )
    base.update(kw)
    return base


def test_valid_setup_is_candidate(strat):
    ev = strat.evaluate_entry(row())
    assert ev.candidate
    assert ev.reasons == [ReasonCode.UPTREND_REGIME_PASSED, ReasonCode.OVERSOLD_RECOVERY_CONFIRMED]


def test_1_rsi_below_30_alone_is_not_a_signal(strat):
    # previous RSI oversold but previous close was NOT below the previous lower band
    ev = strat.evaluate_entry(row(close_prev=97.5, bb_lower_prev=97.0))
    assert not ev.candidate and ev.rule_results["prev_close_below_lower_band"] is False


@pytest.mark.parametrize(
    ("override", "rule"),
    [
        ({"rsi": 29.99}, "rsi_recovered"),
        ({"close": 98.0}, "close_above_lower_band"),  # equal to lower band is not above
        ({"close": 99.0, "open": 99.0}, "close_above_open"),
    ],
)
def test_2_confirmation_requires_all_three_conditions(strat, override, rule):
    ev = strat.evaluate_entry(row(**override))
    assert not ev.candidate and ev.rule_results[rule] is False


def test_2_rsi_exactly_at_recovery_threshold_qualifies(strat):
    assert strat.evaluate_entry(row(rsi=30.0)).candidate


def test_3_blocked_when_close_not_above_slow_ema(strat):
    ev = strat.evaluate_entry(row(ema_slow=100.0, ema_slow_lag=99.0))
    assert not ev.candidate and ev.rule_results["close_above_ema_slow"] is False


def test_4_blocked_when_slow_ema_not_rising(strat):
    ev = strat.evaluate_entry(row(ema_slow_lag=95.0))
    assert not ev.candidate and ev.rule_results["ema_slow_rising"] is False


def test_prev_rsi_must_be_strictly_below_oversold(strat):
    assert not strat.evaluate_entry(row(rsi_prev=30.0)).candidate


def test_nan_never_creates_entry(strat):
    assert not strat.evaluate_entry(row(rsi_prev=float("nan"))).candidate


def test_stop_distance_is_one_and_half_atr(strat):
    assert strat.stop_distance(row(atr=4.0)) == 6.0
    assert strat.check_entry_at_open(row(), 1_000_000.0).ok  # no gap filter in v0.1


def test_exit_rules(strat):
    ev = strat.evaluate_exit(row(close=103.0, rsi=50.0), holding_bars=1)
    assert ev.exit and ev.reasons == [ReasonCode.RETURN_TO_MEAN]
    ev = strat.evaluate_exit(row(close=102.0, rsi=55.0), holding_bars=1)
    assert ev.exit and ev.reasons == [ReasonCode.RSI_RECOVERY_EXIT]
    ev = strat.evaluate_exit(row(close=103.5, rsi=60.0), holding_bars=1)
    assert ev.reasons == [ReasonCode.RETURN_TO_MEAN, ReasonCode.RSI_RECOVERY_EXIT]
    assert not strat.evaluate_exit(row(close=102.0, rsi=54.9), holding_bars=19).exit
    ev = strat.evaluate_exit(row(close=102.0, rsi=50.0), holding_bars=20)
    assert ev.reasons == [ReasonCode.MAX_HOLDING_PERIOD]


# --- engine-level scenarios ---------------------------------------------------------------------


def b_frame(n, **overrides):
    f = frame(flat(n, 100.0))
    defaults = row()
    for col in (
        "ema_slow",
        "ema_slow_lag",
        "bb_middle",
        "bb_lower",
        "bb_upper",
        "rsi",
        "rsi_prev",
        "close_prev",
        "bb_lower_prev",
        "atr",
    ):
        f[col] = defaults[col]
    f["rsi_prev"] = 40.0  # no setup unless overridden
    f["rsi"] = 45.0
    for col, values in overrides.items():
        for i, v in values.items():
            f.loc[i, col] = v
    return f


COSTS = CostModel(0.001, 0.0005)


def run_b(strat, f):
    eng = BacktestEngine(strat, FixedRisk(qty=1.0), COSTS, EngineConfig("b", 10_000.0))
    return eng.run({"BTC/USDT": f})


def signal_at(i):
    # bar i is a valid entry setup: open < close, RSI recovered, previous bar oversold
    return {
        "open": {i: 99.0},
        "close": {i: 100.0},
        "high": {i: 101.0},
        "low": {i: 98.5},
        "rsi": {i: 32.0},
        "rsi_prev": {i: 25.0},
    }


def merge(*dicts):
    out = {}
    for d in dicts:
        for k, v in d.items():
            out.setdefault(k, {}).update(v)
    return out


def test_5_close_at_middle_band_creates_next_open_exit(strat):
    f = b_frame(
        20, **merge(signal_at(3), {"close": {6: 103.0}, "high": {6: 103.5}, "open": {7: 102.5}})
    )
    res = run_b(strat, f)
    exit_d = next(d for d in res.decisions if d.action == Action.EXIT_LONG)
    assert exit_d.reason_codes == [ReasonCode.RETURN_TO_MEAN]
    assert exit_d.execution_status == "PENDING_NEXT_OPEN"
    sell = next(o for o in res.orders if o.side == "SELL")
    assert pd.Timestamp(sell.event_time_utc) == pd.Timestamp(T0) + 7 * H
    assert sell.reference_price == 102.5


def test_6_rsi_55_creates_next_open_exit(strat):
    f = b_frame(20, **merge(signal_at(3), {"rsi": {6: 55.0}}))
    res = run_b(strat, f)
    exit_d = next(d for d in res.decisions if d.action == Action.EXIT_LONG)
    assert exit_d.reason_codes == [ReasonCode.RSI_RECOVERY_EXIT]
    sell = next(o for o in res.orders if o.side == "SELL")
    assert pd.Timestamp(sell.event_time_utc) == pd.Timestamp(T0) + 7 * H


def test_7_time_stop_counting_convention(strat):
    # max_holding_bars = 20 on 1h: filled at open of bar e=4 -> intent at close of e+19 = 23,
    # fill at open of e+20 = 24.
    f = b_frame(40, **signal_at(3))
    res = run_b(strat, f)
    t = res.trades[0]
    assert pd.Timestamp(t.entry_time) == pd.Timestamp(T0) + 4 * H
    assert pd.Timestamp(t.exit_time) == pd.Timestamp(T0) + 24 * H
    assert t.exit_reasons == ("MAX_HOLDING_PERIOD",)
    intent = next(d for d in res.decisions if d.action == Action.EXIT_LONG)
    assert pd.Timestamp(intent.signal_candle_close_utc) == pd.Timestamp(T0) + 24 * H  # close of 23


def test_8_stop_takes_precedence_over_mean_rsi_and_time_exit(strat):
    # entry fill at bar 4 open = 100 * 1.0005 = 100.05; stop = 100.05 - 1.5 * 2 = 97.05.
    # Bar 6 touches the stop while its close also reaches the mean and RSI >= 55.
    f = b_frame(
        20,
        **merge(
            signal_at(3),
            {"low": {6: 96.0}, "close": {6: 103.0}, "high": {6: 103.5}, "rsi": {6: 60.0}},
        ),
    )
    res = run_b(strat, f)
    assert len(res.trades) == 1
    assert res.trades[0].exit_reasons == ("STOP_LOSS",)
    assert not [
        d
        for d in res.decisions
        if d.action == Action.EXIT_LONG and d.execution_status == "PENDING_NEXT_OPEN"
    ]
