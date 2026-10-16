"""Event-loop behaviour with scripted strategy/risk stubs (STRATEGY_SPEC 6.1, 6.2, 6.5)."""

import pandas as pd
import pytest

from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.engine import BacktestEngine, DuplicateDecisionError, EngineConfig
from quant_trading.backtest.execution import check_stop
from quant_trading.decision.models import Action, ReasonCode
from quant_trading.strategies.base import OpenCheck
from tests.fixtures.engine_stubs import T0, FixedRisk, ScriptedStrategy, flat, frame

H = pd.Timedelta(hours=1)
COSTS = CostModel(0.001, 0.0005)


def run(frames, strategy, risk=None, costs=COSTS, **cfg):
    risk = risk or FixedRisk()
    eng = BacktestEngine(strategy, risk, costs, EngineConfig("acct", 10_000.0, **cfg))
    return eng, eng.run(frames)


def ts(i):
    return pd.Timestamp(T0) + i * H


# --- stop model (pure) ------------------------------------------------------------------


def test_stop_gap_fills_at_open_not_stop():
    r = check_stop(bar_open=90.0, bar_low=85.0, stop_price=95.0)
    assert r.triggered and r.reference_price == 90.0 and r.reason == ReasonCode.STOP_LOSS_GAP


def test_stop_touch_fills_at_stop():
    r = check_stop(bar_open=100.0, bar_low=94.0, stop_price=95.0)
    assert r.triggered and r.reference_price == 95.0 and r.reason == ReasonCode.STOP_LOSS


def test_stop_exactly_at_low_triggers_and_above_does_not():
    assert check_stop(100.0, 95.0, 95.0).triggered
    assert not check_stop(100.0, 95.01, 95.0).triggered


# --- next-open execution ----------------------------------------------------------------


def test_entry_signal_fills_at_next_open_with_slippage():
    bars = flat(10)
    bars[4] = (101.0, 102.0, 100.5, 101.5)  # next bar after signal at index 3
    eng, res = run({"BTC/USDT": frame(bars)}, ScriptedStrategy(entries=[3]))
    buy = [o for o in res.orders if o.side == "BUY" and o.status == "FILLED"]
    assert len(buy) == 1
    assert pd.Timestamp(buy[0].event_time_utc) == ts(4)  # open of t+1, after signal close
    assert buy[0].reference_price == 101.0
    assert buy[0].fill_price == pytest.approx(101.0 * 1.0005)
    d = next(d for d in res.decisions if d.action == Action.ENTER_LONG)
    assert pd.Timestamp(d.signal_candle_close_utc) == ts(4)  # close of bar 3
    assert d.execution_status == "PENDING_NEXT_OPEN"
    assert pd.Timestamp(buy[0].event_time_utc) >= pd.Timestamp(d.signal_candle_close_utc)


def test_close_exit_intent_fills_next_open_not_same_close():
    bars = flat(12)
    bars[7] = (99.0, 100.0, 98.0, 99.5)
    eng, res = run({"BTC/USDT": frame(bars)}, ScriptedStrategy(entries=[2], exits=[6]))
    sell = [o for o in res.orders if o.side == "SELL"]
    assert len(sell) == 1
    assert pd.Timestamp(sell[0].event_time_utc) == ts(7)
    assert sell[0].reference_price == 99.0  # open of bar 7, not close of bar 6
    exit_dec = next(d for d in res.decisions if d.action == Action.EXIT_LONG)
    assert exit_dec.execution_status == "PENDING_NEXT_OPEN"


def test_entry_bar_can_hit_stop():
    bars = flat(10)
    bars[4] = (100.0, 101.0, 90.0, 100.0)  # entry bar low far below stop (fill - 5)
    eng, res = run({"BTC/USDT": frame(bars)}, ScriptedStrategy(entries=[3], stop_distance=5.0))
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t.entry_time == t.exit_time == ts(4).to_pydatetime()
    assert t.exit_reference_price == pytest.approx(100.0 * 1.0005 - 5.0)
    assert t.exit_reasons == ("STOP_LOSS",)


