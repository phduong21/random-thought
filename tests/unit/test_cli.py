import subprocess
import sys

import pytest

from quant_trading import __version__
from quant_trading.cli import build_parser, main

EXPECTED_COMMANDS = {
    "data",
    "backtest",
    "evaluate",
    "freeze-protocol",
    "freeze-candidates",
    "research-summary",
    "benchmark-tests",
    "variants",
    "pullback",
    "portfolio",
    "paper",
    "dashboard",
    "export-app",
    "push",
    "signals",
    "report",
}


def test_parser_lists_all_required_commands():
    parser = build_parser()
    sub_action = next(a for a in parser._actions if a.dest == "command")
    assert set(sub_action.choices) == EXPECTED_COMMANDS
    data_action = next(a for a in sub_action.choices["data"]._actions if a.dest == "data_command")
    assert set(data_action.choices) == {
        "sync",
        "validate",
        "rank-universe",
        "sync-panel",
        "sync-funding",
    }


def test_help_runs_via_module():
    out = subprocess.run(
        [sys.executable, "-m", "quant_trading.cli", "--help"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for cmd in EXPECTED_COMMANDS:
        assert cmd in out


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_dashboard_binds_locally_by_default():
    args = build_parser().parse_args(["dashboard"])
    assert args.host == "127.0.0.1" and args.port is None and not args.no_loop
