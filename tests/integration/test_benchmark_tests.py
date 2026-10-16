"""Random-entry benchmark end to end on the synthetic project (PROGRESS P13.2)."""

import pandas as pd
import pytest

from quant_trading.backtest.runner import Research, RunSpec
from quant_trading.evaluation.benchmark_tests import run_benchmark_tests
from tests.fixtures.project import build_project


@pytest.fixture(scope="module")
def research(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("bench")
    cfg = build_project(tmp)
    # the benchmark mirrors Strategy A: use a small trend_breakout config
    return Research(cfg), cfg


def test_benchmark_is_reproducible_and_matches_the_runner(research, tmp_path):
    r, cfg = research
    path = str(cfg / "strategies" / "small_trend_4h.yaml")
    kw = dict(n=12, periods=("development",), out_root=tmp_path)
    serial = run_benchmark_tests(r, path, ("BTC/USDT", "ETH/USDT"), workers=1, **kw)
    parallel = run_benchmark_tests(r, path, ("BTC/USDT", "ETH/USDT"), workers=2, **kw)
    a = pd.read_csv(f"{serial['report_dir']}/random_entry_development.csv")
    b = pd.read_csv(f"{parallel['report_dir']}/random_entry_development.csv")
    pd.testing.assert_frame_equal(a, b)
    assert len(a) == 12 and a["seed"].tolist() == list(range(12))
    # the strategy reference inside the benchmark equals a normal backtest run
    out = r.run(RunSpec(path, ("BTC/USDT", "ETH/USDT"), "development", write_report=False))
    dev = serial["development"]["strategy"]
    assert dev["trades"] == out.metrics["trades"]["closed_trades"]
    assert dev["net_pnl"] == pytest.approx(sum(t.net_pnl for t in out.result.trades))
    assert serial["development"]["verdict"] in {
        "ENTRY_HAS_VALUE",
        "WEAK_INCONCLUSIVE",
        "NO_EVIDENCE_OVER_RANDOM",
    }
    assert r.ledger.freezes("BENCHMARK_PLAN")
    assert any(e["stage"] == "BENCHMARK_TESTS" for e in r.ledger.evaluations())
