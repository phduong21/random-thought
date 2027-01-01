"""Command-line entry point: ``quant-trading <command>``.

Commands that change data or state report what they changed. PAPER mode never places orders.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from pathlib import Path

from quant_trading import __version__

EXIT_OK = 0
EXIT_ERROR = 1


def _data_sync(args: argparse.Namespace) -> int:
    from quant_trading.data.commands import run_sync

    return run_sync(args.config, args.symbols, args.timeframes)


def _data_validate(args: argparse.Namespace) -> int:
    from quant_trading.data.commands import run_validate

    return run_validate(args.config)


def _rank_universe(args: argparse.Namespace) -> int:
    from quant_trading.data.commands import run_rank_universe

    return run_rank_universe(args.config, args.configs, freeze=args.freeze)


def _sync_panel(args: argparse.Namespace) -> int:
    from quant_trading.data.commands import run_sync_panel

    return run_sync_panel(args.configs)


def _sync_funding(args: argparse.Namespace) -> int:
    from quant_trading.data.commands import run_sync_funding

    return run_sync_funding(args.configs)


def _backtest(args: argparse.Namespace) -> int:
    from quant_trading.backtest.commands import run_backtest

    return run_backtest(
        args.strategy,
        args.symbols,
        args.period,
        configs=args.configs,
        slippage=args.slippage,
        allow_holdout=args.allow_holdout,
        notes=args.notes,
    )


def _evaluate(args: argparse.Namespace) -> int:
    from quant_trading.backtest.runner import Research
    from quant_trading.evaluation.evaluate import evaluate_validation

    research = Research(args.configs)
    if args.stage == "holdout":
        from quant_trading.evaluation.evaluate import evaluate_holdout

        res = evaluate_holdout(research, args.strategy, tuple(args.symbols))
    else:
        res = evaluate_validation(
            research, args.strategy, tuple(args.symbols), workers=args.workers
        )
    g = res["gate"]
    print(f"experiment_id={res['experiment_id']} stage={args.stage.upper()} label={res['label']}")
    print("passed: " + ("; ".join(g.passed) or "none"))
    print("failed: " + ("; ".join(g.failed) or "none"))
    print("insufficient: " + ("; ".join(g.insufficient) or "none"))
    print(f"report={res['report_dir'] / 'summary.md'}")
    return 0


def _benchmark_tests(args: argparse.Namespace) -> int:
    import json

    from quant_trading.backtest.runner import Research
    from quant_trading.evaluation.benchmark_tests import (
        candidate_block_bootstraps,
        run_benchmark_tests,
    )

    research = Research(args.configs)
    res = run_benchmark_tests(
        research, args.strategy, tuple(args.symbols), n=args.n, workers=args.workers
    )
    for period in ("development", "validation", "holdout"):
        if period not in res:
            continue
        r = res[period]
        print(
            f"{period}: strategy net={r['strategy']['net_pnl']:.0f}"
            f" trades={r['strategy']['trades']}"
            f" | random p50={r['random']['net_pnl_p5_p50_p95'][1]:.0f}"
            f" mean_trades={r['random']['mean_trades']:.1f}"
            f" | percentile net={r['percentile_net_pnl']:.1f}"
            f" expectancy={r['percentile_expectancy']:.1f} -> {r['verdict']}"
            f" | block bootstrap P(<=0)={r['block_bootstrap']['prob_mean_le_zero']}"
        )
    bb = candidate_block_bootstraps(research)
    out = Path(res["report_dir"]) / "candidate_block_bootstrap.json"
    out.write_text(json.dumps(bb, indent=2))
    for row in bb:
        print(
            f"block bootstrap {row['config']} [{row['sample']}]: months={row['months']} "
            f"trades={row['trades']} P(mean<=0)={row['prob_mean_le_zero']}"
        )
    print(f"report={res['report_dir']}")
    return 0


def _variants(args: argparse.Namespace) -> int:
    from quant_trading.backtest.runner import Research
    from quant_trading.config import VariantPlanConfig, load_config
    from quant_trading.evaluation.variants import freeze_variants, run_variant

    research = Research(args.configs)
    if args.variants_command == "freeze":
        print(f"frozen VARIANT_PLAN {freeze_variants(research, args.plan)}")
        return 0
    plan = load_config(args.plan, VariantPlanConfig)
    names = args.variant or list(plan.variants)
    for name in names:
        for stage in args.stage:
            res = run_variant(research, args.plan, name, stage)
            s = res["summary"]
            exp = s["expectancy_net_usdt"]
            print(
                f"{name} {stage}: trades={s['closed_trades']} net={s['net_pnl']:.0f} "
                f"return={s['net_return']:.2%} maxDD={s['max_drawdown']:.2%} "
                f"expectancy={'n/a' if exp is None else f'{exp:.2f}'} report={res['report']}"
            )
            if "gate" in res:
                g = res["gate"]
                print(f"  label={g['label']}")
                for k in ("passed", "failed", "insufficient"):
                    print(f"  {k}: " + ("; ".join(g[k]) or "none"))
    return 0


def _pullback(args: argparse.Namespace) -> int:
    from quant_trading.backtest.runner import Research
    from quant_trading.evaluation.pullback import (
        evaluate_pullback_holdout,
        freeze_pullback_candidates,
    )

    research = Research(args.configs)
    if args.pullback_command == "freeze-candidates":
        c = freeze_pullback_candidates(research, args.name)
        pv = c["pooled_validation"]
        print(
            f"frozen CANDIDATE_CONFIG {args.name} {c['hash'][:16]} | pooled monthly P(mean<=0)="
            f"{pv['prob_mean_le_zero']} (limit {pv['limit']}) passed={pv['passed']}"
        )
        print("labels: " + ", ".join(f"{k} {v}" for k, v in c["validation_labels"].items()))
        print("candidates: " + (", ".join(x["symbols"][0] for x in c["candidates"]) or "none"))
        return 0
    res = evaluate_pullback_holdout(research, args.name, workers=args.workers)
    cc = res["clean_check"]
    print(
        f"clean check: P(mean<=0)={cc['prob_mean_le_zero']} (limit {cc['limit']}) "
        f"net@stress={cc['total_net_at_stress']:.0f} passed={cc['passed']}"
    )
    for sym, r in res["results"].items():
        s = r["summary"]
        print(
            f"{sym} [{r['stage']}] {r['label']}: trades={s['closed_trades']} net={s['net_pnl']:.0f}"
        )
        for k in ("failed", "insufficient"):
            if r["gate"][k]:
                print(f"   {k}: " + "; ".join(r["gate"][k]))
    print(f"report={res['report_dir']}")
    return 0


def _portfolio(args: argparse.Namespace) -> int:
    import json

    from quant_trading.evaluation import portfolio_eval as pe

    r = pe.PortfolioResearch(args.configs)
    cmd = args.portfolio_command
    if cmd == "freeze":
        print(f"frozen {pe.PROTOCOL_KIND} {pe.protocol_name(r)} {pe.freeze_protocol(r)}")
        return 0
    if cmd == "develop":
        out = pe.run_development(r)
    elif cmd == "validate":
        out = pe.run_validation(r, workers=args.workers)
    else:
        out = pe.run_pseudo_oos(r)
    rows = out.get("rows") or out.get("table") or []
    print(
        f"{'run':<22}{'U':<4}{'return':>9}{'CAGR':>8}{'vol':>7}{'Sharpe':>8}{'maxDD':>8}"
        f"{'expo':>6}{'turn/y':>8}{'cost%':>7}"
    )
    for x in rows:

        def f(k, fmt, x=x):
            v = x.get(k)
            width = int(fmt.split(".")[0])
            return format(v, fmt) if isinstance(v, (int, float)) else "-".rjust(width)

        print(
            f"{x['run']:<22}{x.get('universe', ''):<4}{f('net_return', '9.1%')}{f('cagr', '8.1%')}"
            f"{f('vol', '7.1%')}{f('sharpe', '8.2f')}{f('max_dd', '8.1%')}"
            f"{f('avg_exposure', '6.0%')}{f('turnover_per_year', '8.1f')}"
            f"{f('cost_share', '7.1%')}"
        )
    if cmd == "validate":
        for k, res in out["results"].items():
            print(f"{k}: {res['label']}")
            for part in ("passed", "failed", "insufficient"):
                print(f"  {part}: " + ("; ".join(res[part]) or "none"))
        print(f"S3 enabled: {out['s3_enabled']} (bootstrap {out['s3_vs_p_bootstrap']})")
    if cmd == "pseudo-oos":
        print(json.dumps(out["survivorship_u3"], indent=1))
    print(
        "report="
        + str(
            r.reports / {"develop": "development", "validate": "validation"}.get(cmd, "pseudo_oos")
        )
    )
    return 0


def _freeze(args: argparse.Namespace) -> int:
    from quant_trading.backtest.runner import Research
    from quant_trading.evaluation.protocol import freeze_protocol

    research = Research(args.configs)
    print(f"frozen EVALUATION_PROTOCOL {freeze_protocol(args.configs, research.ledger, args.name)}")
    return 0


def _freeze_candidates(args: argparse.Namespace) -> int:
    from quant_trading.backtest.runner import Research
    from quant_trading.evaluation.evaluate import freeze_candidates

    out = freeze_candidates(Research(args.configs), args.name)
    print(f"frozen CANDIDATE_CONFIG {out['hash']}")
    for c in out["candidates"]:
        print(
            f"  {c['strategy']} {c['timeframe']} {','.join(c['symbols'])} {c['config_hash'][:12]}"
        )
    return 0


def _research_summary(args: argparse.Namespace) -> int:
    from pathlib import Path

    from quant_trading.config import BacktestConfig, load_config
    from quant_trading.evaluation.ledger import Ledger
    from quant_trading.reporting.research_summary import write_research_summary

    bt = load_config(Path(args.configs) / "backtest.yaml", BacktestConfig)
    reports = Path(bt.reports_dir)
    path = write_research_summary(
        Ledger(reports / "ledger.sqlite"), reports / "research_summary.md"
    )
    print(path.read_text())
    return 0


def _paper(args: argparse.Namespace) -> int:
    from quant_trading.paper.reconciliation import reconcile_account
    from quant_trading.paper.report import operations_report
    from quant_trading.paper.simulator import PaperTrader

    trader = PaperTrader(args.configs, args.config)
    print("PAPER / SIMULATED mode: no exchange orders are ever submitted.")
    if args.reset_breaker:
        trader.db.add_manual_reset(
            args.reset_breaker, trader.clock().isoformat(), args.note or "manual reset after review"
        )
        print(f"recorded manual circuit-breaker reset for {args.reset_breaker}")
        return 0
    if args.report:
        rec = {
            a["account"]: reconcile_account(trader, a["account"])
            for a in trader.db.query("SELECT account FROM accounts")
        }
        print(operations_report(trader, rec))
        return 0
    if args.loop:
        trader.run_forever()
        return 0
    res = trader.cycle()
    for a in res.accounts:
        print(f"{a.account}: {a.status} new={a.new_records} {a.error or ''}")
    print(f"cycle status={res.status} stale={res.stale} rejected={res.data_rejected}")
    return 0 if res.status == "OK" else 1


def _dashboard(args: argparse.Namespace) -> int:
    from quant_trading.paper.dashboard import serve
    from quant_trading.paper.simulator import PaperTrader

    trader = PaperTrader(args.configs, args.config)
    print("PAPER / SIMULATED mode: no exchange orders are ever submitted.")
    port = args.port or int(os.environ.get("PORT") or trader.cfg.dashboard_port)
    serve(trader, port, host=args.host, loop=not args.no_loop)
    return 0


def _export_app(args: argparse.Namespace) -> int:
    from quant_trading.paper.alerts import build_alerts
    from quant_trading.paper.dashboard import build_state
    from quant_trading.paper.mobile import export_site
    from quant_trading.paper.simulator import PaperTrader
    from quant_trading.paper.vn_market import load_or_build

    trader = PaperTrader(args.configs, args.config)
    print("PAPER / SIMULATED mode: no exchange orders are ever submitted.")
    res = trader.cycle()
    for a in res.accounts:
        print(f"{a.account}: {a.status} new={a.new_records} {a.error or ''}")
    for f in res.fetch_failures:
        print(f"fetch failed: {f}")
    if not any(a.status == "OK" for a in res.accounts):
        print("no account could run; keeping the published app as it is")
        return 1
    vn = load_or_build(Path(trader.cfg.state_dir) / "vn_market.json", trader.clock())
    print(f"vn market: {vn['asof'] if vn else 'unavailable'}")
    alerts = build_alerts(trader, vn)
    export_site(build_state(trader), Path(args.out), vn, alerts)
    print(f"cycle status={res.status}; app written to {args.out}")
    return 0


def _push(args: argparse.Namespace) -> int:
    import json
    from datetime import UTC, datetime

    from quant_trading.paper.push import send

    alerts = json.loads((Path(args.site) / "app.json").read_text())["alerts"]
    for line in send(alerts, Path(args.ledger), os.environ, datetime.now(UTC)):
        print(line)
    return 0


def _signals(args: argparse.Namespace) -> int:
    from quant_trading.config import PaperConfig, load_config
    from quant_trading.paper.report import format_signals, latest_signals
    from quant_trading.paper.store import PaperStore

    cfg = load_config(args.config, PaperConfig)
    db = PaperStore(Path(cfg.state_dir) / "paper.sqlite")
    print(format_signals(latest_signals(db)), end="")
    return 0


def _report(args: argparse.Namespace) -> int:
    from quant_trading.backtest.commands import show_report

    return show_report(args.run_id, configs=args.configs)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quant-trading",
        description="Research / backtest / PAPER trading engine. Never places real orders.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--log-level", default="INFO", help="logging level (default INFO)")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    data = sub.add_parser("data", help="fetch and validate market data")
    data_sub = data.add_subparsers(dest="data_command", required=True, metavar="ACTION")
    sync = data_sub.add_parser("sync", help="fetch/extend historical candles (incremental)")
    sync.add_argument("--config", default="configs/data.yaml")
    sync.add_argument("--symbols", nargs="+")
    sync.add_argument("--timeframes", nargs="+")
    sync.set_defaults(handler=_data_sync)
    validate = data_sub.add_parser("validate", help="validate stored candles and write a report")
    validate.add_argument("--config", default="configs/data.yaml")
    validate.set_defaults(handler=_data_validate)
    rank = data_sub.add_parser(
        "rank-universe", help="rank coins by the predeclared selection rule (PROGRESS D-08)"
    )
    rank.add_argument("--config", default="configs/universe.yaml")
    rank.add_argument("--configs", default="configs")
    rank.add_argument("--freeze", action="store_true", help="record the selection (single-use)")
    rank.set_defaults(handler=_rank_universe)
    sp = data_sub.add_parser(
        "sync-panel", help="daily candles + quote volume of the frozen coin pool (PROGRESS D-12)"
    )
    sp.add_argument("--configs", default="configs")
    sp.set_defaults(handler=_sync_panel)
    sf = data_sub.add_parser(
        "sync-funding", help="perpetual funding history for the portfolio overlay (D-12)"
    )
    sf.add_argument("--configs", default="configs")
    sf.set_defaults(handler=_sync_funding)

    bt = sub.add_parser("backtest", help="run a reproducible strategy backtest")
    bt.add_argument("--strategy", required=True, help="strategy config file")
    bt.add_argument(
        "--symbols",
        nargs="+",
        default=["BTC/USDT"],
        help="one symbol = isolated account; several = one shared account",
    )
    bt.add_argument(
        "--period",
        default="development",
        choices=["development", "validation", "development+validation", "holdout"],
    )
    bt.add_argument("--configs", default="configs", help="configuration directory")
    bt.add_argument("--slippage", type=float, help="override slippage rate per side")
    bt.add_argument(
        "--allow-holdout",
        action="store_true",
        help="required for the single frozen final-holdout evaluation",
    )
    bt.add_argument("--notes")
    bt.set_defaults(handler=_backtest)

    ev = sub.add_parser(
        "evaluate",
        help="validation-period evaluation: costs, robustness, walk-forward, provisional gates",
    )
    ev.add_argument("--strategy", required=True, help="baseline strategy config file")
    ev.add_argument("--symbols", nargs="+", default=["BTC/USDT"])
    ev.add_argument("--configs", default="configs")
    ev.add_argument(
        "--stage",
        choices=["validation", "holdout"],
        default="validation",
        help="holdout = the single final evaluation of a frozen candidate",
    )
    ev.add_argument("--workers", type=int, help="processes for random-entry simulations")
    ev.set_defaults(handler=_evaluate)

    bm = sub.add_parser(
        "benchmark-tests",
        help="random-entry benchmark, cash with yield, monthly block bootstrap (measurement only)",
    )
    bm.add_argument("--strategy", default="configs/strategies/trend_breakout_4h.yaml")
    bm.add_argument("--symbols", nargs="+", default=["BTC/USDT", "ETH/USDT"])
    bm.add_argument("--n", type=int, default=1000, help="random simulations per period")
    bm.add_argument("--workers", type=int, help="parallel processes (default: CPUs - 1)")
    bm.add_argument("--configs", default="configs")
    bm.set_defaults(handler=_benchmark_tests)

    var = sub.add_parser("variants", help="predeclared strategy variants (single holdout each)")
    var_sub = var.add_subparsers(dest="variants_command", required=True, metavar="ACTION")
    vf = var_sub.add_parser("freeze", help="record the variant plan in the ledger (once)")
    vr = var_sub.add_parser("run", help="run variants; holdout is single-use per variant")
    for v in (vf, vr):
        v.add_argument("--plan", default="configs/variants_a4h.yaml")
        v.add_argument("--configs", default="configs")
        v.set_defaults(handler=_variants)
    vr.add_argument("--variant", nargs="+", help="default: every variant in the plan")
    vr.add_argument(
        "--stage",
        nargs="+",
        default=["development", "validation"],
        choices=["development", "validation", "holdout"],
    )

    pb = sub.add_parser("pullback", help="Strategy C protocol steps after validation (D-11)")
    pb_sub = pb.add_subparsers(dest="pullback_command", required=True, metavar="ACTION")
    pf = pb_sub.add_parser("freeze-candidates", help="pooled gate + freeze C candidates")
    ph = pb_sub.add_parser("holdout", help="clean check + single holdout of each candidate")
    for x in (pf, ph):
        x.add_argument("--name", default="validation-v3-pullback")
        x.add_argument("--configs", default="configs")
        x.set_defaults(handler=_pullback)
    ph.add_argument("--workers", type=int, help="processes for random-entry simulations")

    pt = sub.add_parser("portfolio", help="systematic daily portfolio (PROGRESS D-12)")
    pt_sub = pt.add_subparsers(dest="portfolio_command", required=True, metavar="ACTION")
    for name, text in (
        ("develop", "development runs U1/U2/U3 + benchmarks (in-sample)"),
        ("freeze", "freeze the portfolio protocol before validation (once)"),
        ("validate", "single validation with the predeclared gates"),
        ("pseudo-oos", "report the already-seen 2024-12 -> 2026-10 period"),
    ):
        x = pt_sub.add_parser(name, help=text)
        x.add_argument("--configs", default="configs")
        x.add_argument("--workers", type=int)
        x.set_defaults(handler=_portfolio)

    fr = sub.add_parser(
        "freeze-protocol", help="record the robustness/evaluation protocol before validation"
    )
    fr.add_argument("--configs", default="configs")
    fr.add_argument("--name", default="v1", help="protocol version label in the ledger")
    fr.set_defaults(handler=_freeze)

    fc = sub.add_parser(
        "freeze-candidates", help="freeze validation PAPER_CANDIDATEs + holdout rules"
    )
    fc.add_argument("--configs", default="configs")
    fc.add_argument("--name", default="validation-v1", help="label of this freeze in the ledger")
    fc.set_defaults(handler=_freeze_candidates)

    rs = sub.add_parser("research-summary", help="overview of all evaluated configurations")
    rs.add_argument("--configs", default="configs")
    rs.set_defaults(handler=_research_summary)

    paper = sub.add_parser("paper", help="PAPER mode (simulated fills only): one cycle by default")
    paper.add_argument("--config", default="configs/paper.yaml")
    paper.add_argument("--configs", default="configs")
    paper.add_argument("--loop", action="store_true", help="run cycles forever")
    paper.add_argument("--report", action="store_true", help="print the operations report")
    paper.add_argument(
        "--reset-breaker", metavar="ACCOUNT", help="record a reviewed manual circuit-breaker reset"
    )
    paper.add_argument("--note")
    paper.set_defaults(handler=_paper)

    dash = sub.add_parser(
        "dashboard", help="local read-only paper dashboard (127.0.0.1) + the paper loop"
    )
    dash.add_argument("--config", default="configs/paper.yaml")
    dash.add_argument("--configs", default="configs")
    dash.add_argument("--port", type=int, help="override $PORT and dashboard_port from paper.yaml")
    dash.add_argument(
        "--host",
        default="127.0.0.1",
        help="bind address; 0.0.0.0 only inside a container behind a proxy (e.g. Railway)",
    )
    dash.add_argument("--no-loop", action="store_true", help="only serve the page")
    dash.set_defaults(handler=_dashboard)

    exp = sub.add_parser(
        "export-app", help="run one PAPER cycle and write the phone app as a static site"
    )
    exp.add_argument("--config", default="configs/paper.yaml")
    exp.add_argument("--configs", default="configs")
    exp.add_argument("--out", default="site")
    exp.set_defaults(handler=_export_app)

    psh = sub.add_parser("push", help="send new alerts of an exported app to the iPhone")
    psh.add_argument("--site", default="site")
    psh.add_argument("--ledger", default="state/pushed.json", help="ids already sent")
    psh.set_defaults(handler=_push)

    sig = sub.add_parser("signals", help="print persisted paper decisions")
    sig.add_argument("--latest", action="store_true", default=True)
    sig.add_argument("--config", default="configs/paper.yaml")
    sig.set_defaults(handler=_signals)

    rep = sub.add_parser("report", help="print a stored run report")
    rep.add_argument("--run-id", required=True)
    rep.add_argument("--format", choices=["md"], default="md")
    rep.add_argument("--configs", default="configs")
    rep.set_defaults(handler=_report)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    from quant_trading.logging_utils import configure_logging

    args = build_parser().parse_args(argv)
    configure_logging(args.log_level)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
