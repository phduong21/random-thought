"""Strategy C protocol steps after validation (PROGRESS D-11, P14.4).

1. ``freeze_pullback_candidates``: pooled monthly gate over the whole universe; candidates are
   coins whose own validation gate passed, and only if the pooled gate passed too.
2. ``evaluate_pullback_holdout`` (single use): the clean coins (holdout untouched by any
   strategy) are all run once, whatever their validation label, as a strategy-level check;
   every candidate is run once with its own holdout gate. A candidate becomes
   PAPER_CANDIDATE only if its gate and the clean check both pass.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from quant_trading.backtest.runner import Research, RunSpec
from quant_trading.config import (
    PullbackHoldoutGate,
    StrategyConfig,
    StrategyProtocolConfig,
    config_hash,
    load_config,
)
from quant_trading.evaluation.evaluate import _summ, strategy_extras
from quant_trading.evaluation.protocol import assert_protocol_unchanged, strategy_protocol

STRATEGY = "trend_pullback"
BASELINE = "trend_pullback_1h.yaml"
CLEAN_STAGE = "CLEAN_HOLDOUT_CHECK"
HOLDOUT_SEED_OFFSET = 5_000_000  # random-entry seeds differ from the validation ones


class PullbackProtocolError(RuntimeError):
    pass


def monthly_matrix(trades: dict[str, pd.DataFrame], start, end) -> pd.DataFrame:
    """Net PnL per calendar month (rows, by exit time) and coin (columns); a coin without a
    closed trade in a month contributes 0 (its account was flat or still holding)."""
    months = pd.period_range(
        pd.Timestamp(start).tz_convert(None).to_period("M"),
        pd.Timestamp(end).tz_convert(None).to_period("M"),
        freq="M",
    )
    cols = {}
    for sym, t in trades.items():
        if t.empty:
            cols[sym] = pd.Series(0.0, index=months)
            continue
        m = pd.to_datetime(t["exit_time_utc"], utc=True).dt.tz_convert(None).dt.to_period("M")
        cols[sym] = t.groupby(m)["net_pnl"].sum().reindex(months, fill_value=0.0)
    return pd.DataFrame(cols, index=months)


def pooled_block_bootstrap(monthly: pd.DataFrame, samples: int, seed: int) -> dict[str, Any]:
    """Block = calendar month: resample months of the cross-coin mean with replacement."""
    series = monthly.mean(axis=1).to_numpy(dtype="float64")
    if len(series) == 0:
        return {"months": 0, "prob_mean_le_zero": None}
    rng = np.random.default_rng(seed)
    means = series[rng.integers(0, len(series), size=(samples, len(series)))].mean(axis=1)
    return {
        "months": int(len(series)),
        "coins": int(monthly.shape[1]),
        "mean_monthly_net_per_coin": float(series.mean()),
        "share_positive_months": float((series > 0).mean()),
        "ci_5": float(np.percentile(means, 5)),
        "ci_95": float(np.percentile(means, 95)),
        "prob_mean_le_zero": float((means <= 0).mean()),
    }


def _protocol(research: Research) -> tuple[StrategyProtocolConfig, StrategyConfig, str]:
    assert_protocol_unchanged(research.configs_dir, research.ledger)
    proto = strategy_protocol(research.configs_dir, STRATEGY)
    if proto is None:
        raise PullbackProtocolError("no protocol configured for trend_pullback")
    path = str(research.configs_dir / "strategies" / BASELINE)
    return proto, load_config(path, StrategyConfig), path


def _trades_csv(report_path: str) -> pd.DataFrame:
    t = pd.read_csv(Path(report_path) / "trades.csv")
    return (
        t[["exit_time_utc", "net_pnl"]]
        if len(t)
        else pd.DataFrame(columns=["exit_time_utc", "net_pnl"])
    )


def freeze_pullback_candidates(
    research: Research, name: str = "validation-v3-pullback"
) -> dict[str, Any]:
    proto, cfg, _ = _protocol(research)
    if any(f["name"] == name for f in research.ledger.freezes("CANDIDATE_CONFIG")):
        raise PullbackProtocolError(f"candidate freeze {name} already exists")
    h = config_hash(cfg)
    latest: dict[str, dict] = {}
    for e in research.ledger.evaluations("VALIDATION"):
        if e["strategy"] == STRATEGY and e["config_hash"] == h and "," not in e["symbols"]:
            latest[e["symbols"]] = e
    missing = [s for s in proto.universe if s not in latest]
    if missing:
        raise PullbackProtocolError(f"validation missing for {missing}; the pooled gate needs all")
    start, end = research.boundaries.window("validation")
    monthly = monthly_matrix(
        {s: _trades_csv(latest[s]["report_path"]) for s in proto.universe}, start, end
    )
    pooled = pooled_block_bootstrap(
        monthly, proto.block_bootstrap.samples, proto.block_bootstrap.seed
    )
    limit = proto.pooled_validation.max_block_bootstrap_prob_le_zero
    p = pooled["prob_mean_le_zero"]
    pooled_pass = p is not None and p <= limit
    passing = [s for s in proto.universe if latest[s]["label"] == "PAPER_CANDIDATE"]
    content = {
        "strategy": STRATEGY,
        "pooled_validation": {**pooled, "limit": limit, "passed": pooled_pass},
        "coins_passing_own_gate": passing,
        "candidates": [
            {
                "strategy": STRATEGY,
                "timeframe": cfg.timeframe,
                "symbols": [s],
                "config_hash": h,
                "validation_experiment_id": latest[s]["base_experiment_id"],
            }
            for s in (passing if pooled_pass else [])
        ],
        "validation_labels": {s: latest[s]["label"] for s in proto.universe},
        "holdout_rules": {
            "holdout_gate": proto.holdout_gate.model_dump(mode="json"),
            "clean_holdout": proto.clean_holdout.model_dump(mode="json"),
        },
        "experiments_in_ledger": len(research.ledger.experiments()),
    }
    monthly.to_csv(research.reports_dir / f"pooled_validation_{name}.csv")
    content["hash"] = research.ledger.record_freeze("CANDIDATE_CONFIG", name, content)
    return content


def apply_pullback_holdout_gate(
    g: PullbackHoldoutGate, base: dict, stress: dict, extra: dict, valid: bool
) -> dict[str, Any]:
    passed, failed, insufficient = [], [], []
    n = base["closed_trades"]
    if not valid:
        insufficient.append("holdout run invalidated by a data gap")
    if n < g.min_closed_trades:
        insufficient.append(f"only {n} closed holdout trades (< {g.min_closed_trades})")
    else:
        passed.append(f"{n} closed holdout trades")
    for label, s in (("base costs", base), (f"slippage {g.stress_slippage_rate}", stress)):
        e = s.get("expectancy_net_usdt")
        if e is not None:
            (passed if e > 0 else failed).append(f"expectancy {e:.2f} USDT/trade at {label}")
    dd = base.get("max_drawdown")
    if dd is not None:
        (passed if -dd <= g.max_drawdown_pct else failed).append(f"max drawdown {dd:.2%}")
    share = extra["largest_winner_share"]
    if share is not None:
        ok = share <= g.max_largest_winner_profit_share
        (passed if ok else failed).append(f"largest winner = {share:.0%} of net profit")
    elif n:
        failed.append("no net profit")
    if n:
        rest = extra["net_without_top_n"]
        (passed if rest > 0 else failed).append(
            f"net without the {g.net_positive_without_top_n} largest winners = {rest:.0f} USDT"
        )
    pct = extra["random_entry"].get("percentile_expectancy")
    if pct is None or not np.isfinite(pct):
        insufficient.append("random-entry benchmark unavailable")
    else:
        (passed if pct >= g.min_random_entry_percentile else failed).append(
            f"expectancy percentile vs random entry = {pct:.1f} "
            f"(min {g.min_random_entry_percentile:.0f})"
        )
    if insufficient:
        label = "INSUFFICIENT_EVIDENCE"
    elif failed:
        label = "REJECTED"
    else:
        label = "PAPER_CANDIDATE"
    return {"label": label, "passed": passed, "failed": failed, "insufficient": insufficient}


def evaluate_pullback_holdout(
    research: Research, name: str = "validation-v3-pullback", *, workers: int | None = None
) -> dict[str, Any]:
    proto, cfg, path = _protocol(research)
    frozen = [f for f in research.ledger.freezes("CANDIDATE_CONFIG") if f["name"] == name]
    if not frozen:
        raise PullbackProtocolError(f"candidate freeze {name} not found — holdout stays closed")
    content = json.loads(frozen[-1]["content_json"])
    done = [
        e
        for stage in ("FINAL_HOLDOUT", CLEAN_STAGE)
        for e in research.ledger.evaluations(stage)
        if e["strategy"] == STRATEGY
    ]
    if done:
        raise PullbackProtocolError("trend_pullback holdout already evaluated; it is single-use")
    candidates = [c["symbols"][0] for c in content["candidates"]]
    clean = list(proto.clean_holdout.symbols)
    coins = [s for s in proto.universe if s in set(candidates) | set(clean)]
    g = proto.holdout_gate
    per_coin: dict[str, dict[str, Any]] = {}
    trades: dict[str, pd.DataFrame] = {}
    for sym in coins:
        spec = RunSpec(
            strategy_path=path,
            symbols=(sym,),
            period="holdout",
            allow_holdout=True,
            notes=f"D-11 single holdout ({'candidate' if sym in candidates else 'clean check'})",
        )
        out = research.run(spec)
        stress = research.run(
            RunSpec(
                **{
                    **spec.__dict__,
                    "slippage_override": g.stress_slippage_rate,
                    "write_report": False,
                    "label": "holdout-stress",
                }
            )
        )
        extra = strategy_extras(
            research, out, cfg, (sym,), "holdout", proto, workers, HOLDOUT_SEED_OFFSET
        )
        extra.pop("random_sims").to_csv(out.report_dir / "random_entry_holdout.csv", index=False)
        gate = apply_pullback_holdout_gate(
            g, _summ(out), _summ(stress), extra, out.status == "COMPLETED"
        )
        trades[sym] = pd.DataFrame(
            [{"exit_time_utc": t.exit_time, "net_pnl": t.net_pnl} for t in out.result.trades],
            columns=["exit_time_utc", "net_pnl"],
        )
        per_coin[sym] = {
            "out": out,
            "summary": _summ(out),
            "stress": _summ(stress),
            "gate": gate,
            "extra": extra,
        }
    start, end = research.boundaries.window("holdout")
    monthly = monthly_matrix({s: trades[s] for s in clean}, start, end)
    pooled = pooled_block_bootstrap(
        monthly, proto.block_bootstrap.samples, proto.block_bootstrap.seed
    )
    stress_net = float(sum(per_coin[s]["stress"]["net_pnl"] for s in clean))
    p = pooled["prob_mean_le_zero"]
    clean_pass = (
        p is not None
        and p <= proto.clean_holdout.max_block_bootstrap_prob_le_zero
        and stress_net > 0
    )
    clean_result = {
        **pooled,
        "limit": proto.clean_holdout.max_block_bootstrap_prob_le_zero,
        "total_net_at_stress": stress_net,
        "passed": clean_pass,
    }
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    out_dir = research.reports_dir / "pullback" / f"holdout-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    monthly.to_csv(out_dir / "clean_monthly.csv")
    known = set(proto.universe) - set(clean)
    results = {}
    for sym in coins:
        c = per_coin[sym]
        gate = dict(c["gate"])
        if sym in candidates:
            if gate["label"] == "PAPER_CANDIDATE" and not clean_pass:
                gate["label"] = "REJECTED"
                gate["failed"] = [*gate["failed"], "strategy-level clean holdout check failed"]
            stage = "FINAL_HOLDOUT"
        else:
            stage = CLEAN_STAGE
            gate["label"] = f"INFO_{gate['label']}"
        gate.update(
            clean_check=clean_result,
            holdout_known_before=sym in known,
            random_entry={
                k: v for k, v in c["extra"]["random_entry"].items() if k != "calibration"
            },
            stress=c["stress"],
        )
        (c["out"].report_dir / "gate.json").write_text(json.dumps(gate, indent=2, default=str))
        research.ledger.record_evaluation(
            stage=stage,
            strategy=STRATEGY,
            timeframe=cfg.timeframe,
            symbols=[sym],
            cfg_hash=config_hash(cfg),
            base_experiment_id=c["out"].experiment_id,
            label=gate["label"],
            gate=gate,
            report_path=str(c["out"].report_dir),
        )
        results[sym] = {
            "stage": stage,
            "label": gate["label"],
            "summary": c["summary"],
            "gate": gate,
        }
    summary = {"clean_check": clean_result, "candidates": candidates, "results": results}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    summary["report_dir"] = str(out_dir)
    return summary
