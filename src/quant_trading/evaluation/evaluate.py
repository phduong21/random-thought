"""Out-of-sample evaluation: cost sensitivity, robustness, walk-forward, sub-periods,
concentration/bootstrap and the provisional promotion gate (requirements 8, STRATEGY_SPEC 10).

Protocol (frozen in the ledger before any validation run, see ``protocol.py``):
- the baseline config is fixed a priori; the validation period is its primary OOS sample;
- cost scenarios and one-at-a-time parameter variants are predeclared in robustness.yaml;
- walk-forward covers development + validation only (rolling 24m train / 3m test / 3m step) and
  reports both the fixed baseline and the train-window selection among predeclared variants;
- the final holdout is evaluated once, only for frozen candidates.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from quant_trading.backtest.runner import ExperimentOutput, Research, RunSpec
from quant_trading.config import (
    GateConfig,
    PullbackValidationGate,
    RobustnessConfig,
    StrategyConfig,
    StrategyProtocolConfig,
    config_hash,
    load_config,
)
from quant_trading.evaluation.protocol import assert_protocol_unchanged, strategy_protocol
from quant_trading.evaluation.selection import select_parameters
from quant_trading.evaluation.splits import SplitBoundaries

LABELS = ("RESEARCH_ONLY", "INSUFFICIENT_EVIDENCE", "REJECTED", "PAPER_CANDIDATE")
BOOTSTRAP_SAMPLES = 5000
BOOTSTRAP_SEED = 12345
REGIME_THRESHOLD = 0.05  # monthly benchmark return > +5% bull, < -5% bear, else sideways


def _summ(out: ExperimentOutput) -> dict[str, Any]:
    t, e = out.metrics["trades"], out.metrics["equity"]
    return {
        "experiment_id": out.experiment_id,
        "status": out.status,
        "closed_trades": t["closed_trades"],
        "net_pnl": t["total_net_pnl"],
        "expectancy_net_usdt": t.get("expectancy_net_usdt"),
        "profit_factor": t.get("profit_factor"),
        "win_rate": t.get("win_rate"),
        "net_return": e.get("net_return"),
        "max_drawdown": e.get("max_drawdown"),
        "total_fees": t["total_fees"],
        "total_slippage": t["total_slippage"],
    }


# --------------------------------------------------------------------------------------
# components
# --------------------------------------------------------------------------------------


def cost_sensitivity(research: Research, base: RunSpec, rob: RobustnessConfig) -> pd.DataFrame:
    rows = []
    for slip in [rob.cost_scenarios.base, *rob.cost_scenarios.stress]:
        spec = RunSpec(
            **{
                **base.__dict__,
                "slippage_override": slip,
                "write_report": False,
                "label": f"{base.period}-cost{slip}",
            }
        )
        out = research.run(spec)
        rows.append(
            {
                "slippage_per_side": slip,
                "fee_per_side": research.costs_cfg.fee_rate_per_side,
                **_summ(out),
            }
        )
    return pd.DataFrame(rows)


def robustness(research: Research, base: RunSpec, variants: list[dict[str, Any]]) -> pd.DataFrame:
    rows = []
    for i, v in enumerate([{}, *variants]):
        spec = RunSpec(
            **{
                **base.__dict__,
                "param_overrides": v or None,
                "write_report": False,
                "label": f"{base.period}-robust{i}",
            }
        )
        out = research.run(spec)
        rows.append(
            {"variant": "baseline" if not v else json.dumps(v, sort_keys=True), **_summ(out)}
        )
    return pd.DataFrame(rows)


def walk_forward_windows(
    boundaries: SplitBoundaries,
    train_months: int,
    test_months: int,
    step_months: int,
    window: str = "rolling",
) -> list[dict[str, pd.Timestamp]]:
    out = []
    first_train_start = boundaries.start
    test_start = boundaries.start + pd.DateOffset(months=train_months)
    k = 0
    while True:
        test_end = test_start + pd.DateOffset(months=test_months)
        if test_end > boundaries.validation_end:
            break
        train_end = test_start
        train_start = (
            train_end - pd.DateOffset(months=train_months)
            if window == "rolling"
            else first_train_start
        )
        out.append(
            {
                "window": k,
                "train_start": train_start,
                "train_end": train_end,
                "test_start": test_start,
                "test_end": test_end,
            }
        )
        test_start = test_start + pd.DateOffset(months=step_months)
        k += 1
    return out


def walk_forward(
    research: Research,
    base: RunSpec,
    variants: list[dict[str, Any]],
) -> pd.DataFrame:
    wf = research.eval_cfg.walk_forward
    candidates = [{}, *variants]
    rows = []
    cache: dict[tuple[int, str], float] = {}

    def run_window(overrides: dict, start, end, tag) -> ExperimentOutput:
        spec = RunSpec(
            **{
                **base.__dict__,
                "param_overrides": overrides or None,
                "window": (start, end),
                "write_report": False,
                "label": tag,
                "period": "walk_forward",
            }
        )
        return research.run(spec)

    for w in walk_forward_windows(
        research.boundaries, wf.train_months, wf.test_months, wf.step_months, wf.window
    ):
        k = w["window"]

        def score(cand: dict, s: pd.Timestamp, e: pd.Timestamp, _k=k) -> float:
            key = (_k, json.dumps(cand, sort_keys=True))
            if key not in cache:
                cache[key] = run_window(cand, s, e, f"wf{_k}-train").metrics["trades"][
                    "total_net_pnl"
                ]
            return cache[key]

        chosen, scored = select_parameters(
            candidates, score, (w["train_start"], w["train_end"]), research.boundaries
        )
        base_out = run_window({}, w["test_start"], w["test_end"], f"wf{k}-test-base")
        sel_out = (
            base_out
            if not chosen
            else run_window(chosen, w["test_start"], w["test_end"], f"wf{k}-test-sel")
        )
        b, s = _summ(base_out), _summ(sel_out)
        rows.append(
            {
                **{n: v.isoformat() for n, v in w.items() if n != "window"},
                "window": k,
                "baseline_trades": b["closed_trades"],
                "baseline_net_pnl": b["net_pnl"],
                "baseline_net_return": b["net_return"],
                "baseline_max_drawdown": b["max_drawdown"],
                "baseline_usable": b["closed_trades"] > 0,
                "baseline_positive": b["closed_trades"] > 0 and b["net_pnl"] > 0,
                "selected_variant": "baseline"
                if not chosen
                else json.dumps(chosen, sort_keys=True),
                "selected_train_score": max(sc for _, sc in scored),
                "selected_trades": s["closed_trades"],
                "selected_net_pnl": s["net_pnl"],
                "baseline_invalid": base_out.status != "COMPLETED",
            }
        )
    return pd.DataFrame(rows)


def monthly_regimes(benchmark: pd.Series) -> pd.Series:
    """Label months by the benchmark's own monthly return (independent of strategy outcome)."""
    m = benchmark.resample("ME").last()
    r = m.pct_change()
    r.iloc[0] = m.iloc[0] / benchmark.iloc[0] - 1 if len(m) else np.nan
    labels = pd.Series("sideways", index=r.index)
    labels[r > REGIME_THRESHOLD] = "bull"
    labels[r < -REGIME_THRESHOLD] = "bear"
    return labels


