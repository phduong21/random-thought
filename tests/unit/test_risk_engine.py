"""Risk engine tests — STRATEGY_SPEC 7 and 12.3."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.engine import BacktestEngine, EngineConfig
from quant_trading.config import MarketSpec, RiskConfig, load_config, parse_config
from quant_trading.decision.models import ReasonCode
from quant_trading.risk.base import EntryContext, OpenPositionRisk
from quant_trading.risk.engine import RiskEngine, round_down
from tests.fixtures.engine_stubs import ScriptedStrategy, flat, frame

ROOT = Path(__file__).resolve().parents[2]
RISK = load_config(ROOT / "configs" / "risk.yaml", RiskConfig)
COSTS = CostModel(0.001, 0.0005)
MARKETS = {
    "BTC/USDT": MarketSpec(
        tick_size=Decimal("0.01"),
        qty_step=Decimal("0.00001"),
        min_qty=Decimal("0.00001"),
        max_qty=Decimal("9000"),
        min_notional=Decimal("5"),
    ),
    "ETH/USDT": MarketSpec(
        tick_size=Decimal("0.01"),
        qty_step=Decimal("0.0001"),
        min_qty=Decimal("0.0001"),
        max_qty=Decimal("9000"),
        min_notional=Decimal("5"),
    ),
}
T = datetime(2024, 1, 1, 1, tzinfo=UTC)


def engine(cfg=RISK, equity=10_000.0):
    return RiskEngine(cfg, COSTS, MARKETS, initial_equity=equity)


def ctx(**kw):
    base = dict(
        symbol="BTC/USDT",
        time=T,
        phase="NEXT_OPEN",
        reference_price=50_000.0,
        stop_distance=1_000.0,
        equity=10_000.0,
        cash=10_000.0,
        open_positions=(),
        pending_entries=0,
    )
    base.update(kw)
    return EntryContext(**base)


def lpu(fill, stop):
    sf = stop * (1 - 0.0005)
    return fill - sf + fill * 0.001 + sf * 0.001


# --- sizing formula -------------------------------------------------------------------------


def test_sizing_matches_spec_formula_and_logs_intermediates():
    r = engine().evaluate_entry(ctx())
    assert r.approved
    fill = 50_000 * 1.0005
    expected_lpu = lpu(fill, fill - 1000)
    assert r.sizing.estimated_loss_per_unit_usdt == pytest.approx(expected_lpu)
    assert r.sizing.risk_budget_usdt == pytest.approx(50.0)
    raw = 50.0 / expected_lpu
    assert r.quantity == round_down(raw, Decimal("0.00001"))
    assert r.quantity <= raw
    assert r.sizing.binding_constraint == "risk_per_trade"
    assert r.sizing.notional_usdt == pytest.approx(r.quantity * fill)


def test_1_loss_to_stop_never_exceeds_risk_budget_after_rounding_and_costs():
    eng = engine()
    for price in (123.45, 2_000.0, 31_337.7, 68_000.0):
        for dist_frac in (0.003, 0.01, 0.05):
            r = eng.evaluate_entry(
                ctx(reference_price=price, stop_distance=price * dist_frac, symbol="ETH/USDT")
            )
            if r.approved:
                assert r.sizing.estimated_stop_loss_usdt <= 0.005 * 10_000 + 1e-9


def test_rounding_is_down_to_exchange_step():
    assert round_down(0.123456789, Decimal("0.00001")) == 0.12345
    assert round_down(1.99999, Decimal("0.0001")) == 1.9999
    assert round_down(-1.0, Decimal("0.1")) == 0.0


def test_position_notional_cap_binds_for_tight_stops():
    # very tight stop -> raw qty huge -> capped at 50% of equity
    r = engine().evaluate_entry(ctx(stop_distance=50.0))
    assert r.approved
    assert r.sizing.binding_constraint == ReasonCode.POSITION_NOTIONAL_LIMIT.value
    assert r.sizing.notional_usdt <= 5_000 + 1e-6


# --- portfolio limits (#2, #3) ---------------------------------------------------------------


def test_2_total_open_risk_including_candidate_never_exceeds_cap():
    eng = engine()
    first = eng.evaluate_entry(ctx())
    pos = OpenPositionRisk(
        "BTC/USDT", first.quantity, 50_000, 50_000 * 1.0005, 50_000 * 1.0005 - 1000
    )
    second = eng.evaluate_entry(
        ctx(symbol="ETH/USDT", reference_price=3_000, stop_distance=60, open_positions=(pos,))
    )
    assert second.approved
    total = eng.open_risk((pos,)) + second.sizing.estimated_stop_loss_usdt
    assert total <= 0.010 * 10_000 + 1e-9


def test_open_risk_cap_blocks_when_budget_used():
    eng = engine()
    big = OpenPositionRisk("BTC/USDT", 0.1, 50_000, 50_000, 49_000)  # ~110 USDT open risk
    r = eng.evaluate_entry(
        ctx(symbol="ETH/USDT", reference_price=3_000, stop_distance=60, open_positions=(big,))
    )
    assert not r.approved and r.checks_failed == [ReasonCode.OPEN_RISK_LIMIT]


def test_3_btc_and_eth_share_gross_exposure_and_cash():
    eng = engine()
    held = OpenPositionRisk("BTC/USDT", 0.17, 50_000, 50_000, 49_990)  # 8,500 notional, tiny risk
    r = eng.evaluate_entry(
        ctx(
            symbol="ETH/USDT",
            reference_price=3_000,
            stop_distance=3,
            open_positions=(held,),
            cash=1_400,
        )
    )
    assert r.approved
    # gross cap 9,000 - 8,500 = 500 remaining; cash 1,400 would allow more
    assert r.sizing.binding_constraint == ReasonCode.GROSS_EXPOSURE_LIMIT.value
    assert r.sizing.notional_usdt <= 500 + 1e-6


def test_max_open_positions_counts_pending_entries():
    eng = engine()
    held = OpenPositionRisk("BTC/USDT", 0.01, 50_000, 50_000, 49_000)
    r = eng.evaluate_entry(ctx(symbol="ETH/USDT", open_positions=(held,), pending_entries=1))
    assert r.checks_failed == [ReasonCode.MAX_OPEN_POSITIONS]


def test_position_already_open_is_blocked():
    held = OpenPositionRisk("BTC/USDT", 0.01, 50_000, 50_000, 49_000)
    r = engine().evaluate_entry(ctx(open_positions=(held,)))
    assert r.checks_failed == [ReasonCode.POSITION_ALREADY_OPEN]


# --- hard blocks (#4) ----------------------------------------------------------------------


def test_4_insufficient_cash():
    r = engine().evaluate_entry(ctx(cash=3.0))
    assert not r.approved and r.checks_failed == [ReasonCode.INSUFFICIENT_CASH]


def test_4_invalid_stop():
    for dist in (0.0, -10.0, 60_000.0, float("nan")):
        r = engine().evaluate_entry(ctx(stop_distance=dist))
        assert r.checks_failed == [ReasonCode.INVALID_STOP]


def test_4_stale_data():
    r = engine().evaluate_entry(ctx(data_valid=False))
    assert r.checks_failed == [ReasonCode.STALE_MARKET_DATA]


def test_4_missing_market_config():
    r = engine().evaluate_entry(ctx(symbol="XRP/USDT"))
    assert r.checks_failed == [ReasonCode.INVALID_RISK_CONFIG]


def test_4_missing_risk_config_raises():
    with pytest.raises(ValueError, match="INVALID_RISK_CONFIG"):
        RiskEngine(None, COSTS, MARKETS, 10_000)


def test_below_min_notional_is_never_rounded_up():
    # equity 500 -> risk budget 2.5; wide stop -> tiny quantity -> notional < 5 USDT
    r = engine(equity=500).evaluate_entry(
        ctx(equity=500, cash=500, reference_price=50_000, stop_distance=40_000)
    )
    assert r.checks_failed == [ReasonCode.BELOW_MIN_NOTIONAL]
    assert r.quantity is None


def test_4_drawdown_pause_blocks_entries_but_keeps_reason():
    eng = engine()
    t = T
    eng.on_bar_close(t.replace(hour=0), 10_000)
    eng.on_bar_close(t + timedelta(hours=1), 8_400)  # -16% vs HWM 10,000
    assert eng.entries_paused
    r = eng.evaluate_entry(ctx(equity=8_400, cash=8_400))
    assert r.checks_failed == [ReasonCode.DRAWDOWN_CIRCUIT_BREAKER]
    assert eng.breaker_events[0]["type"] == "ENTRY_PAUSED_DRAWDOWN"


def test_drawdown_uses_daily_high_water_mark_and_latches():
    eng = engine()
    day = datetime(2024, 1, 2, tzinfo=UTC)
    eng.on_bar_close(day, 11_000)  # midnight -> HWM 11,000
    eng.on_bar_close(day + timedelta(hours=5), 12_000)  # intraday peak is not a daily mark
    assert eng.high_water_mark == 11_000
    eng.on_bar_close(day + timedelta(hours=6), 9_400)  # -14.5% -> not paused
    assert not eng.entries_paused
    eng.on_bar_close(day + timedelta(hours=7), 9_340)  # -15.09% -> paused
    assert eng.entries_paused
    eng.on_bar_close(day + timedelta(days=1), 12_000)  # recovery does not un-pause
    assert eng.entries_paused
    eng.manual_reset(day + timedelta(days=1), 12_000)
    assert not eng.entries_paused


def test_daily_loss_limit_optional_guardrail():
    cfg = parse_config({**RISK.model_dump(), "max_daily_loss_pct": 0.02}, RiskConfig)
    eng = engine(cfg)
    day = datetime(2024, 1, 2, tzinfo=UTC)
    eng.on_bar_close(day, 10_000)
    eng.on_bar_close(day + timedelta(hours=3), 9_790)
    assert eng.entries_paused
    eng.on_bar_close(day + timedelta(days=1), 9_800)  # new UTC day resets the daily limit
    assert not eng.entries_paused


# --- strategies cannot bypass risk (P5.8) ----------------------------------------------------


def test_every_entry_goes_through_risk_engine():
    class Spy(RiskEngine):
        calls = []

        def evaluate_entry(self, c):
            Spy.calls.append(c.phase)
            return super().evaluate_entry(c)

    risk = Spy(RISK, COSTS, MARKETS, 10_000)
    bars = flat(20, 100.0)
    eng = BacktestEngine(
        ScriptedStrategy(entries=[3, 10], exits=[6], stop_distance=2.0),
        risk,
        COSTS,
        EngineConfig("acct", 10_000.0),
    )
    res = eng.run({"BTC/USDT": frame(bars)})
    buys = [o for o in res.orders if o.side == "BUY" and o.status == "FILLED"]
    assert len(buys) == 2
    # each fill was preceded by a signal-time check and a next-open sizing check
    assert Spy.calls.count("SIGNAL_CLOSE") == 2 and Spy.calls.count("NEXT_OPEN") == 2
    for t in res.trades:
        assert t.quantity * (t.entry_fill_price - (t.stop_price * (1 - 0.0005))) <= 50.0 + 1e-6
