"""End-to-end: load -> validate -> features -> strategy -> risk -> decisions -> report."""

import json

import pandas as pd
import pytest

from quant_trading.backtest.runner import DataRejectedError, HoldoutAccessError, Research, RunSpec
from quant_trading.decision.models import Action
from tests.fixtures.project import build_project

REQUIRED_FILES = [
    "summary.md",
    "metrics.json",
    "config.yaml",
    "data_manifest.json",
    "decisions.parquet",
    "trades.csv",
    "equity_curve.csv",
    "drawdown.csv",
    "monthly_returns.csv",
    "logs.txt",
]


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("proj")
    cfg = build_project(tmp)
    return tmp, cfg


@pytest.fixture(scope="module")
def research(project):
    _, cfg = project
    return Research(cfg)


def spec(project, **kw):
    _, cfg = project
    base = dict(
        strategy_path=str(cfg / "strategies" / "small_trend_4h.yaml"),
        symbols=("BTC/USDT",),
        period="development",
    )
    base.update(kw)
    return RunSpec(**base)


def test_full_pipeline_produces_trades_report_and_ledger_row(project, research):
    out = research.run(spec(project))
    assert out.status == "COMPLETED"
    assert out.metrics["trades"]["closed_trades"] > 0
    for f in REQUIRED_FILES:
        assert (out.report_dir / f).exists(), f
    trades = pd.read_csv(out.report_dir / "trades.csv")
    curve = pd.read_csv(out.report_dir / "equity_curve.csv")
    # reconciliation: trades net PnL == equity change
    assert trades["net_pnl"].sum() == pytest.approx(out.result.final_equity - 10_000, abs=1e-6)
    assert out.metrics["reconciliation"]["difference"] == pytest.approx(0, abs=1e-6)
    assert len(curve) > 0
    row = research.ledger.get(out.experiment_id)
    assert row["status"] == "COMPLETED" and row["manifest_id"] == research.manifest["manifest_id"]
    rec = json.loads(row["record_json"])
    for key in ("costs", "risk", "window", "split_boundaries", "code_version", "warmup"):
        assert key in rec
    dec = pd.read_parquet(out.report_dir / "decisions.parquet")
    assert dec["idempotency_key"].is_unique
    assert set(dec["display_action"]) <= {"BUY", "HOLD", "EXIT", "NO_TRADE"}


def test_decisions_and_orders_respect_window(project, research):
    out = research.run(spec(project, write_report=False))
    start, end = research.boundaries.window("development")
    closes = [pd.Timestamp(d.signal_candle_close_utc) for d in out.result.decisions]
    assert min(closes) > start and max(closes) <= end
    for o in out.result.orders:
        assert pd.Timestamp(o.event_time_utc) <= end


def test_holdout_requires_explicit_permission_and_is_recorded(project, research):
    with pytest.raises(HoldoutAccessError):
        research.run(spec(project, period="holdout"))
    out = research.run(spec(project, period="holdout", allow_holdout=True, write_report=False))
    assert out.record["touches_holdout"] is True
    assert out.record["holdout_status_after_run"] == "EVALUATED_ONCE"


def test_reproducible_results(project, research):
    a = research.run(spec(project, write_report=False))
    b = Research(project[1]).run(spec(project, write_report=False))
    assert [d.to_record() for d in a.result.decisions] == [
        d.to_record() for d in b.result.decisions
    ]
    assert a.result.trades == b.result.trades
    assert a.metrics["equity"] == b.metrics["equity"]
    assert a.metrics["trades"] == b.metrics["trades"]


def test_higher_slippage_never_improves_net_result(project, research):
    finals = []
    for slip in (0.0005, 0.001, 0.002):
        out = research.run(spec(project, slippage_override=slip, write_report=False))
        finals.append((out.result.final_equity, out.metrics["trades"]["total_slippage"]))
    # sizing adapts to costs, so compare the trade set first: with identical entries net must fall
    assert finals[0][0] >= finals[2][0]
    assert finals[0][1] < finals[2][1]