def subperiods(out: ExperimentOutput, symbol_for_regime: str) -> pd.DataFrame:
    curve = out.result.equity_curve
    if curve.empty:
        return pd.DataFrame()
    eq = pd.Series(curve["equity"].to_numpy(), index=pd.DatetimeIndex(curve["close_time_utc"]))
    monthly = eq.resample("ME").last()
    prev = monthly.shift(1)
    prev.iloc[0] = out.result.initial_equity
    mret = monthly / prev - 1
    bench_key = f"buy_and_hold_{symbol_for_regime.split('/')[0]}"
    regimes = monthly_regimes(out.benchmarks[bench_key])
    df = pd.DataFrame({"strategy_return": mret, "regime": regimes.reindex(mret.index)})
    df["year"] = df.index.year
    groups = [("year", y, g) for y, g in df.groupby("year")]
    groups += [("regime", r, g) for r, g in df.groupby("regime")]
    rows = []
    for kind, key, g in groups:
        rows.append(
            {
                "group": kind,
                "value": str(key),
                "months": len(g),
                "compounded_return": float((1 + g["strategy_return"]).prod() - 1),
                "mean_monthly_return": float(g["strategy_return"].mean()),
                "positive_months": int((g["strategy_return"] > 0).sum()),
            }
        )
    return pd.DataFrame(rows)


def concentration(out: ExperimentOutput) -> dict[str, Any]:
    trades = out.result.trades
    net = np.array([t.net_pnl for t in trades])
    res: dict[str, Any] = {"closed_trades": len(net)}
    if len(net) == 0:
        return res
    total = float(net.sum())
    srt = np.sort(net)[::-1]
    res.update(
        {
            "total_net_pnl": total,
            "largest_winner_share": float(srt[0] / total) if total > 0 and srt[0] > 0 else None,
            "top5_winners_share": float(srt[:5].clip(min=0).sum() / total) if total > 0 else None,
            "net_without_largest_winner": float(total - max(srt[0], 0)),
        }
    )
    months = (
        pd.Series(net, index=pd.DatetimeIndex([t.exit_time for t in trades])).resample("ME").sum()
    )
    res["best_month_share"] = float(months.max() / total) if total > 0 else None
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    means = rng.choice(net, size=(BOOTSTRAP_SAMPLES, len(net)), replace=True).mean(axis=1)
    res["bootstrap"] = {
        "samples": BOOTSTRAP_SAMPLES,
        "seed": BOOTSTRAP_SEED,
        "assumption": "trades i.i.d. (ignores serial correlation and regime clustering)",
        "mean_net_pnl_ci_5": float(np.percentile(means, 5)),
        "mean_net_pnl_ci_95": float(np.percentile(means, 95)),
        "prob_mean_le_zero": float((means <= 0).mean()),
    }
    return res