def test_gap_through_stop_fills_at_worse_open():
    bars = flat(10)
    bars[6] = (80.0, 81.0, 79.0, 80.0)  # opens far below stop (~95)
    eng, res = run({"BTC/USDT": frame(bars)}, ScriptedStrategy(entries=[3], stop_distance=5.0))
    t = res.trades[0]
    assert t.exit_reference_price == 80.0
    assert t.exit_fill_price == pytest.approx(80.0 * (1 - 0.0005))
    assert t.exit_reasons == ("STOP_LOSS_GAP",)


def test_stop_takes_precedence_over_close_exit_same_bar():
    bars = flat(12)
    bars[6] = (100.0, 101.0, 90.0, 100.0)  # stop touched during bar 6
    eng, res = run(
        {"BTC/USDT": frame(bars)}, ScriptedStrategy(entries=[3], exits=[6], stop_distance=5.0)
    )
    assert len(res.trades) == 1
    assert res.trades[0].exit_reasons == ("STOP_LOSS",)
    decs = [d for d in res.decisions if pd.Timestamp(d.signal_candle_close_utc) == ts(7)]
    assert len(decs) == 1 and decs[0].execution_status == "STOP_TRIGGERED"
    assert sum(1 for o in res.orders if o.side == "SELL") == 1


# --- event ordering ---------------------------------------------------------------------


def test_phase_order_within_a_bar():
    # Bar 6: BTC exit intent (from close 5) fills at open, ETH entry intent (from close 5) fills
    # at open and is stopped inside bar 6, then BTC gets a new entry intent at close 6.
    btc = frame(flat(10))
    btc["features_ready"] = btc.index.isin([2, 6])
    eth_bars = flat(10)
    eth_bars[6] = (100.0, 101.0, 90.0, 100.0)
    eth = frame(eth_bars)
    eth["features_ready"] = eth.index.isin([5])
    _, res = run({"BTC/USDT": btc, "ETH/USDT": eth}, ScriptedStrategy(entries=[2, 5, 6], exits=[5]))
    at6 = [e for e, t, _ in res.events if t == ts(6)]
    assert at6 == [
        "EXIT_FILL_AT_OPEN",
        "ENTRY_FILL_AT_OPEN",
        "STOP_FILL",
        "MARK_AT_CLOSE",
        "ENTRY_INTENT_AT_CLOSE",
    ]


def test_exits_free_cash_before_entries_in_shared_account():
    # BTC holds ~90% of equity and exits at the open of bar 6; ETH's entry at the same open
    # needs that cash, which only works because exits are processed first.
    btc = frame(flat(10))
    btc["features_ready"] = btc.index.isin([1])
    eth = frame(flat(10))
    eth["features_ready"] = eth.index.isin([5])
    risk = FixedRisk(qty=90.0)
    _, res = run(
        {"BTC/USDT": btc, "ETH/USDT": eth}, ScriptedStrategy(entries=[1, 5], exits=[5]), risk=risk
    )
    fills6 = [(o.side, o.symbol) for o in res.orders if pd.Timestamp(o.event_time_utc) == ts(6)]
    assert fills6 == [("SELL", "BTC/USDT"), ("BUY", "ETH/USDT")]


def test_over_allocation_by_risk_is_never_silently_filled():
    from quant_trading.backtest.portfolio import AccountingError

    with pytest.raises(AccountingError, match="insufficient cash"):
        run({"BTC/USDT": frame(flat(10))}, ScriptedStrategy(entries=[3]), risk=FixedRisk(qty=200))


# --- data gaps ----------------------------------------------------------------------------


def test_missing_next_bar_cancels_entry():
    _, res = run({"BTC/USDT": frame(flat(10), skip={4})}, ScriptedStrategy(entries=[3]))
    cancelled = [o for o in res.orders if o.status == "CANCELLED"]
    assert len(cancelled) == 1
    assert cancelled[0].reason_codes == [ReasonCode.ENTRY_CANCELLED_DATA_GAP]
    assert not res.trades


