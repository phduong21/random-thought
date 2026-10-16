"""Dashboard: plain-language advice from persisted decisions, positions from fills, loop timing."""

from datetime import UTC, datetime, timedelta

from quant_trading.paper.dashboard import advise, cycle_due, open_positions

PARAMS = {"initial_stop_atr_multiple": 2.0, "max_entry_gap_atr": 0.5}
T0 = datetime(2026, 10, 15, 16, tzinfo=UTC)


def decision(action, codes, **kw):
    base = {
        "action": action,
        "reason_codes": codes,
        "execution_status": "NOT_APPLICABLE",
        "features": {
            "close": 100.0,
            "atr": 4.0,
            "breakout_level": 98.0,
            "exit_channel_low": 90.0,
            "ema_slow": 92.0,
        },
        "rule_results": {},
        "stop_loss_price": None,
    }
    base.update(kw)
    return base


def test_no_decision_yet():
    assert advise(None, None, params=PARAMS, equity=10_000)["kind"] == "NO_DATA"


def test_buy_signal_states_entry_band_size_and_stop():
    d = decision(
        "ENTER_LONG",
        ["TREND_FILTER_PASSED", "CLOSE_BREAKOUT_CONFIRMED"],
        execution_status="PENDING_NEXT_OPEN",
        stop_loss_price=92.0,
        position_sizing={"quantity": 12.5, "notional_usdt": 1250.0, "risk_budget_usdt": 50.0},
    )
    a = advise(d, None, params=PARAMS, equity=10_000)
    assert a["kind"] == "BUY"
    text = " ".join(a["steps"])
    assert "98.00 – 102.00" in text  # breakout level .. close + 0.5 * ATR
    assert "12.50000" in text and "12.5% vốn" in text  # 1250 / 10000
    assert "− 8.00" in text  # 2 x ATR below the actual fill
    assert "0.5% vốn" in text


def test_hold_states_stop_and_close_exit_level():
    d = decision("HOLD", ["POSITION_HELD"], stop_loss_price=85.0)
    a = advise(d, {"quantity": 1}, params=PARAMS, equity=10_000)
    assert a["kind"] == "HOLD"
    assert "85.00" in a["steps"][0]
    assert "92.00" in a["steps"][1]  # max(exit channel low 90, EMA slow 92)


def test_exit_pending_and_stop_triggered():
    sell = advise(
        decision("EXIT_LONG", ["DONCHIAN_EXIT"], execution_status="PENDING_NEXT_OPEN"),
        {"quantity": 1},
        params=PARAMS,
        equity=10_000,
    )
    assert sell["kind"] == "SELL" and "thủng đáy" in sell["why"]
    stopped = advise(
        decision("EXIT_LONG", ["STOP_LOSS"], execution_status="STOP_TRIGGERED"),
        None,
        params=PARAMS,
        equity=10_000,
    )
    assert stopped["kind"] == "STOPPED"


def test_wait_lists_conditions_and_breakout_trigger():
    rules = {
        "features_finite": True,
        "close_above_ema_slow": True,
        "ema_fast_above_ema_slow": True,
        "close_above_breakout_level": False,
    }
    a = advise(
        decision("NO_TRADE", ["NO_ENTRY_SETUP"], rule_results=rules),
        None,
        params=PARAMS,
        equity=10_000,
    )
    assert a["kind"] == "WAIT"
    assert [c["ok"] for c in a["conditions"]] == [True, True, False]
    assert "98.00" in a["steps"][1]


def test_blocked_candidate_names_the_blocker():
    a = advise(
        decision(
            "NO_TRADE",
            ["TREND_FILTER_PASSED", "CLOSE_BREAKOUT_CONFIRMED", "OPEN_RISK_LIMIT"],
        ),
        None,
        params=PARAMS,
        equity=10_000,
    )
    assert a["kind"] == "BLOCKED"
    assert "rủi ro đang mở" in a["steps"][0]


def order(t, side, status="FILLED", symbol="BTC/USDT", price=100.0):
    return {
        "event_time_utc": t.isoformat(),
        "side": side,
        "status": status,
        "symbol": symbol,
        "quantity": 1.0,
        "fill_price": price,
        "notional_usdt": price,
    }


def test_open_positions_from_fills():
    h = timedelta(hours=4)
    orders = [
        order(T0, "BUY"),
        order(T0 + h, "SELL"),
        order(T0 + 2 * h, "BUY", price=110.0),
        order(T0 + 3 * h, "BUY", status="CANCELLED", symbol="ETH/USDT"),
    ]
    pos = open_positions(orders)
    assert list(pos) == ["BTC/USDT"]
    assert pos["BTC/USDT"]["entry_price"] == 110.0