# --------------------------------------------------------------------------------------
# gate
# --------------------------------------------------------------------------------------


@dataclass
class GateResult:
    label: str
    passed: list[str]
    failed: list[str]
    insufficient: list[str]
    details: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def apply_gates(
    gates: GateConfig,
    *,
    oos: dict[str, Any],
    oos_valid: bool,
    stress: dict[str, Any] | None,
    wf: pd.DataFrame,
    conc: dict[str, Any],
) -> GateResult:
    passed, failed, insufficient = [], [], []
    n = oos["closed_trades"]
    if not oos_valid:
        insufficient.append("OOS run invalidated by a data gap affecting a pending exit")
    if n < gates.min_oos_closed_trades:
        insufficient.append(f"only {n} closed OOS trades (< {gates.min_oos_closed_trades})")
    else:
        passed.append(f"{n} closed OOS trades")
    exp = oos.get("expectancy_net_usdt")
    if exp is not None:
        (passed if exp > 0 else failed).append(
            f"OOS net expectancy {exp:.2f} USDT/trade at base costs"
        )
    if stress is not None and stress.get("expectancy_net_usdt") is not None:
        se = stress["expectancy_net_usdt"]
        (passed if se > 0 else failed).append(
            f"stressed-cost (slippage {gates.stress_slippage_rate_for_gate}) expectancy "
            f"{se:.2f} USDT/trade"
        )
    dd = oos.get("max_drawdown")
    if dd is not None:
        (passed if -dd <= gates.max_drawdown_pct else failed).append(
            f"OOS max drawdown {dd:.2%} (limit {gates.max_drawdown_pct:.0%})"
        )
    usable = wf[wf["baseline_usable"]] if not wf.empty else wf
    if len(usable) < gates.min_usable_walk_forward_windows:
        insufficient.append(
            f"only {len(usable)} usable walk-forward windows "
            f"(< {gates.min_usable_walk_forward_windows})"
        )
    else:
        frac = float(usable["baseline_positive"].mean())
        (passed if frac > gates.min_positive_walk_forward_fraction else failed).append(
            f"{int(usable['baseline_positive'].sum())}/{len(usable)} usable walk-forward windows "
            f"positive ({frac:.0%})"
        )
    share = conc.get("largest_winner_share")
    if share is not None:
        (passed if share <= gates.max_largest_winner_profit_share else failed).append(
            f"largest winner = {share:.0%} of OOS net profit "
            f"(limit {gates.max_largest_winner_profit_share:.0%})"
        )
    # Rejections need an adequate sample; with too few trades the result stays insufficient.
    if failed and n >= gates.min_oos_closed_trades and oos_valid:
        label = "REJECTED"
    elif failed or insufficient:
        label = "INSUFFICIENT_EVIDENCE"
    else:
        label = "PAPER_CANDIDATE"
    return GateResult(label, passed, failed, insufficient, {"provisional": gates.provisional})


def net_without_top(net: np.ndarray, n: int) -> float:
    """Total net PnL after removing the ``n`` largest winning trades."""
    if len(net) == 0:
        return 0.0
    top = np.sort(net)[::-1][:n]
    return float(net.sum() - top.clip(min=0).sum())


