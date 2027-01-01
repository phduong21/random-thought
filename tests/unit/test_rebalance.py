"""Target-weight engine, partial fills accounting and the liquidity cost model (P16.1-P16.2)."""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from quant_trading.backtest.costs import CostModel, LiquidityCostModel
from quant_trading.backtest.portfolio import AccountingError, Portfolio
from quant_trading.backtest.rebalance import (
    RebalanceSettings,
    Target,
    enforce_caps,
    run_rebalance,
)
from quant_trading.data.universe_pit import adv30, build_matrices, rebalance_dates
from tests.fixtures.portfolio import daily_frame, gbm

T0 = datetime(2020, 1, 1, tzinfo=UTC)
COSTS = LiquidityCostModel(0.001, 0.0005, 0.001, 0.005)
SET = RebalanceSettings(10_000.0, 0.25, 1.0, 0.02, 5.0, 0.25)


# --- portfolio partial fills ---------------------------------------------------------------


def test_buy_add_and_sell_partial_keep_the_books_balanced():
    pf = Portfolio(10_000, CostModel(0.001, 0.0))
    pf.buy_add("A/USDT", 10, 100.0, T0, slippage_rate=0.001)
    pf.buy_add("A/USDT", 10, 110.0, T0, slippage_rate=0.0)
    pos = pf.positions["A/USDT"]
    assert pos.quantity == 20 and pos.entry_reference_price == pytest.approx(105.0)
    basis = pos.buy_notional + pos.entry_fee
    fill, trade = pf.sell_partial("A/USDT", 5, 120.0, T0, slippage_rate=0.0)
    assert trade.net_pnl == pytest.approx(5 * 120 * (1 - 0.001) - basis / 4)
    assert pf.positions["A/USDT"].quantity == pytest.approx(15)
    pf.update_mark("A/USDT", 90.0)
    pf.reconcile()
    pf.sell_partial("A/USDT", 15, 90.0, T0, slippage_rate=0.002)
    assert not pf.positions
    assert pf.cash == pytest.approx(10_000 + pf.realized_net_pnl)
    with pytest.raises(AccountingError):
        pf.sell_partial("A/USDT", 1, 90.0, T0)


def test_no_shorting_and_no_borrowing():
    pf = Portfolio(1_000, CostModel(0.001, 0.0))
    with pytest.raises(AccountingError):
        pf.buy_add("A/USDT", 100, 100.0, T0)
    pf.buy_add("A/USDT", 1, 100.0, T0)
    with pytest.raises(AccountingError):
        pf.sell_partial("A/USDT", 2, 100.0, T0)


# --- costs ---------------------------------------------------------------------------------


def test_liquidity_slippage_is_monotone_capped_and_stressed():
    assert COSTS.slippage_rate(0, 1e6) == pytest.approx(0.0005)
    assert COSTS.slippage_rate(1e4, 1e6) == pytest.approx(0.0005 + 0.001 * 0.1)
    sizes = [10, 1e3, 1e5, 1e7, 1e9]
    rates = [COSTS.slippage_rate(s, 1e6) for s in sizes]
    assert rates == sorted(rates) and rates[-1] == 0.005
    assert COSTS.slippage_rate(1e4, float("nan")) == 0.005
    stress = LiquidityCostModel(0.001, 0.0005, 0.001, 0.005, 2.0)
    assert stress.slippage_rate(1e4, 1e6) == pytest.approx(2 * COSTS.slippage_rate(1e4, 1e6))


# --- engine --------------------------------------------------------------------------------


def _m(n=120, seed=0):
    p = {
        "A/USDT": daily_frame(gbm(n, seed, drift=0.002), start="2020-01-06"),
        "B/USDT": daily_frame(gbm(n, seed + 1), start="2020-01-06"),
        "C/USDT": daily_frame(gbm(n, seed + 2), start="2020-01-06"),
    }
    m = build_matrices(p)
    return m, adv30(m, 1)


def _const(w):
    return lambda t: Target(dict(w))


def _run(m, adv, fn, settings=SET, costs=COSTS, dates=None):
    dates = rebalance_dates(m.index, "weekly") if dates is None else dates
    return run_rebalance(m, adv, fn, dates, m.index[0], m.index[-1], settings, costs)


