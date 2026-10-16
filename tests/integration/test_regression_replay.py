"""Frozen-dataset regression: Strategy A + risk engine must reproduce the expected trade ledger
trade-by-trade (requirements 14.2 / 14.3). Regenerate expected_trades.csv ONLY for an
intentional, versioned logic change: `uv run python -m tests.fixtures.regression.replay`."""

from pathlib import Path

import pandas as pd
import pytest

from quant_trading.decision.models import Action
from quant_trading.reporting.report import trades_frame
from tests.fixtures.regression.replay import replay

HERE = Path(__file__).resolve().parents[1] / "fixtures" / "regression"


def test_replay_matches_frozen_trade_ledger():
    actual = trades_frame(replay())
    expected = pd.read_csv(HERE / "expected_trades.csv")
    assert len(actual) == len(expected) > 20
    for col in ("symbol", "signal_time_utc", "entry_time_utc", "exit_time_utc", "exit_reasons"):
        assert actual[col].tolist() == expected[col].tolist(), col
    for col in (
        "quantity",
        "entry_fill_price",
        "exit_fill_price",
        "stop_price",
        "net_pnl",
        "gross_pnl",
        "entry_fee",
        "exit_fee",
    ):
        assert actual[col].to_numpy() == pytest.approx(expected[col].to_numpy(), abs=1e-6), col


def test_every_entry_decision_satisfies_the_persisted_rules():
    res = replay()
    entries = [d for d in res.decisions if d.action == Action.ENTER_LONG]
    assert entries
    for d in entries:
        f = d.features
        assert f["close"] > f["ema_slow"]
        assert f["ema_fast"] > f["ema_slow"]
        assert f["close"] > f["breakout_level"]
        assert d.risk.status == "APPROVED"
        assert (
            d.position_sizing.estimated_stop_loss_usdt
            <= 0.005 * d.position_sizing.equity_usdt + 1e-9
        )


def test_every_close_exit_satisfies_the_persisted_rules():
    res = replay()
    exits = [
        d
        for d in res.decisions
        if d.action == Action.EXIT_LONG and d.execution_status == "PENDING_NEXT_OPEN"
    ]
    assert exits
    for d in exits:
        f = d.features
        assert f["close"] < f["exit_channel_low"] or f["close"] < f["ema_slow"]