def apply_pullback_gates(
    g: PullbackValidationGate,
    *,
    oos: dict[str, Any],
    oos_valid: bool,
    stress: dict[str, Any] | None,
    wf: pd.DataFrame,
    extra: dict[str, Any],
) -> GateResult:
    """Strategy C validation gate (PROGRESS D-11): predeclared, stricter on statistics, and
    the entry must beat its random-entry twin."""
    passed, failed, insufficient = [], [], []
    n = oos["closed_trades"]
    if not oos_valid:
        insufficient.append("OOS run invalidated by a data gap affecting a pending exit")
    if n < g.min_closed_trades:
        insufficient.append(f"only {n} closed OOS trades (< {g.min_closed_trades})")
    else:
        passed.append(f"{n} closed OOS trades")
    exp = oos.get("expectancy_net_usdt")
    if exp is not None:
        (passed if exp > 0 else failed).append(f"expectancy {exp:.2f} USDT/trade at base costs")
    if stress is not None and stress.get("expectancy_net_usdt") is not None:
        se = stress["expectancy_net_usdt"]
        (passed if se > 0 else failed).append(
            f"expectancy {se:.2f} USDT/trade at slippage {g.stress_slippage_rate}"
        )
    elif n:
        insufficient.append("no stressed-cost run")
    gross, costs = extra["gross_pnl_before_costs"], extra["total_costs"]
    if n:
        ratio = gross / costs if costs > 0 else float("inf")
        (passed if ratio >= g.min_gross_to_cost_ratio else failed).append(
            f"gross before costs = {ratio:.2f} x costs (min {g.min_gross_to_cost_ratio})"
        )
    p = extra["block_bootstrap"].get("prob_mean_le_zero")
    if p is None:
        insufficient.append("no trades for the monthly block bootstrap")
    else:
        (passed if p <= g.max_block_bootstrap_prob_le_zero else failed).append(
            f"monthly block bootstrap P(mean<=0) = {p:.3f} "
            f"(max {g.max_block_bootstrap_prob_le_zero})"
        )
    dd = oos.get("max_drawdown")
    if dd is not None:
        (passed if -dd <= g.max_drawdown_pct else failed).append(f"max drawdown {dd:.2%}")
    share = extra["largest_winner_share"]
    if share is not None:
        (passed if share <= g.max_largest_winner_profit_share else failed).append(
            f"largest winner = {share:.0%} of net profit"
        )
    elif n:
        failed.append("no net profit")
    if n:
        rest = extra["net_without_top_n"]
        (passed if rest > 0 else failed).append(
            f"net without the {g.net_positive_without_top_n} largest winners = {rest:.0f} USDT"
        )
    usable = wf[wf["baseline_usable"]] if not wf.empty else wf
    if len(usable) < g.min_usable_walk_forward_windows:
        insufficient.append(
            f"only {len(usable)} usable walk-forward windows "
            f"(< {g.min_usable_walk_forward_windows})"
        )
    else:
        frac = float(usable["baseline_positive"].mean())
        (passed if frac > g.min_positive_walk_forward_fraction else failed).append(
            f"{int(usable['baseline_positive'].sum())}/{len(usable)} walk-forward windows "
            f"positive ({frac:.0%})"
        )
    pct = extra["random_entry"].get("percentile_expectancy")
    if pct is None or not np.isfinite(pct):
        insufficient.append("random-entry benchmark unavailable")
    else:
        (passed if pct >= g.min_random_entry_percentile else failed).append(
            f"expectancy percentile vs random entry = {pct:.1f} "
            f"(min {g.min_random_entry_percentile:.0f})"
        )
    if failed and n >= g.min_closed_trades and oos_valid:
        label = "REJECTED"
    elif failed or insufficient:
        label = "INSUFFICIENT_EVIDENCE"
    else:
        label = "PAPER_CANDIDATE"
    return GateResult(label, passed, failed, insufficient, {"protocol": "trend_pullback D-11"})


def strategy_extras(
    research: Research,
    out: ExperimentOutput,
    strat_cfg: StrategyConfig,
    symbols: tuple[str, ...],
    period: str,
    proto: StrategyProtocolConfig,
    workers: int | None,
    seed_offset: int = 0,
) -> dict[str, Any]:
    """Numbers the per-strategy gates need beyond the standard evaluation."""
    import os

    from quant_trading.backtest.costs import CostModel
    from quant_trading.data.schema import timeframe_delta
    from quant_trading.evaluation.benchmark_tests import (
        Setup,
        block_bootstrap,
        random_entry_percentile,
        window_frames,
    )

    trades = out.result.trades
    net = np.array([t.net_pnl for t in trades], dtype="float64")
    tm = out.metrics["trades"]
    total = float(net.sum()) if len(net) else 0.0
    tdf = pd.DataFrame(
        [{"exit_time_utc": t.exit_time, "net_pnl": t.net_pnl} for t in trades],
        columns=["exit_time_utc", "net_pnl"],
    )
    bb = proto.block_bootstrap
    start, end = research.boundaries.window(period)
    setup = Setup(
        strat_cfg,
        window_frames(
            {s: research.features(s, strat_cfg) for s in symbols},
            start,
            end,
            timeframe_delta(strat_cfg.timeframe),
        ),
        research.risk_cfg,
        CostModel.from_config(research.costs_cfg),
        {s: research.markets_cfg.markets[s] for s in symbols},
        research.bt_cfg.initial_equity_usdt,
        start,
        end,
    )
    re_cfg = proto.random_entry
    rnd = random_entry_percentile(
        setup,
        n=re_cfg.simulations,
        pilot=re_cfg.pilot,
        max_iterations=re_cfg.max_iterations,
        tolerance=re_cfg.tolerance,
        seed_offset=seed_offset,
        workers=workers if workers is not None else max(1, (os.cpu_count() or 2) - 1),
    )
    if rnd["strategy_trades"] != len(net):
        raise RuntimeError("random-entry reference does not reproduce the evaluated run")
    sims = rnd.pop("sims")
    rnd.pop("result")
    return {
        "gross_pnl_before_costs": float(sum(t.gross_pnl for t in trades)),
        "total_costs": float(tm["total_fees"] + tm["total_slippage"]),
        "largest_winner_share": float(net.max() / total)
        if len(net) and total > 0 and net.max() > 0
        else None,
        "net_without_top_n": net_without_top(net, proto.validation_gate.net_positive_without_top_n),
        "block_bootstrap": block_bootstrap(tdf, bb.samples, bb.seed),
        "random_entry": rnd,
        "random_sims": sims,
    }


