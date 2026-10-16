import io

from quant_trading.backtest.commands import run_backtest, show_report
from quant_trading.cli import main
from tests.fixtures.project import build_project


def test_backtest_and_report_commands(tmp_path, capsys):
    cfg = build_project(tmp_path)
    out = io.StringIO()
    rc = run_backtest(
        str(cfg / "strategies" / "small_trend_4h.yaml"),
        ["BTC/USDT"],
        "development",
        configs=str(cfg),
        out=out,
    )
    assert rc == 0
    text = out.getvalue()
    assert "status=COMPLETED" in text and "report=" in text
    run_id = text.split("experiment_id=")[1].split()[0]
    rep = io.StringIO()
    assert show_report(run_id, configs=str(cfg), out=rep) == 0
    assert "# Backtest" in rep.getvalue()
    assert main(["report", "--run-id", "nope", "--configs", str(cfg)]) == 1


def test_cli_refuses_holdout_without_flag(tmp_path):
    import pytest

    from quant_trading.backtest.runner import HoldoutAccessError

    cfg = build_project(tmp_path)
    with pytest.raises(HoldoutAccessError):
        main(
            [
                "backtest",
                "--strategy",
                str(cfg / "strategies" / "small_trend_4h.yaml"),
                "--period",
                "holdout",
                "--configs",
                str(cfg),
            ]
        )
