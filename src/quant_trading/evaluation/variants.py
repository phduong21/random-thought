"""Predeclared strategy variants judged once on an untouched holdout (PROGRESS D-10, P13.6).

The plan (variants, coins, risk overrides, gate) is frozen in the ledger first. Every variant
may then be run on development and validation (information only) and exactly once on the
final holdout, where the predeclared gate gives the label. A changed plan is refused.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

from quant_trading.backtest.runner import Research, RunSpec
from quant_trading.config import StrategyConfig, VariantPlanConfig, config_hash, load_config
from quant_trading.evaluation.benchmark_tests import block_bootstrap
from quant_trading.evaluation.evaluate import _summ

FREEZE_KIND = "VARIANT_PLAN"
HOLDOUT_STAGE = "VARIANT_HOLDOUT"


class VariantProtocolError(RuntimeError):
    pass


def plan_content(path: str | Path) -> dict[str, Any]:
    plan = load_config(path, VariantPlanConfig)
    strategies = {}
    for name, sp in plan.variants.items():
        cfg = load_config(sp, StrategyConfig)
        missing = [s for s in plan.symbols if s not in cfg.symbols]
        if missing:
            raise VariantProtocolError(f"{name}: {missing} not eligible in {sp}")
        strategies[name] = {"path": sp, "strategy": cfg.name, "config_hash": config_hash(cfg)}
    return {"plan": plan.model_dump(mode="json"), "strategies": strategies}


def _hash(content: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


def freeze_variants(research: Research, path: str | Path) -> str:
    content = plan_content(path)
    name = content["plan"]["name"]
    if any(f["name"] == name for f in research.ledger.freezes(FREEZE_KIND)):
        raise VariantProtocolError(f"variant plan {name} is already frozen")
    return research.ledger.record_freeze(FREEZE_KIND, name, content)


def assert_plan_frozen(research: Research, path: str | Path) -> dict[str, Any]:
    content = plan_content(path)
    name = content["plan"]["name"]
    frozen = [f for f in research.ledger.freezes(FREEZE_KIND) if f["name"] == name]
    if not frozen:
        raise VariantProtocolError(f"variant plan {name} has not been frozen yet")
    if frozen[-1]["content_hash"] != _hash(content):
        raise VariantProtocolError(f"variant plan {name} changed after it was frozen")
    return content


def _holdout_done(research: Research, plan_name: str, variant: str) -> dict | None:
    for e in research.ledger.evaluations(HOLDOUT_STAGE):
        g = json.loads(e["gate_json"])
        if g.get("plan") == plan_name and g.get("variant") == variant:
            return e
    return None


def apply_variant_gate(
    gate: Any, base: dict[str, Any], stress: dict[str, Any], trades: pd.DataFrame, valid: bool
) -> dict[str, Any]:
    passed, failed, insufficient = [], [], []
    n = base["closed_trades"]
    if not valid:
        insufficient.append("holdout run invalidated by a data gap")
    if n < gate.min_closed_trades:
        insufficient.append(f"only {n} closed trades (< {gate.min_closed_trades})")
    else:
        passed.append(f"{n} closed trades")
    for label, s in (("base cost", base), (f"slippage {gate.stress_slippage_rate}", stress)):
        e = s.get("expectancy_net_usdt")
        if e is not None:
            (passed if e > 0 else failed).append(f"expectancy {e:.2f} USDT/trade at {label}")
    dd = base.get("max_drawdown")
    if dd is not None:
        (passed if -dd <= gate.max_drawdown_pct else failed).append(f"max drawdown {dd:.2%}")
    total = float(trades["net_pnl"].sum()) if len(trades) else 0.0
    share = float(trades["net_pnl"].max() / total) if len(trades) and total > 0 else None
    if share is not None:
        ok = share <= gate.max_largest_winner_profit_share
        (passed if ok else failed).append(f"largest winner = {share:.1%} of net profit")
    elif len(trades):
        failed.append("no net profit")
    bb = block_bootstrap(trades, gate.block_bootstrap_samples, gate.block_bootstrap_seed)
    p = bb["prob_mean_le_zero"]
    if p is not None:
        ok = p <= gate.max_block_bootstrap_prob_le_zero
        (passed if ok else failed).append(
            f"monthly block bootstrap P(mean<=0) = {p:.3f} "
            f"(limit {gate.max_block_bootstrap_prob_le_zero})"
        )
    if insufficient:
        label = "INSUFFICIENT_EVIDENCE"
    elif failed:
        label = "REJECTED"
    else:
        label = "PAPER_CANDIDATE"
    return {
        "label": label,
        "passed": passed,
        "failed": failed,
        "insufficient": insufficient,
        "largest_winner_share": share,
        "block_bootstrap": bb,
    }


def run_variant(research: Research, path: str | Path, variant: str, stage: str) -> dict[str, Any]:
    content = assert_plan_frozen(research, path)
    plan = load_config(path, VariantPlanConfig)
    if variant not in plan.variants:
        raise VariantProtocolError(f"unknown variant {variant}")
    if stage not in ("development", "validation", "holdout"):
        raise VariantProtocolError(f"unknown stage {stage}")
    holdout = stage == "holdout"
    if holdout:
        done = _holdout_done(research, plan.name, variant)
        if done is not None:
            raise VariantProtocolError(
                f"{variant} holdout already evaluated ({done['base_experiment_id']}); single-use"
            )
    spec = RunSpec(
        strategy_path=plan.variants[variant],
        symbols=tuple(plan.symbols),
        period=stage,
        allow_holdout=holdout,
        risk_overrides=plan.risk_overrides or None,
        notes=f"D-10 {plan.name} {variant} {stage}",
    )
    out = research.run(spec)
    result = {"variant": variant, "stage": stage, "summary": _summ(out), "report": out.report_dir}
    if not holdout:
        return result
    stress = research.run(
        RunSpec(
            **{
                **spec.__dict__,
                "slippage_override": plan.holdout_gate.stress_slippage_rate,
                "write_report": False,
                "label": "variant-holdout-stress",
            }
        )
    )
    trades = pd.DataFrame(
        [{"exit_time_utc": t.exit_time, "net_pnl": t.net_pnl} for t in out.result.trades],
        columns=["exit_time_utc", "net_pnl"],
    )
    gate = apply_variant_gate(
        plan.holdout_gate, _summ(out), _summ(stress), trades, out.status == "COMPLETED"
    )
    gate.update(plan=plan.name, variant=variant, stress=_summ(stress))
    (out.report_dir / "gate.json").write_text(json.dumps(gate, indent=2, default=str))
    strat = content["strategies"][variant]
    research.ledger.record_evaluation(
        stage=HOLDOUT_STAGE,
        strategy=strat["strategy"],
        timeframe=load_config(strat["path"], StrategyConfig).timeframe,
        symbols=list(plan.symbols),
        cfg_hash=strat["config_hash"],
        base_experiment_id=out.experiment_id,
        label=gate["label"],
        gate=gate,
        report_path=str(out.report_dir),
    )
    result["gate"] = gate
    return result