# --------------------------------------------------------------------------------------
# orchestration
# --------------------------------------------------------------------------------------


def evaluate_validation(
    research: Research,
    strategy_path: str,
    symbols: tuple[str, ...],
    *,
    workers: int | None = None,
) -> dict[str, Any]:
    assert_protocol_unchanged(research.configs_dir, research.ledger)
    rob = load_config(research.configs_dir / "robustness.yaml", RobustnessConfig)
    strat_cfg = load_config(strategy_path, StrategyConfig)
    variants = rob.variants[strat_cfg.name][strat_cfg.timeframe]
    base = RunSpec(
        strategy_path=strategy_path,
        symbols=symbols,
        period="validation",
        notes="P8.9 validation evaluation (frozen protocol)",
    )
    out = research.run(base)
    costs = cost_sensitivity(research, base, rob)
    robust = robustness(research, base, variants)
    wf = walk_forward(research, base, variants)
    sub = subperiods(out, symbols[0])
    conc = concentration(out)
    proto = strategy_protocol(research.configs_dir, strat_cfg.name)
    extra = None
    if proto is None:
        gates = research.eval_cfg.gates
        stress_row = costs[costs["slippage_per_side"] == gates.stress_slippage_rate_for_gate]
        gate = apply_gates(
            gates,
            oos=_summ(out),
            oos_valid=out.status == "COMPLETED",
            stress=stress_row.iloc[0].to_dict() if len(stress_row) else None,
            wf=wf,
            conc=conc,
        )
    else:
        extra = strategy_extras(research, out, strat_cfg, symbols, "validation", proto, workers)
        g = proto.validation_gate
        stress_row = costs[costs["slippage_per_side"] == g.stress_slippage_rate]
        gate = apply_pullback_gates(
            g,
            oos=_summ(out),
            oos_valid=out.status == "COMPLETED",
            stress=stress_row.iloc[0].to_dict() if len(stress_row) else None,
            wf=wf,
            extra=extra,
        )
    report_dir = out.report_dir
    if extra is not None:
        extra.pop("random_sims").to_csv(report_dir / "random_entry_validation.csv", index=False)
        (report_dir / "strategy_gate_inputs.json").write_text(
            json.dumps(extra, indent=2, default=str)
        )
        gate.details["inputs"] = {k: v for k, v in extra.items() if k != "random_entry"}
        gate.details["random_entry"] = {
            k: v for k, v in extra["random_entry"].items() if k != "calibration"
        }
    costs.to_csv(report_dir / "cost_sensitivity.csv", index=False)
    robust.to_csv(report_dir / "robustness_matrix.csv", index=False)
    wf.to_csv(report_dir / "walk_forward_windows.csv", index=False)
    sub.to_csv(report_dir / "subperiods.csv", index=False)
    (report_dir / "concentration.json").write_text(json.dumps(conc, indent=2))
    (report_dir / "gate.json").write_text(json.dumps(gate.as_dict(), indent=2))
    _append_evaluation_section(
        report_dir / "summary.md", "VALIDATION", gate, costs, robust, wf, sub, conc
    )
    research.ledger.record_evaluation(
        stage="VALIDATION",
        strategy=strat_cfg.name,
        timeframe=strat_cfg.timeframe,
        symbols=list(symbols),
        cfg_hash=config_hash(strat_cfg),
        base_experiment_id=out.experiment_id,
        label=gate.label,
        gate=gate.as_dict(),
        report_path=str(report_dir),
    )
    return {
        "experiment_id": out.experiment_id,
        "label": gate.label,
        "gate": gate,
        "report_dir": report_dir,
        "wf": wf,
        "costs": costs,
        "robust": robust,
        "conc": conc,
        "summary": _summ(out),
    }


