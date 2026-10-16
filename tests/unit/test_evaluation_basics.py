"""Splits, holdout protection, benchmarks, metrics and the ledger."""

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from quant_trading.backtest.benchmarks import buy_and_hold_curve, equal_weight_curve
from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.metrics import (
    drawdown_series,
    equity_metrics,
    max_drawdown_duration,
    monthly_returns,
    trade_metrics,
)
from quant_trading.backtest.portfolio import Trade
from quant_trading.config import SplitConfig
from quant_trading.evaluation.ledger import Ledger, code_version
from quant_trading.evaluation.selection import HoldoutLeakError, select_parameters
from quant_trading.evaluation.splits import SplitBoundaries, compute_boundaries
from tests.fixtures.engine_stubs import frame

T0 = datetime(2024, 1, 1, tzinfo=UTC)


# --- splits -------------------------------------------------------------------------------


def _manifest(entries):
    return {
        "entries": [
            {"symbol": s, "timeframe": tf, "first_open_utc": a, "last_open_utc": b}
            for s, tf, a, b in entries
        ]
    }


def test_boundaries_use_common_range_across_all_datasets():
    m = _manifest(
        [
            ("BTC/USDT", "1h", "2020-01-01T00:00:00+00:00", "2024-12-31T23:00:00+00:00"),
            ("ETH/USDT", "1h", "2020-03-05T07:00:00+00:00", "2024-12-31T23:00:00+00:00"),
            ("BTC/USDT", "4h", "2020-01-01T00:00:00+00:00", "2024-12-31T16:00:00+00:00"),
        ]
    )
    b = compute_boundaries(m, SplitConfig(development=0.6, validation=0.2, holdout=0.2))
    assert b.start == pd.Timestamp("2020-03-05", tz="UTC")
    assert b.end == pd.Timestamp("2024-12-31", tz="UTC")
    assert b.start < b.development_end < b.validation_end < b.end
    total = (b.end - b.start).days
    assert abs((b.development_end - b.start).days - 0.6 * total) <= 1
    for t in (b.development_end, b.validation_end):
        assert t == t.floor("D")


def test_windows_are_contiguous_and_non_overlapping():
    b = SplitBoundaries(
        *(
            pd.Timestamp(x, tz="UTC")
            for x in ("2020-01-01", "2022-01-01", "2023-01-01", "2024-01-01")
        )
    )
    d, v, h = b.window("development"), b.window("validation"), b.window("holdout")
    assert d[1] == v[0] and v[1] == h[0]
    assert b.window("development+validation") == (d[0], v[1])


# --- holdout protection ----------------------------------------------------------------------


def test_parameter_selection_refuses_holdout_window():
    b = SplitBoundaries(
        *(
            pd.Timestamp(x, tz="UTC")
            for x in ("2020-01-01", "2022-01-01", "2023-01-01", "2024-01-01")
        )
    )
    score = lambda c, s, e: c  # noqa: E731
    best, scored = select_parameters([1, 3, 2], score, b.window("validation"), b)
    assert best == 3
    with pytest.raises(HoldoutLeakError):
        select_parameters([1, 2], score, (b.start, b.end), b)


def test_changing_holdout_data_cannot_change_selected_parameters():
    b = SplitBoundaries(
        *(
            pd.Timestamp(x, tz="UTC")
            for x in ("2020-01-01", "2022-01-01", "2023-01-01", "2024-01-01")
        )
    )
    rng = np.random.default_rng(0)
    idx = pd.date_range("2020-01-01", "2024-01-01", freq="D", tz="UTC")
    base = pd.Series(rng.normal(size=len(idx)), index=idx)

    def make_score(series):
        return lambda c, s, e: float((series[(series.index > s) & (series.index <= e)] * c).sum())

    altered = base.copy()
    altered[altered.index > b.validation_end] *= -100  # rewrite the holdout
    w = b.window("development+validation")
    assert (
        select_parameters([-1, 1], make_score(base), w, b)[0]
        == select_parameters([-1, 1], make_score(altered), w, b)[0]
    )


# --- benchmarks ------------------------------------------------------------------------------