def test_orders_fill_at_the_next_open_never_the_signal_close():
    m, adv = _m()
    res = _run(m, adv, _const({"A/USDT": 0.25, "B/USDT": 0.25}))
    first_rebal = rebalance_dates(m.index, "weekly")
    first_rebal = first_rebal[first_rebal > m.index[0]][0]
    buys = res.orders[res.orders["side"] == "BUY"]
    assert buys["time_utc"].min() == first_rebal  # the next candle opens at that close time
    for o in buys.itertuples():
        assert o.reference_price == pytest.approx(m.open.at[o.time_utc + pd.Timedelta(days=1),
                                                            o.symbol])  # fmt: skip
    curve = res.equity_curve
    assert (curve["cash"] >= -1e-9).all()
    last = curve.iloc[-1]
    assert last["equity"] == pytest.approx(last["cash"] + last["gross_exposure"])


def test_caps_buffer_and_exits():
    assert enforce_caps({"A": 0.6, "B": 0.6, "C": 0.6, "D": 0.6, "E": 0.6}, 0.25, 1.0) == {
        k: pytest.approx(0.2) for k in "ABCDE"
    }
    assert enforce_caps({"A": 0.4, "B": -0.1, "C": 0.0}, 0.25, 1.0) == {"A": 0.25}
    m, adv = _m()
    calls = {"n": 0}

    def wobble(t):  # changes below the 2% buffer must not trade
        calls["n"] += 1
        return Target({"A/USDT": 0.20 + 0.005 * (calls["n"] % 2)})

    w = _run(m, adv, wobble).weights
    small = w[(w["target_weight"] - w["weight_before"]).abs() < 0.02]
    big = w[(w["target_weight"] - w["weight_before"]).abs() >= 0.02]
    assert len(small) and not small["trade"].any()
    assert len(big) and big["trade"].all()

    def exit_after(t):
        return Target({"A/USDT": 0.25} if t < m.index[40] else {})

    res = _run(m, adv, exit_after)
    assert not res.portfolio.positions  # a target of 0 always trades


def test_costs_are_charged_once_and_match_the_orders():
    m, adv = _m()
    res = _run(m, adv, _const({"A/USDT": 0.25, "B/USDT": 0.25, "C/USDT": 0.25}))
    o = res.orders
    assert res.portfolio.total_fees == pytest.approx(o["fee"].sum())
    assert res.portfolio.total_slippage == pytest.approx(o["slippage"].sum())
    # with no buffer the path is the same, so higher costs can only lower equity
    exact = RebalanceSettings(10_000.0, 0.25, 1.0, 0.0, 0.0, None)
    fn = _const({"A/USDT": 0.25})
    cheap = _run(m, adv, fn, settings=exact, costs=LiquidityCostModel(0, 0, 0, 0))
    dear = _run(m, adv, fn, settings=exact, costs=LiquidityCostModel(0.002, 0.003, 0.0, 0.003))
    assert dear.equity_curve["equity"].iloc[-1] < cheap.equity_curve["equity"].iloc[-1]


def test_breaker_goes_to_cash_then_resumes_at_the_next_rebalance():
    n = 80
    crash = np.r_[np.full(20, 100.0), np.linspace(100, 20, 10), np.full(n - 30, 20.0)]
    p = {"A/USDT": daily_frame(crash, start="2020-01-06")}
    m = build_matrices(p)
    adv = adv30(m, 1)
    res = _run(m, adv, _const({"A/USDT": 1.0}), settings=RebalanceSettings(
        10_000.0, 1.0, 1.0, 0.02, 5.0, 0.25))  # fmt: skip
    trips = [e for e in res.breaker_events if "resumed" not in e]
    resumes = [e for e in res.breaker_events if e.get("resumed")]
    assert trips and resumes
    trip_t = pd.Timestamp(trips[0]["time"])
    sells = res.orders[
        (res.orders["side"] == "SELL") & (res.orders["reason"] == "DRAWDOWN_BREAKER")
    ]
    assert sells["time_utc"].iloc[0] == trip_t  # next open after the tripping close
    resume_t = pd.Timestamp(resumes[0]["time"])
    assert resume_t > trip_t and resume_t.dayofweek == 0
    rebuys = res.orders[(res.orders["side"] == "BUY") & (res.orders["time_utc"] > trip_t)]
    assert rebuys["time_utc"].min() == resume_t  # not latched


def test_deterministic():
    m, adv = _m()
    fn = _const({"A/USDT": 0.25, "C/USDT": 0.1})
    a, b = _run(m, adv, fn), _run(m, adv, fn)
    pd.testing.assert_frame_equal(a.equity_curve, b.equity_curve)
    pd.testing.assert_frame_equal(a.orders, b.orders)