def test_entry_cancelled_when_next_bar_in_new_segment():
    seg = [0] * 5 + [1] * 5
    _, res = run({"BTC/USDT": frame(flat(10), segment=seg)}, ScriptedStrategy(entries=[4]))
    assert [o.reason_codes for o in res.orders] == [[ReasonCode.ENTRY_CANCELLED_DATA_GAP]]


def test_pending_exit_over_gap_is_delayed_and_invalidates_run():
    _, res = run({"BTC/USDT": frame(flat(12), skip={7})}, ScriptedStrategy(entries=[2], exits=[6]))
    sell = next(o for o in res.orders if o.side == "SELL")
    assert pd.Timestamp(sell.event_time_utc) == ts(8)
    assert ReasonCode.EXIT_DELAYED_DATA_GAP in sell.reason_codes
    assert not res.valid and len(res.invalidations) == 1


def test_bar_after_gap_does_not_enter():
    _, res = run({"BTC/USDT": frame(flat(10), skip={4})}, ScriptedStrategy(entries=[5]))
    d = next(d for d in res.decisions if pd.Timestamp(d.signal_candle_close_utc) == ts(6))
    assert d.reason_codes == [ReasonCode.CLOSE_BREAKOUT_CONFIRMED, ReasonCode.DATA_GAP]
    assert res.block_counts == {"DATA_GAP": 1}


def test_open_check_failure_cancels_with_reason():
    strat = ScriptedStrategy(
        entries=[3],
        open_check=lambda row, o: OpenCheck(False, ReasonCode.BREAKOUT_FAILED_AT_NEXT_OPEN),
    )
    _, res = run({"BTC/USDT": frame(flat(10))}, strat)
    assert res.orders[0].reason_codes == [ReasonCode.BREAKOUT_FAILED_AT_NEXT_OPEN]
    assert not res.trades


# --- risk interaction ----------------------------------------------------------------------


def test_risk_rejection_turns_setup_into_no_trade_with_reason():
    risk = FixedRisk(reject=ReasonCode.MAX_OPEN_POSITIONS)
    _, res = run({"BTC/USDT": frame(flat(10))}, ScriptedStrategy(entries=[3]), risk=risk)
    d = next(d for d in res.decisions if pd.Timestamp(d.signal_candle_close_utc) == ts(4))
    assert d.action == Action.NO_TRADE
    assert ReasonCode.MAX_OPEN_POSITIONS in d.reason_codes
    assert ReasonCode.CLOSE_BREAKOUT_CONFIRMED in d.reason_codes  # candidate preserved
    assert d.risk.status == "REJECTED"
    assert res.block_counts["MAX_OPEN_POSITIONS"] == 1


def test_paused_entries_block_new_trades():
    risk = FixedRisk(paused=True)
    _, res = run({"BTC/USDT": frame(flat(10))}, ScriptedStrategy(entries=[3]), risk=risk)
    assert not res.trades
    assert all(d.reason_codes[-1] == ReasonCode.DRAWDOWN_CIRCUIT_BREAKER for d in res.decisions)
    assert res.block_counts == {"DRAWDOWN_CIRCUIT_BREAKER": 1}  # only the one real candidate


def test_warmup_rows_are_no_trade_warmup():
    f = frame(flat(10))
    f.loc[:4, "features_ready"] = False
    _, res = run({"BTC/USDT": f}, ScriptedStrategy(entries=[2, 6]))
    first = res.decisions[0]
    assert first.reason_codes == [ReasonCode.INDICATOR_WARMUP]
    assert first.data.quality_status == "WARMUP"
    assert len(res.trades) == 1  # only the entry at bar 6 (ready) happens


# --- cooldown (engine-level convention, STRATEGY_SPEC 4.6) ----------------------------------