def test_buy_and_hold_includes_entry_and_exit_costs():
    f = frame([(100, 101, 99, 100), (100, 111, 99, 110), (110, 121, 109, 120)])
    costs = CostModel(0.001, 0.0005)
    curve = buy_and_hold_curve(f, 1000.0, costs)
    fill = 100 * 1.0005
    qty = 1000 / (fill * 1.001)
    assert curve.iloc[0] == pytest.approx(qty * 100)
    sell = qty * 120 * 0.9995
    assert curve.iloc[-1] == pytest.approx(sell * 0.999)
    assert curve.iloc[-1] < 1000 * 1.2  # costs reduce the raw 20% move


def test_buy_and_hold_respects_window():
    f = frame([(100, 101, 99, 100)] * 3 + [(200, 201, 199, 200)] * 3)
    start = pd.Timestamp(T0) + pd.Timedelta(hours=3)
    curve = buy_and_hold_curve(f, 1000.0, CostModel(0, 0), start=start)
    assert len(curve) == 3 and curve.iloc[-1] == pytest.approx(1000.0)


def test_equal_weight_splits_capital():
    f = frame([(100, 101, 99, 100), (100, 101, 99, 100)])
    g = frame([(50, 51, 49, 50), (50, 51, 49, 75)])
    c = equal_weight_curve({"A": f, "B": g}, 1000.0, CostModel(0, 0))
    assert c.iloc[-1] == pytest.approx(500 + 750)


# --- metrics ----------------------------------------------------------------------------------


def _trade(net, gross=None, hours=10, sym="BTC/USDT"):
    t0 = T0
    return Trade(
        sym,
        t0,
        t0,
        t0 + timedelta(hours=hours),
        1.0,
        100,
        100,
        100,
        100,
        0.1,
        0.1,
        0.05,
        0.05,
        net if gross is None else gross,
        net,
        hours * 3600,
        ("X",),
        ("Y",),
        90,
    )


def test_trade_metrics_hand_computed():
    trades = [_trade(30), _trade(-10), _trade(-10), _trade(50), _trade(-5)]
    m = trade_metrics(trades, 10_000)
    assert m["closed_trades"] == 5
    assert m["win_rate"] == pytest.approx(0.4)
    assert m["avg_win_usdt"] == pytest.approx(40)
    assert m["avg_loss_usdt"] == pytest.approx(-25 / 3)
    assert m["profit_factor"] == pytest.approx(80 / 25)
    assert m["expectancy_net_usdt"] == pytest.approx(55 / 5)
    assert m["payoff_ratio"] == pytest.approx(40 / (25 / 3))
    assert m["max_consecutive_losses"] == 2
    assert m["largest_winner_share_of_net_profit"] == pytest.approx(50 / 55)
    assert m["net_pnl_without_largest_winner"] == pytest.approx(5)
    assert m["total_fees"] == pytest.approx(1.0)


def test_no_trades_metrics_are_null_not_zero():
    m = trade_metrics([], 10_000)
    assert m["win_rate"] is None and m["profit_factor"] is None


def test_equity_metrics_hand_computed():
    idx = pd.date_range("2024-01-01 01:00", periods=4, freq="h", tz="UTC")
    eq = pd.Series([1010.0, 1000.0, 1020.0, 990.0], index=idx)
    m = equity_metrics(eq, 1000.0, "1h")
    assert m["net_return"] == pytest.approx(-0.01)
    assert m["max_drawdown"] == pytest.approx(990 / 1020 - 1)
    r = np.array([0.01, 1000 / 1010 - 1, 0.02, 990 / 1020 - 1])
    assert m["sharpe"] == pytest.approx(r.mean() / r.std(ddof=1) * math.sqrt(8760))
    down = math.sqrt(np.mean(np.minimum(r, 0) ** 2))
    assert m["sortino"] == pytest.approx(r.mean() / down * math.sqrt(8760))
    assert m["annualized_return"] is None  # window < 180 days


def test_drawdown_and_duration():
    idx = pd.date_range("2024-01-01", periods=5, freq="D", tz="UTC")
    eq = pd.Series([100.0, 120.0, 90.0, 110.0, 125.0], index=idx)
    dd = drawdown_series(eq, 100.0)
    assert dd.min() == pytest.approx(-0.25)
    assert max_drawdown_duration(eq, 100.0) == pd.Timedelta(days=2)


