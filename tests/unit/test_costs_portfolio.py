from datetime import UTC, datetime, timedelta

import pytest

from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.portfolio import AccountingError, Portfolio

T = datetime(2024, 1, 1, tzinfo=UTC)
COSTS = CostModel(fee_rate_per_side=0.001, slippage_rate_per_side=0.0005)


def test_slippage_is_adverse_and_applied_once_per_side():
    assert COSTS.buy_fill_price(100.0) == pytest.approx(100.05)
    assert COSTS.sell_fill_price(100.0) == pytest.approx(99.95)
    assert COSTS.fee(1000.0) == pytest.approx(1.0)


def test_round_trip_charges_exactly_once_per_side():
    p = Portfolio(10_000, COSTS)
    p.buy("BTC/USDT", 2.0, 100.0, T, stop_price=90.0)
    # entry: fill 100.05, notional 200.10, fee 0.2001, slippage 0.10
    assert p.cash == pytest.approx(10_000 - 200.10 - 0.2001)
    _, tr = p.sell_all("BTC/USDT", 110.0, T + timedelta(hours=5), ["DONCHIAN_EXIT"])
    # exit: fill 109.945, notional 219.89, fee 0.21989, slippage 0.11
    assert tr.entry_fee == pytest.approx(0.2001)
    assert tr.exit_fee == pytest.approx(0.21989)
    assert tr.entry_slippage == pytest.approx(0.10)
    assert tr.exit_slippage == pytest.approx(0.11)
    assert tr.gross_pnl == pytest.approx(20.0)
    assert tr.net_pnl == pytest.approx(219.89 - 0.21989 - 200.10 - 0.2001)
    assert len(p.fills) == 2
    assert p.total_fees == pytest.approx(0.2001 + 0.21989)
    assert p.total_slippage == pytest.approx(0.21)
    assert p.cash == pytest.approx(10_000 + tr.net_pnl)
    assert tr.holding_seconds == 5 * 3600


def test_net_equals_gross_minus_fees_minus_slippage():
    p = Portfolio(10_000, COSTS)
    p.buy("BTC/USDT", 1.5, 200.0, T, stop_price=150.0)
    _, tr = p.sell_all("BTC/USDT", 180.0, T + timedelta(hours=1), ["STOP_LOSS"])
    assert tr.net_pnl == pytest.approx(tr.gross_pnl - tr.fees - tr.slippage)


def test_zero_costs_net_equals_gross():
    p = Portfolio(1000, CostModel(0.0, 0.0))
    p.buy("ETH/USDT", 1.0, 100.0, T, stop_price=90.0)
    _, tr = p.sell_all("ETH/USDT", 105.0, T, ["X"])
    assert tr.net_pnl == pytest.approx(tr.gross_pnl) == pytest.approx(5.0)


def test_mark_to_market_equity_and_exposure():
    p = Portfolio(10_000, COSTS)
    p.buy("BTC/USDT", 10.0, 100.0, T, stop_price=90.0)
    p.update_mark("BTC/USDT", 120.0)
    assert p.positions_value() == pytest.approx(1200.0)
    assert p.equity() == pytest.approx(p.cash + 1200.0)
    assert p.unrealized_net_pnl() == pytest.approx(1200 - 1000.5 - 1.0005)
    p.reconcile()


def test_shared_cash_across_symbols():
    p = Portfolio(1_000, COSTS)
    p.buy("BTC/USDT", 4.0, 100.0, T, stop_price=90.0)  # ~400.6
    p.buy("ETH/USDT", 5.0, 100.0, T, stop_price=90.0)  # ~500.75
    with pytest.raises(AccountingError, match="already open"):
        p.buy("ETH/USDT", 0.1, 100.0, T, stop_price=90.0)
    assert p.cash == pytest.approx(1_000 - 400.2 - 0.4002 - 500.25 - 0.50025)


def test_cannot_spend_more_cash_than_available():
    p = Portfolio(100, COSTS)
    with pytest.raises(AccountingError, match="insufficient cash"):
        p.buy("BTC/USDT", 1.0, 100.0, T, stop_price=90.0)
    assert p.cash == 100 and not p.positions


def test_cannot_sell_without_position():
    p = Portfolio(100, COSTS)
    with pytest.raises(AccountingError):
        p.sell_all("BTC/USDT", 100.0, T, ["X"])


def test_reconcile_detects_tampering():
    p = Portfolio(10_000, COSTS)
    p.buy("BTC/USDT", 1.0, 100.0, T, stop_price=90.0)
    p.cash += 5.0
    with pytest.raises(AccountingError):
        p.reconcile()


def test_higher_costs_never_improve_net_for_identical_trades():
    results = []
    for fee, slip in [(0.0, 0.0), (0.001, 0.0005), (0.001, 0.001), (0.001, 0.002)]:
        p = Portfolio(10_000, CostModel(fee, slip))
        p.buy("BTC/USDT", 1.0, 100.0, T, stop_price=90.0)
        p.sell_all("BTC/USDT", 103.0, T, ["X"])
        results.append(p.cash)
    assert results == sorted(results, reverse=True)