def test_cooldown_blocks_k_plus_1_to_k_plus_3():
    bars = flat(15)
    bars[4] = (100.0, 101.0, 90.0, 100.0)  # entry at 4 (signal 3) stopped in bar k=4
    strat = ScriptedStrategy(entries=[3, 5, 6, 7, 8])
    _, res = run({"BTC/USDT": frame(bars)}, strat, risk=FixedRisk(cooldown=3))
    by_bar = {pd.Timestamp(d.signal_candle_close_utc) - H: d for d in res.decisions}
    assert by_bar[ts(4)].execution_status == "STOP_TRIGGERED"
    for k in (5, 6, 7):
        d = by_bar[ts(k)]
        assert d.action == Action.NO_TRADE
        assert d.reason_codes == [ReasonCode.CLOSE_BREAKOUT_CONFIRMED, ReasonCode.COOLDOWN_ACTIVE]
    assert by_bar[ts(8)].action == Action.ENTER_LONG  # earliest new signal at k+4


# --- windowing and close-out -------------------------------------------------------------


def test_no_decisions_outside_window_and_positions_closed_at_end():
    _, res = run(
        {"BTC/USDT": frame(flat(20))},
        ScriptedStrategy(entries=[3, 12]),
        start=ts(5),
        end=ts(15),
    )
    closes = [pd.Timestamp(d.signal_candle_close_utc) for d in res.decisions]
    assert min(closes) == ts(6) and max(closes) == ts(15)
    assert len(res.trades) == 1
    assert res.trades[0].exit_reasons == ("END_OF_DATA",)
    assert not any(o for o in res.orders if o.event_time_utc > ts(15).to_pydatetime())


# --- idempotency ---------------------------------------------------------------------------


def test_reprocessing_same_bars_raises_duplicate():
    eng = BacktestEngine(
        ScriptedStrategy(entries=[3]), FixedRisk(), COSTS, EngineConfig("acct", 10_000.0)
    )
    f = {"BTC/USDT": frame(flat(10))}
    eng.run(f)
    with pytest.raises(DuplicateDecisionError):
        eng.run(f)


def test_one_decision_per_symbol_per_bar_and_deterministic_ids():
    f = {"BTC/USDT": frame(flat(10)), "ETH/USDT": frame(flat(10))}
    _, r1 = run(f, ScriptedStrategy(entries=[3], exits=[6]))
    _, r2 = run(f, ScriptedStrategy(entries=[3], exits=[6]))
    keys = [d.idempotency_key for d in r1.decisions]
    assert len(keys) == len(set(keys)) == 20
    assert keys == [d.idempotency_key for d in r2.decisions]


def test_accounting_reconciles_after_run():
    _, res = run({"BTC/USDT": frame(flat(20))}, ScriptedStrategy(entries=[2, 9], exits=[5, 12]))
    assert res.final_equity == pytest.approx(10_000 + sum(t.net_pnl for t in res.trades))


def test_identical_trades_with_higher_costs_never_improve_net():
    bars = [(100 + i * 0.5, 101 + i * 0.5, 99.5 + i * 0.5, 100.4 + i * 0.5) for i in range(30)]
    finals = []
    for fee, slip in [(0, 0), (0.001, 0.0005), (0.001, 0.001), (0.002, 0.002)]:
        _, res = run(
            {"BTC/USDT": frame(bars)},
            ScriptedStrategy(entries=[2, 12], exits=[8, 20], stop_distance=3.0),
            risk=FixedRisk(qty=10.0),
            costs=CostModel(fee, slip),
        )
        assert len(res.trades) == 2
        finals.append(res.final_equity)
    assert finals == sorted(finals, reverse=True)


def test_block_counts_only_count_candidate_entries():
    bars = flat(15)
    bars[4] = (100.0, 101.0, 90.0, 100.0)  # stop in bar 4 -> cooldown bars 5..7
    # only bar 6 has an entry setup during the cooldown
    _, res = run({"BTC/USDT": frame(bars)}, ScriptedStrategy(entries=[3, 6]))
    assert res.block_counts == {"COOLDOWN_ACTIVE": 1}