def _fmt_df(df: pd.DataFrame, cols: list[str]) -> str:
    if df.empty:
        return "_none_"
    d = df[[c for c in cols if c in df.columns]].copy()
    for c in d.columns:
        if d[c].dtype.kind == "f":
            d[c] = d[c].map(lambda x: "n/a" if pd.isna(x) else f"{x:,.4g}")
    header = "| " + " | ".join(d.columns) + " |"
    sep = "|" + "---|" * len(d.columns)
    rows = ["| " + " | ".join(str(v) for v in r) + " |" for r in d.itertuples(index=False)]
    return "\n".join([header, sep, *rows])


def _append_evaluation_section(
    path: Path,
    stage: str,
    gate: GateResult,
    costs: pd.DataFrame,
    robust: pd.DataFrame,
    wf: pd.DataFrame,
    sub: pd.DataFrame,
    conc: dict[str, Any],
) -> None:
    text = path.read_text()
    text = text.replace(
        "**Screening label:** RESEARCH_ONLY (single backtest; no out-of-sample gate evaluated "
        "in this run)",
        f"**Screening label ({stage}, provisional gates):** {gate.label}",
    )
    usable = wf[wf["baseline_usable"]] if not wf.empty else wf
    lines = [
        "",
        f"## Evaluation ({stage}) — label: **{gate.label}**",
        "",
        "Gates are provisional screening rules (configs/evaluation.yaml), not statistical laws. "
        "Passing means *continue paper testing*, never *profitable* or *safe*.",
        "",
        "- Passed: " + ("; ".join(gate.passed) or "none"),
        "- Failed: " + ("; ".join(gate.failed) or "none"),
        "- Insufficient: " + ("; ".join(gate.insufficient) or "none"),
        "",
        "### Cost sensitivity (same period)",
        _fmt_df(
            costs,
            [
                "slippage_per_side",
                "fee_per_side",
                "closed_trades",
                "net_pnl",
                "expectancy_net_usdt",
                "max_drawdown",
            ],
        ),
        "",
        "### Parameter robustness (predeclared one-at-a-time variants, same period)",
        _fmt_df(
            robust,
            [
                "variant",
                "closed_trades",
                "net_pnl",
                "expectancy_net_usdt",
                "profit_factor",
                "max_drawdown",
            ],
        ),
        "",
        f"### Walk-forward (rolling 24m train / 3m test over development+validation): "
        f"{len(wf)} windows, {len(usable)} usable, "
        f"{int(usable['baseline_positive'].sum()) if len(usable) else 0} positive (baseline)",
        _fmt_df(
            wf,
            [
                "window",
                "test_start",
                "test_end",
                "baseline_trades",
                "baseline_net_pnl",
                "selected_variant",
                "selected_trades",
                "selected_net_pnl",
            ],
        ),
        "",
        "### Sub-periods (calendar years; regimes = benchmark monthly return ±5%)",
        _fmt_df(
            sub,
            [
                "group",
                "value",
                "months",
                "compounded_return",
                "mean_monthly_return",
                "positive_months",
            ],
        ),
        "",
        "### Concentration and uncertainty",
        f"```json\n{json.dumps(conc, indent=2)}\n```",
    ]
    marker = "## 12. Does the evidence justify paper testing?"
    verdict = {
        "PAPER_CANDIDATE": "- Provisional screening passed on validation data. This justifies "
        "only the single frozen holdout evaluation and then paper testing — not live trading.",
        "REJECTED": "- **No.** The predeclared screening failed on out-of-sample data: "
        + "; ".join(gate.failed),
        "INSUFFICIENT_EVIDENCE": "- **No.** The evidence is insufficient: "
        + "; ".join(gate.insufficient + gate.failed),
    }[gate.label]
    head, _, _tail = text.partition(marker)
    path.write_text(head + "\n".join(lines) + "\n\n" + marker + "\n" + verdict + "\n")


# --------------------------------------------------------------------------------------
# candidate freeze and the single final holdout evaluation
# --------------------------------------------------------------------------------------


class HoldoutProtocolError(RuntimeError):
    pass


def _candidate_key(strategy_cfg: StrategyConfig, symbols: tuple[str, ...]) -> str:
    return f"{strategy_cfg.name}|{strategy_cfg.timeframe}|{','.join(symbols)}"