def test_cycle_due_rules():
    ok = {"status": "OK", "started_at_utc": T0.isoformat()}
    next_close = T0 + timedelta(hours=4)
    assert cycle_due(T0, None, next_close)  # never ran
    assert cycle_due(T0, {**ok, "status": "DEGRADED"}, next_close)  # retry after failure
    assert not cycle_due(T0 + timedelta(minutes=5), ok, next_close)
    assert cycle_due(T0 + timedelta(minutes=15), ok, next_close)  # periodic recheck
    late = {"status": "OK", "started_at_utc": (next_close - timedelta(minutes=1)).isoformat()}
    assert not cycle_due(next_close, late, next_close)  # within the close grace
    assert cycle_due(next_close + timedelta(seconds=30), late, next_close)


def test_trade_rows_realized_pnl_matches_cash_accounting():
    from quant_trading.paper.dashboard import trade_rows

    buy = {**order(T0, "BUY", price=100.0), "notional_usdt": 1000.0, "fee_usdt": 1.0}
    sell = {
        **order(T0 + timedelta(hours=4), "SELL", price=110.0),
        "notional_usdt": 1100.0,
        "fee_usdt": 1.1,
        "reason_codes": ["DONCHIAN_EXIT"],
    }
    rows = trade_rows([sell, buy])  # input order does not matter
    assert [r["side"] for r in rows] == ["BUY", "SELL"]
    assert rows[0]["pnl"] is None
    assert abs(rows[1]["pnl"] - (1100.0 - 1.1 - 1000.0 - 1.0)) < 1e-9


def test_prices_keep_precision_for_low_priced_coins():
    from quant_trading.paper.dashboard import fmt_price

    assert fmt_price(62_345.678) == "62,345.68"
    assert fmt_price(2.34567) == "2.3457"  # e.g. XRP, NEAR
    assert fmt_price(0.081234) == "0.081234"  # e.g. DOGE
    assert fmt_price(None) == "n/a"


C_PARAMS = {
    "initial_stop_atr_multiple": 2.0,
    "max_entry_gap_atr": 0.5,
    "exit_channel_lookback": 12,
    "max_holding_bars": 240,
}


def c_decision(action, codes, **kw):
    base = {
        "action": action,
        "reason_codes": codes,
        "execution_status": "NOT_APPLICABLE",
        "features": {
            "open": 99.0,
            "high": 101.5,
            "low": 98.0,
            "close": 100.0,
            "atr": 2.0,
            "exit_channel_low": 95.0,
            "htf_ema_slow": 90.0,
        },
        "rule_results": {},
        "stop_loss_price": None,
    }
    base.update(kw)
    return base


def test_strategy_c_buy_band_uses_signal_low_and_gap():
    d = c_decision(
        "ENTER_LONG",
        ["HTF_REGIME_PASSED", "PULLBACK_SETUP_CONFIRMED", "REVERSAL_CONFIRMED"],
        execution_status="PENDING_NEXT_OPEN",
    )
    a = advise(d, None, params=C_PARAMS, equity=10_000, strategy="trend_pullback")
    assert a["kind"] == "BUY"
    assert "98.00" in a["steps"][0] and "101.00" in a["steps"][0]  # low[t] .. close + 0.5 ATR


def test_strategy_c_hold_lists_its_three_exits():
    d = c_decision("HOLD", ["POSITION_HELD"], stop_loss_price=96.0)
    a = advise(d, {"quantity": 1}, params=C_PARAMS, equity=10_000, strategy="trend_pullback")
    text = " ".join(a["steps"])
    assert "96.00" in text and "95.00" in text and "90.00" in text and "240" in text


def test_strategy_c_wait_names_the_next_trigger():
    rules = {
        "features_finite": True,
        "htf_close_above_ema_slow": True,
        "htf_ema_fast_above_ema_slow": True,
        "oversold_setup": True,
        "close_above_prev_high": False,
        "close_above_open": True,
    }
    d = c_decision("NO_TRADE", ["NO_ENTRY_SETUP"], rule_results=rules)
    a = advise(d, None, params=C_PARAMS, equity=10_000, strategy="trend_pullback")
    assert a["kind"] == "WAIT" and "101.50" in a["steps"][1]  # close above high[t]
    assert [c["label"] for c in a["conditions"]][:2] == [
        "Giá 4h đóng trên EMA100 của 4h",
        "EMA20 4h nằm trên EMA100 4h",
    ]
    off = advise(
        c_decision(
            "NO_TRADE",
            ["NO_ENTRY_SETUP"],
            rule_results={**rules, "htf_close_above_ema_slow": False},
        ),
        None,
        params=C_PARAMS,
        equity=10_000,
        strategy="trend_pullback",
    )
    assert "4h chưa tăng" in off["steps"][1]