def test_net_metrics_always_include_costs(project, research):
    out = research.run(spec(project, write_report=False))
    t = out.metrics["trades"]
    assert t["total_fees"] > 0 and t["total_slippage"] > 0
    assert t["total_net_pnl"] == pytest.approx(
        t["total_gross_pnl"] - t["total_fees"] - t["total_slippage"], abs=1e-6
    )


def test_fills_never_precede_signals(project, research):
    out = research.run(spec(project, symbols=("BTC/USDT", "ETH/USDT"), write_report=False))
    by_id = {d.decision_id: d for d in out.result.decisions}
    buys = [o for o in out.result.orders if o.side == "BUY"]
    assert buys
    for o in buys:
        d = by_id[o.decision_id]
        assert d.action == Action.ENTER_LONG
        assert pd.Timestamp(o.event_time_utc) >= pd.Timestamp(d.signal_candle_close_utc)
    for t in out.result.trades:
        assert t.entry_time >= t.signal_time


def test_combined_account_shares_risk_budget(project, research):
    out = research.run(spec(project, symbols=("BTC/USDT", "ETH/USDT"), write_report=False))
    assert out.record["account_model"] == "combined shared account"
    curve = out.result.equity_curve
    assert (curve["open_positions"] <= 2).all()
    assert (curve["gross_exposure"] <= curve["equity"] * 0.9 + 1e-6).all()


def test_rejected_data_blocks_run(tmp_path):
    from quant_trading.data.storage import CandleStore

    cfg = build_project(tmp_path, n_hours=24 * 120)
    store = CandleStore(tmp_path / "data")
    p = store.path("binance", "BTC/USDT", "4h")
    df = pd.read_parquet(p)
    df.drop(index=range(100, 160)).to_parquet(p, index=False)  # ~8% missing -> rejected
    r = Research(cfg)
    assert not r.manifest["accepted"]
    with pytest.raises(DataRejectedError):
        r.run(RunSpec(str(cfg / "strategies" / "small_trend_4h.yaml"), ("BTC/USDT",)))


def test_more_coins_in_the_data_config_do_not_change_btc_benchmarks(project, research, tmp_path):
    import yaml

    from quant_trading.config import MarketsConfig, load_config

    base = research.run(spec(project, write_report=False))
    cfg = build_project(tmp_path, extra_symbols=("SOL/USDT",))
    assert "SOL/USDT" in load_config(cfg / "markets.yaml", MarketsConfig).markets
    wider = Research(cfg).run(
        RunSpec(str(cfg / "strategies" / "small_trend_4h.yaml"), ("BTC/USDT",), "development")
    )
    keys = {"buy_and_hold_BTC", "buy_and_hold_ETH", "equal_weight_BTC_ETH", "cash"}
    assert set(base.benchmarks) == set(wider.benchmarks) == keys
    for k in keys:
        pd.testing.assert_series_equal(base.benchmarks[k], wider.benchmarks[k])
    # a run on the new coin also gets its own buy-and-hold benchmark
    strat = yaml.safe_load((cfg / "strategies" / "small_trend_4h.yaml").read_text())
    strat["symbols"] = ["SOL/USDT"]
    (cfg / "strategies" / "small_trend_4h_sol.yaml").write_text(yaml.safe_dump(strat))
    sol = Research(cfg).run(
        RunSpec(str(cfg / "strategies" / "small_trend_4h_sol.yaml"), ("SOL/USDT",), "development")
    )
    assert set(sol.benchmarks) == keys | {"buy_and_hold_SOL"}


def test_risk_overrides_apply_per_run_and_change_the_run_hash(project, research):
    base = research.run(spec(project, write_report=False))
    wider = research.run(
        spec(
            project,
            symbols=("BTC/USDT", "ETH/USDT"),
            write_report=False,
            risk_overrides={"max_open_positions": 4, "max_portfolio_open_risk_pct": 0.02},
        )
    )
    assert wider.record["risk"]["max_open_positions"] == 4
    assert wider.record["risk"]["max_portfolio_open_risk_pct"] == 0.02
    assert base.record["risk"]["max_open_positions"] == 2  # risk.yaml untouched
    assert research.risk_cfg.max_open_positions == 2
    with pytest.raises(Exception, match="max_open_positions"):
        research.run(spec(project, write_report=False, risk_overrides={"max_open_positions": 0}))