def freeze_candidates(research: Research, name: str = "validation-v1") -> dict[str, Any]:
    """Freeze every config labelled PAPER_CANDIDATE at validation, plus the holdout rules."""
    from quant_trading.config import HoldoutGateConfig

    assert_protocol_unchanged(research.configs_dir, research.ledger)
    hg = load_config(research.configs_dir / "holdout.yaml", HoldoutGateConfig)
    evals = research.ledger.evaluations("VALIDATION")
    latest: dict[tuple[str, str, str], dict] = {}
    for e in evals:
        latest[(e["strategy"], e["timeframe"], e["symbols"])] = e
    candidates = [
        {
            "strategy": e["strategy"],
            "timeframe": e["timeframe"],
            "symbols": e["symbols"].split(","),
            "config_hash": e["config_hash"],
            "validation_experiment_id": e["base_experiment_id"],
        }
        for e in latest.values()
        if e["label"] == "PAPER_CANDIDATE"
    ]
    content = {
        "candidates": candidates,
        "holdout_rules": hg.model_dump(mode="json"),
        "evaluated_configurations": len(latest),
        "note": "configs tried at validation stage, including rejected ones, are in the ledger",
    }
    h = research.ledger.record_freeze("CANDIDATE_CONFIG", name, content)
    return {"hash": h, **content}


def apply_holdout_gates(
    rules: Any,
    *,
    holdout: dict[str, Any],
    stress: dict[str, Any] | None,
    combined_largest_winner_share: float | None,
    valid: bool,
) -> GateResult:
    passed, failed, insufficient = [], [], []
    n = holdout["closed_trades"]
    if not valid:
        insufficient.append("holdout run invalidated by a data gap")
    if n < rules.min_holdout_closed_trades:
        insufficient.append(f"only {n} closed holdout trades (< {rules.min_holdout_closed_trades})")
    else:
        passed.append(f"{n} closed holdout trades")
    exp = holdout.get("expectancy_net_usdt")
    if exp is not None and rules.require_positive_base_cost_expectancy:
        (passed if exp > 0 else failed).append(f"holdout net expectancy {exp:.2f} USDT/trade")
    if stress is not None and rules.require_positive_stress_cost_expectancy:
        se = stress.get("expectancy_net_usdt")
        if se is not None:
            (passed if se > 0 else failed).append(
                f"holdout stressed-cost expectancy {se:.2f} USDT/trade"
            )
    dd = holdout.get("max_drawdown")
    if dd is not None:
        (passed if -dd <= rules.max_drawdown_pct else failed).append(
            f"holdout max drawdown {dd:.2%} (limit {rules.max_drawdown_pct:.0%})"
        )
    if combined_largest_winner_share is not None:
        ok = combined_largest_winner_share <= rules.max_largest_winner_profit_share
        (passed if ok else failed).append(
            f"largest winner = {combined_largest_winner_share:.0%} of validation+holdout net profit"
        )
    if failed and n >= rules.min_holdout_closed_trades and valid:
        label = "REJECTED"
    elif failed or insufficient:
        label = "INSUFFICIENT_EVIDENCE"
    else:
        label = "PAPER_CANDIDATE"
    return GateResult(label, passed, failed, insufficient, {"stage": "FINAL_HOLDOUT"})