def test_monthly_returns():
    idx = pd.to_datetime(["2024-01-15", "2024-01-31", "2024-02-10"], utc=True)
    m = monthly_returns(pd.Series([105.0, 110.0, 121.0], index=idx), 100.0)
    assert m["return"].round(6).tolist() == [0.1, 0.1]


# --- ledger -----------------------------------------------------------------------------------


def test_ledger_records_every_run_and_holdout_status(tmp_path):
    led = Ledger(tmp_path / "ledger.sqlite")
    rec = {
        "experiment_id": "e1",
        "strategy": {"name": "s", "version": "1"},
        "timeframe": "4h",
        "symbols": ["BTC/USDT"],
        "config_hash": "h",
        "code_version": code_version(),
    }
    led.record_experiment(rec, status="COMPLETED", metrics={"x": 1})
    led.record_experiment({**rec, "experiment_id": "e2"}, status="FAILED", error="boom")
    assert [r["status"] for r in led.experiments()] == ["COMPLETED", "FAILED"]
    assert led.get("e2")["error"] == "boom"
    assert led.holdout_status("s", "4h") == "UNTOUCHED"
    led.record_holdout_access("e3", "s", "4h", ["BTC/USDT"], "cfgA")
    assert led.holdout_status("s", "4h") == "EVALUATED_ONCE"
    led.record_holdout_access("e4", "s", "4h", ["BTC/USDT"], "cfgB")
    assert led.holdout_status("s", "4h") == "CONTAMINATED"
    # per symbol group (P13.4): other coins' holdout is still untouched / used once
    assert led.holdout_status("s", "4h", ["SOL/USDT"]) == "UNTOUCHED"
    led.record_holdout_access("e5", "s", "4h", ["SOL/USDT", "ADA/USDT"], "cfgC")
    assert led.holdout_status("s", "4h", ["SOL/USDT"]) == "EVALUATED_ONCE"
    assert led.holdout_status("s", "4h", ["BTC/USDT"]) == "CONTAMINATED"
    h = led.record_freeze("ROBUSTNESS_MATRIX", "A", {"k": [1, 2]})
    assert led.freezes("ROBUSTNESS_MATRIX")[0]["content_hash"] == h


def test_code_version_reports_source_hash():
    cv = code_version()
    assert len(cv["source_hash"]) == 64
    assert "git_dirty" in cv and "lock_hash" in cv


def test_research_summary_uses_holdout_label_when_present(tmp_path):
    from quant_trading.reporting.research_summary import build_research_summary

    led = Ledger(tmp_path / "l.sqlite")
    for stage, label in (("VALIDATION", "PAPER_CANDIDATE"), ("FINAL_HOLDOUT", "REJECTED")):
        led.record_evaluation(
            stage=stage,
            strategy="s",
            timeframe="4h",
            symbols=["BTC/USDT"],
            cfg_hash="h",
            base_experiment_id=f"e-{stage}",
            label=label,
            gate={"failed": ["x"]},
            report_path=str(tmp_path / stage),
        )
    led.record_evaluation(
        stage="VALIDATION",
        strategy="s",
        timeframe="1h",
        symbols=["ETH/USDT"],
        cfg_hash="h2",
        base_experiment_id="e3",
        label="REJECTED",
        gate={"failed": ["y"]},
        report_path=str(tmp_path / "v"),
    )
    text = build_research_summary(led)
    assert "| s | 4h | BTC/USDT | PAPER_CANDIDATE | REJECTED | **REJECTED**" in text
    assert "not run (not a candidate)" in text


def test_repository_uses_frozen_split_boundaries():
    from pathlib import Path

    from quant_trading.config import FrozenSplits, load_config

    root = Path(__file__).resolve().parents[2]
    fs = load_config(root / "configs" / "splits.yaml", FrozenSplits)
    assert fs.validation_end.isoformat() == "2024-12-14T00:00:00+00:00"
    assert fs.end.isoformat() == "2026-10-15T00:00:00+00:00"


def test_frozen_splits_must_be_ordered():
    from quant_trading.config import ConfigError, FrozenSplits, parse_config

    with pytest.raises(ConfigError):
        parse_config(
            {
                "start": "2020-01-01T00:00:00Z",
                "development_end": "2019-01-01T00:00:00Z",
                "validation_end": "2021-01-01T00:00:00Z",
                "end": "2022-01-01T00:00:00Z",
            },
            FrozenSplits,
        )
