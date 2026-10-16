"""Per-run artifacts and the human-readable summary (STRATEGY_SPEC 13, requirements 12.1)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from quant_trading.backtest.engine import BacktestResult
from quant_trading.backtest.metrics import drawdown_series, monthly_returns
from quant_trading.config import StrategyConfig

DISCLAIMER = (
    "Historical simulation only. Results do not guarantee future performance and are not "
    "financial advice. No real orders were placed."
)


def _pct(x: float | None, digits: int = 2) -> str:
    return "n/a" if x is None else f"{x * 100:.{digits}f}%"


def _num(x: float | None, digits: int = 2) -> str:
    return "n/a" if x is None else f"{x:,.{digits}f}"


def _flatten_decisions(result: BacktestResult) -> pd.DataFrame:
    rows = []
    for d in result.decisions:
        r = d.to_record()
        for k in (
            "strategy",
            "features",
            "rule_results",
            "entry",
            "position_sizing",
            "risk",
            "data",
        ):
            r[k] = json.dumps(r[k], sort_keys=True)
        r["reason_codes"] = ",".join(r["reason_codes"])
        r["warnings"] = json.dumps(r["warnings"])
        rows.append(r)
    return pd.DataFrame(rows)


def trades_frame(result: BacktestResult) -> pd.DataFrame:
    rows = []
    for t in result.trades:
        rows.append(
            {
                "symbol": t.symbol,
                "signal_time_utc": t.signal_time.isoformat() if t.signal_time else None,
                "entry_time_utc": t.entry_time.isoformat(),
                "exit_time_utc": t.exit_time.isoformat(),
                "quantity": t.quantity,
                "entry_reference_price": t.entry_reference_price,
                "entry_fill_price": t.entry_fill_price,
                "exit_reference_price": t.exit_reference_price,
                "exit_fill_price": t.exit_fill_price,
                "stop_price": t.stop_price,
                "entry_fee": t.entry_fee,
                "exit_fee": t.exit_fee,
                "slippage": t.slippage,
                "gross_pnl": t.gross_pnl,
                "net_pnl": t.net_pnl,
                "holding_hours": t.holding_seconds / 3600,
                "entry_reasons": ",".join(t.entry_reasons),
                "exit_reasons": ",".join(t.exit_reasons),
            }
        )
    return pd.DataFrame(rows)


def write_run_report(
    out_dir: Path,
    *,
    record: dict[str, Any],
    metrics: dict[str, Any],
    result: BacktestResult,
    benchmarks: dict[str, pd.Series],
    manifest: dict,
    strategy_cfg: StrategyConfig,
    status: str,
    extra_sections: list[str] | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    eq0 = result.initial_equity
    curve = result.equity_curve
    (out_dir / "config.yaml").write_text(yaml.safe_dump(record, sort_keys=True, allow_unicode=True))
    (out_dir / "metrics.json").write_text(
        json.dumps(metrics, indent=2, sort_keys=True, default=str)
    )
    (out_dir / "data_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
    _flatten_decisions(result).to_parquet(out_dir / "decisions.parquet", index=False)
    pd.DataFrame([o.model_dump(mode="json") for o in result.orders]).to_csv(
        out_dir / "orders.csv", index=False
    )
    tf = trades_frame(result)
    tf.to_csv(out_dir / "trades.csv", index=False)
    curve.to_csv(out_dir / "equity_curve.csv", index=False)
    if not curve.empty:
        eq = pd.Series(curve["equity"].to_numpy(), index=pd.DatetimeIndex(curve["close_time_utc"]))
        drawdown_series(eq, eq0).rename_axis("close_time_utc").reset_index().to_csv(
            out_dir / "drawdown.csv", index=False
        )
        monthly_returns(eq, eq0).to_csv(out_dir / "monthly_returns.csv", index=False)
        bm = pd.DataFrame(benchmarks)
        bm.index.name = "close_time_utc"
        bm.to_csv(out_dir / "benchmarks.csv")
    else:
        (out_dir / "drawdown.csv").write_text("close_time_utc,drawdown\n")
        (out_dir / "monthly_returns.csv").write_text("month,start_equity,end_equity,return\n")
    log_lines = [json.dumps(i, sort_keys=True) for i in result.invalidations]
    log_lines += [
        json.dumps(e, sort_keys=True, default=str)
        for e in metrics.get("circuit_breaker_events", [])
    ]
    (out_dir / "logs.txt").write_text("\n".join(log_lines) + ("\n" if log_lines else ""))
    (out_dir / "summary.md").write_text(
        render_summary(record, metrics, manifest, strategy_cfg, status, extra_sections or [])
    )
    return out_dir


def render_summary(
    record: dict[str, Any],
    metrics: dict[str, Any],
    manifest: dict,
    strategy_cfg: StrategyConfig,
    status: str,
    extra_sections: list[str],
) -> str:
    e, t = metrics["equity"], metrics["trades"]
    s = record["strategy"]
    lines = [
        f"# Backtest {record['experiment_id']}",
        "",
        f"> {DISCLAIMER}",
        "",
        f"**Run status:** {status}   **Screening label:** RESEARCH_ONLY (single backtest; no "
        "out-of-sample gate evaluated in this run)",
        "",
        "## 1. Strategy",
        f"- {s['name']} v{s['version']} (config hash `{s['config_hash'][:16]}`), "
        f"timeframe `{record['timeframe']}`, symbols {', '.join(record['symbols'])} "
        f"({record['account_model']})",
        f"- Hypothesis: {(strategy_doc(strategy_cfg))}",
        "",
        "## 2. Dates and splits (UTC, bar close times)",
        f"- Evaluated window: ({record['window']['start']}, {record['window']['end']}] — "
        f"period `{record['period']}`; touches holdout: {record['touches_holdout']}",
        f"- Split boundaries: {record['split_boundaries']}",
        "",
        "## 3. Data quality",
        f"- Manifest `{record['manifest_id']}` (accepted={manifest['accepted']}), source "
        f"{record['data_source']['exchange']} public candles",
        f"- Bars in window: {metrics['bars_in_window']}; warm-up decisions inside window "
        f"(not tradable): {metrics['warmup_decisions_in_window']}; required warm-up "
        f"{metrics['warmup_bars_required']} bars",
    ]
    for ent in manifest["entries"]:
        if ent["symbol"] in record["symbols"] and ent["timeframe"] == record["timeframe"]:
            q = ent["quality"]
            lines.append(
                f"- {ent['symbol']} {ent['timeframe']}: {q['missing_bars']} missing bars in "
                f"{len(q['gaps'])} gaps (excluded, never filled); "
                f"{len(ent['assessment']['segments'])} segments"
            )
    lines += [
        f"- Invalidated segments in this run: {len(metrics['invalidations'])}",
        "",
        "## 4. Parameters",
        "```yaml",
        yaml.safe_dump(s["parameters"], sort_keys=True).strip(),
        "```",
        f"Run config hash `{record['config_hash']}`. Warm-up: {record['warmup']['warmup_bars']} "
        f"bars ≈ {record['warmup']['warmup_hours']:.0f} h.",
        "",
        "## 5. Costs and execution",
        f"- Fee {record['costs']['fee_rate_per_side'] * 1e4:.1f} bps/side "
        f"({record['costs']['fee_assumption']}); slippage "
        f"{record['costs']['slippage_rate_per_side'] * 1e4:.1f} bps/side",
        f"- Execution: {record['execution']}",
        "- Not modelled: order-book depth/liquidity, partial fills, historical changes of exchange "
        "filters (current filters applied to all history), latency.",
        "",
        "## 6. Results (net of fees and slippage)",
        f"- Initial equity {_num(record['initial_equity_usdt'])} USDT → final "
        f"{_num(e.get('final_equity'))} USDT; net return {_pct(e.get('net_return'))}; "
        f"annualized {_pct(e.get('annualized_return'))}",
        f"- Max drawdown {_pct(e.get('max_drawdown'))} (longest underwater "
        f"{_num(e.get('max_drawdown_duration_days'), 1)} days); annualized volatility "
        f"{_pct(e.get('annualized_volatility'))}",
        f"- Sharpe {_num(e.get('sharpe'))}, Sortino {_num(e.get('sortino'))} "
        f"({e.get('sharpe_assumptions', '')})",
        f"- Closed trades {t['closed_trades']}; win rate {_pct(t.get('win_rate'), 1)}; "
        f"expectancy {_num(t.get('expectancy_net_usdt'))} USDT/trade; profit factor "
        f"{_num(t.get('profit_factor'))}; payoff {_num(t.get('payoff_ratio'))}",
        f"- Gross PnL {_num(t.get('total_gross_pnl'))}; fees {_num(t.get('total_fees'))}; "
        f"slippage {_num(t.get('total_slippage'))}; net PnL {_num(t.get('total_net_pnl'))} USDT",
        f"- Exposure: in market {_pct(metrics['exposure'].get('exposure_time_share'), 1)} of "
        f"bars; avg gross exposure {_pct(metrics['exposure'].get('avg_gross_exposure_share'), 1)}"
        f"; avg holding {_num(t.get('avg_holding_hours'), 1)} h; turnover "
        f"{_num(t.get('turnover_x_initial_equity'))}× initial equity",
        f"- Max consecutive losses {t.get('max_consecutive_losses', 'n/a')}; worst trade "
        f"{_num(t.get('worst_trade_net_usdt'))}; best trade {_num(t.get('best_trade_net_usdt'))}",
        f"- Risk/data blocks: {metrics['risk_blocks'] or 'none'}; circuit breaker events: "
        f"{len(metrics['circuit_breaker_events'])}",
        "",
        "### Benchmarks (same window, same initial equity, same costs)",
        "| Benchmark | Net return | Max DD | Sharpe | Strategy − benchmark |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, b in metrics["benchmarks"].items():
        lines.append(
            f"| {name} | {_pct(b['net_return'])} | {_pct(b['max_drawdown'])} | "
            f"{_num(b['sharpe'])} | {_pct(b['strategy_minus_benchmark_return'])} |"
        )
    lines += [
        "",
        "Buy-and-hold benchmarks are fully invested; the strategy is in the market only "
        f"{_pct(metrics['exposure'].get('exposure_time_share'), 1)} of the time, so compare "
        "drawdown and exposure, not raw return alone.",
        "",
        "## 7. Per-symbol results",
    ]
    if metrics["per_symbol"]:
        for sym, ps in metrics["per_symbol"].items():
            lines.append(
                f"- {sym}: {ps['closed_trades']} trades, net {_num(ps['net_pnl'])} USDT, win rate "
                f"{_pct(ps['win_rate'], 1)}"
            )
    else:
        lines.append("- No closed trades.")
    lines += [
        "",
        "## 8–9. Walk-forward, cost sensitivity, parameter robustness",
        "- Not part of this single run (see evaluation reports, Phase 8).",
        "",
        "## 10. Concentration",
        f"- Largest winner share of net profit: "
        f"{_pct(t.get('largest_winner_share_of_net_profit'), 1)}; net PnL without the largest "
        f"winner: {_num(t.get('net_pnl_without_largest_winner'))} USDT (diagnostic only)",
        "",
        "## 11. Failure modes and limitations",
        "- OHLC bars hide the intrabar path; stops use conservative gap/touch rules.",
        "- Known strategy failure modes are listed in STRATEGY_SPEC for this hypothesis.",
        (
            f"- Closed trades = {t['closed_trades']}: below the 30-trade screening floor, not "
            "enough to judge an edge."
            if t["closed_trades"] < 30
            else f"- Closed trades = {t['closed_trades']} (in-sample count; overlapping market "
            "periods across symbols/timeframes are not independent evidence)."
        ),
        *extra_sections,
        "",
        "## 12. Does the evidence justify paper testing?",
        "- **Not from this run alone.** A single backtest is not out-of-sample evidence. Still "
        "missing: validation-period results, walk-forward windows, cost stress and parameter "
        "robustness, then a single frozen holdout evaluation.",
        "",
    ]
    return "\n".join(lines)


def strategy_doc(cfg: StrategyConfig) -> str:
    if cfg.name == "trend_breakout_mtf":
        return (
            "Strategy A breakout entries taken only when the latest completed higher-timeframe "
            "bar is in an uptrend (variant; fails if the filter only removes good trades)."
        )
    if cfg.name == "trend_breakout":
        return (
            "after an uptrend is established, a close above the prior rolling high may indicate "
            "continuation (fails in choppy markets, late entries, cost drag, outlier dependence)."
        )
    return (
        "in an uptrend, an oversold close below the lower Bollinger band that recovers may revert "
        "toward the mean (fails in persistent sell-offs or regime changes)."
    )