def evaluate_holdout(
    research: Research, strategy_path: str, symbols: tuple[str, ...]
) -> dict[str, Any]:
    from quant_trading.config import HoldoutGateConfig

    assert_protocol_unchanged(research.configs_dir, research.ledger)
    strat_cfg = load_config(strategy_path, StrategyConfig)
    cfg_hash = config_hash(strat_cfg)
    freezes = research.ledger.freezes("CANDIDATE_CONFIG")
    if not freezes:
        raise HoldoutProtocolError("no frozen candidate list (P8.10) — holdout stays closed")
    frozen = json.loads(freezes[-1]["content_json"])
    match = [
        c
        for c in frozen["candidates"]
        if c["strategy"] == strat_cfg.name
        and c["timeframe"] == strat_cfg.timeframe
        and tuple(c["symbols"]) == tuple(symbols)
        and c["config_hash"] == cfg_hash
    ]
    if not match:
        raise HoldoutProtocolError(
            f"{_candidate_key(strat_cfg, symbols)} is not a frozen candidate"
        )
    rules = HoldoutGateConfig.model_validate(frozen["holdout_rules"])
    current = load_config(research.configs_dir / "holdout.yaml", HoldoutGateConfig)
    if current != rules:
        raise HoldoutProtocolError("holdout rules changed after candidates were frozen")
    done = [
        e
        for e in research.ledger.evaluations("FINAL_HOLDOUT")
        if e["strategy"] == strat_cfg.name
        and e["timeframe"] == strat_cfg.timeframe
        and e["symbols"] == ",".join(symbols)
        and e["config_hash"] == cfg_hash
    ]
    if done:
        raise HoldoutProtocolError(
            f"holdout already evaluated for {_candidate_key(strat_cfg, symbols)} "
            f"({done[0]['base_experiment_id']}); it is single-use"
        )
    gates = research.eval_cfg.gates
    base = RunSpec(
        strategy_path=strategy_path,
        symbols=symbols,
        period="holdout",
        allow_holdout=True,
        notes="P8.11 single final holdout evaluation",
    )
    out = research.run(base)
    stress_out = research.run(
        RunSpec(
            **{
                **base.__dict__,
                "slippage_override": gates.stress_slippage_rate_for_gate,
                "write_report": False,
                "label": "holdout-stress",
            }
        )
    )
    val_id = match[0]["validation_experiment_id"]
    val_trades = pd.read_csv(research.reports_dir / val_id / "trades.csv")
    all_net = np.concatenate(
        [val_trades["net_pnl"].to_numpy(), np.array([t.net_pnl for t in out.result.trades])]
    )
    total = float(all_net.sum())
    share = (
        float(all_net.max() / total) if len(all_net) and total > 0 and all_net.max() > 0 else None
    )
    gate = apply_holdout_gates(
        rules,
        holdout=_summ(out),
        stress=_summ(stress_out),
        combined_largest_winner_share=share,
        valid=out.status == "COMPLETED",
    )
    conc = concentration(out)
    sub = subperiods(out, symbols[0])
    report_dir = out.report_dir
    sub.to_csv(report_dir / "subperiods.csv", index=False)
    (report_dir / "concentration.json").write_text(json.dumps(conc, indent=2))
    (report_dir / "gate.json").write_text(json.dumps(gate.as_dict(), indent=2))
    pd.DataFrame(
        [
            {"slippage_per_side": research.costs_cfg.slippage_rate_per_side, **_summ(out)},
            {"slippage_per_side": gates.stress_slippage_rate_for_gate, **_summ(stress_out)},
        ]
    ).to_csv(report_dir / "cost_sensitivity.csv", index=False)
    _append_holdout_section(
        report_dir / "summary.md",
        gate,
        conc,
        sub,
        val_id,
        research.ledger.holdout_status(strat_cfg.name, strat_cfg.timeframe, symbols),
    )
    research.ledger.record_evaluation(
        stage="FINAL_HOLDOUT",
        strategy=strat_cfg.name,
        timeframe=strat_cfg.timeframe,
        symbols=list(symbols),
        cfg_hash=cfg_hash,
        base_experiment_id=out.experiment_id,
        label=gate.label,
        gate=gate.as_dict(),
        report_path=str(report_dir),
    )
    return {
        "experiment_id": out.experiment_id,
        "label": gate.label,
        "gate": gate,
        "report_dir": report_dir,
        "summary": _summ(out),
        "stress": _summ(stress_out),
        "conc": conc,
    }


def _append_holdout_section(
    path: Path,
    gate: GateResult,
    conc: dict[str, Any],
    sub: pd.DataFrame,
    validation_id: str,
    holdout_status: str,
) -> None:
    text = path.read_text().replace(
        "**Screening label:** RESEARCH_ONLY (single backtest; no out-of-sample gate evaluated "
        "in this run)",
        f"**Final holdout label (provisional rules):** {gate.label}",
    )
    marker = "## 12. Does the evidence justify paper testing?"
    head, _, _ = text.partition(marker)
    lines = [
        f"## Final holdout evaluation — label: **{gate.label}**",
        "",
        f"- Holdout status after this run: {holdout_status}. The holdout is single-use; "
        f"validation report: `{validation_id}`.",
        "- Passed: " + ("; ".join(gate.passed) or "none"),
        "- Failed: " + ("; ".join(gate.failed) or "none"),
        "- Insufficient: " + ("; ".join(gate.insufficient) or "none"),
        "",
        "### Sub-periods",
        _fmt_df(sub, ["group", "value", "months", "compounded_return", "positive_months"]),
        "",
        "### Concentration and uncertainty",
        f"```json\n{json.dumps(conc, indent=2)}\n```",
        "",
    ]
    verdict = {
        "PAPER_CANDIDATE": "- The frozen configuration also passed the provisional holdout rules. "
        "This justifies **paper trading only**. It is not proof of a durable edge and not "
        "permission for live trading. Still missing: months of paper observation and a larger "
        "independent sample.",
        "REJECTED": "- **No.** The frozen configuration failed on the untouched holdout: "
        + "; ".join(gate.failed),
        "INSUFFICIENT_EVIDENCE": "- **Not yet.** The holdout sample is insufficient: "
        + "; ".join(gate.insufficient + gate.failed),
    }[gate.label]
    path.write_text(head + "\n".join(lines) + "\n" + marker + "\n" + verdict + "\n")
