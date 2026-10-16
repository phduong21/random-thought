"""``quant-trading backtest`` and ``quant-trading report``."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TextIO

from quant_trading.backtest.runner import Research, RunSpec
from quant_trading.config import BacktestConfig, load_config
from quant_trading.evaluation.ledger import Ledger


def _pct(x):
    return "n/a" if x is None else f"{x * 100:.2f}%"


def run_backtest(
    strategy: str,
    symbols: list[str],
    period: str,
    *,
    configs: str = "configs",
    slippage: float | None = None,
    allow_holdout: bool = False,
    notes: str | None = None,
    out: TextIO = sys.stdout,
) -> int:
    research = Research(configs)
    res = research.run(
        RunSpec(
            strategy_path=strategy,
            symbols=tuple(symbols),
            period=period,
            allow_holdout=allow_holdout,
            slippage_override=slippage,
            notes=notes,
        )
    )
    e, t = res.metrics["equity"], res.metrics["trades"]
    print(
        f"experiment_id={res.experiment_id} status={res.status} mode=BACKTEST (simulated)", file=out
    )
    print(f"window={res.record['window']} manifest={res.record['manifest_id']}", file=out)
    print(
        f"net_return={_pct(e.get('net_return'))} max_drawdown={_pct(e.get('max_drawdown'))} "
        f"closed_trades={t['closed_trades']} expectancy_usdt={t.get('expectancy_net_usdt')} "
        f"fees={t.get('total_fees'):.2f} slippage={t.get('total_slippage'):.2f}",
        file=out,
    )
    print(f"report={res.report_dir / 'summary.md'}", file=out)
    return 0 if res.status == "COMPLETED" else 1


def show_report(run_id: str, *, configs: str = "configs", out: TextIO = sys.stdout) -> int:
    bt = load_config(Path(configs) / "backtest.yaml", BacktestConfig)
    ledger = Ledger(Path(bt.reports_dir) / "ledger.sqlite")
    row = ledger.get(run_id)
    if row is None:
        print(f"unknown run id {run_id}", file=sys.stderr)
        return 1
    path = Path(row["report_path"] or "") / "summary.md"
    if not path.exists():
        print(f"run {run_id} has no report on disk (status {row['status']})", file=sys.stderr)
        return 1
    out.write(path.read_text())
    return 0
