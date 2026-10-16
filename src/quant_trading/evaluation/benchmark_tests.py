"""Does Strategy A's entry signal add anything? (PROGRESS D-10 priority 1, P13.2-P13.3)

- Random-entry benchmark: the same trend filter, next-open gap rule, stop, exits, cooldown,
  risk and costs as Strategy A, but the breakout entry is replaced by a coin flip with
  probability ``p`` on every bar where the trend filter holds. ``p`` is calibrated on trade
  count only. Strategy A's percentile within the random distribution is the statistic.
- Cash with yield: two views (idle cash earns nothing / idle cash earns the same yield).
- Monthly block bootstrap of trade expectancy (keeps within-month clustering, unlike the
  i.i.d. trade bootstrap in ``evaluate.concentration``).

No rule, parameter or gate of any strategy is changed here; these are measurements.
"""

from __future__ import annotations

import json
import math
import multiprocessing as mp
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.engine import BacktestEngine, EngineConfig
from quant_trading.config import StrategyConfig, config_hash, load_config
from quant_trading.data.schema import timeframe_delta
from quant_trading.decision.models import ReasonCode
from quant_trading.risk.engine import RiskEngine
from quant_trading.strategies import build_strategy
from quant_trading.strategies.base import EntryEvaluation, OpenCheck, Row
from quant_trading.strategies.trend_breakout import TrendBreakout
from quant_trading.strategies.trend_pullback import TrendPullback

PLAN = {  # PROGRESS D-10, priority 1 (frozen in the ledger before the first run)
    "n_simulations": 1000,
    "seeds": "0..n-1 per period",
    "calibration": {"pilot_simulations": 200, "pilot_seed_offset": 1_000_000, "target": "trades"},
    "percentile_thresholds": {"entry_has_value": 95, "weak_from": 75},
    "cash_yield_rates": [0.0, 0.02, 0.04, 0.06],
    "block_bootstrap": {"block": "calendar month of exit", "samples": 5000, "seed": 12345},
    "periods": ["development", "validation", "holdout"],
}
RAND_COL = "_u"


class RandomEntryTrend(TrendBreakout):
    """Strategy A with the breakout replaced by a random draw (benchmark only, never traded)."""

    def __init__(self, config: StrategyConfig, probability: float) -> None:
        super().__init__(config)
        self.probability = probability

    def evaluate_entry(self, row: Row) -> EntryEvaluation:
        base = super().evaluate_entry(row)
        rules = dict(base.rule_results)
        rules.pop("close_above_breakout_level", None)
        if rules.get("features_finite") is False:
            return EntryEvaluation(False, {**rules, "random_draw": None})
        trend = rules["close_above_ema_slow"] and rules["ema_fast_above_ema_slow"]
        rules["random_draw"] = bool(row[RAND_COL] < self.probability)
        candidate = bool(trend and rules["random_draw"])
        reasons = [ReasonCode.TREND_FILTER_PASSED] if candidate else []
        return EntryEvaluation(candidate, rules, reasons)

    def check_entry_at_open(self, signal_row: Row, next_open: float) -> OpenCheck:
        # A's gap rule only: there is no breakout level to fail
        max_open = signal_row["close"] + self.p.max_entry_gap_atr * signal_row["atr"]
        if next_open > max_open:
            return OpenCheck(False, ReasonCode.ENTRY_GAP_TOO_LARGE, {"max_entry_open": max_open})
        return OpenCheck(True)


class RandomEntryPullback(TrendPullback):
    """Strategy C with the oversold setup and reversal trigger replaced by a random draw inside
    the same completed-4h regime; gap rule, stop and exits are C's (PROGRESS D-11)."""

    def __init__(self, config: StrategyConfig, probability: float) -> None:
        super().__init__(config)
        self.probability = probability

    def evaluate_entry(self, row: Row) -> EntryEvaluation:
        rules = self.regime(row)
        if not _all_finite(row.get("atr"), row.get("htf_close"), row.get("htf_ema_slow")):
            return EntryEvaluation(False, {"features_finite": False, **rules, "random_draw": None})
        rules = {
            "features_finite": True,
            **rules,
            "random_draw": bool(row[RAND_COL] < self.probability),
        }
        candidate = bool(all(rules.values()))
        reasons = [ReasonCode.HTF_REGIME_PASSED] if candidate else []
        return EntryEvaluation(candidate, rules, reasons)

    def check_entry_at_open(self, signal_row: Row, next_open: float) -> OpenCheck:
        # C's gap rule only: the "open <= low[t]" rule belongs to the reversal trigger
        max_open = signal_row["close"] + self.p.max_entry_gap_atr * signal_row["atr"]
        if next_open > max_open:
            return OpenCheck(False, ReasonCode.ENTRY_GAP_TOO_LARGE, {"max_entry_open": max_open})
        return OpenCheck(True)


def _all_finite(*vals: object) -> bool:
    return all(isinstance(v, int | float) and math.isfinite(v) for v in vals)


def make_random(config: StrategyConfig, probability: float):
    """The random-entry twin of a strategy: same filter, stop and exits; entry = coin flip."""
    if config.name == "trend_breakout":
        return RandomEntryTrend(config, probability)
    if config.name == "trend_pullback":
        return RandomEntryPullback(config, probability)
    raise ValueError(f"no random-entry benchmark defined for {config.name}")


def regime_mask(config: StrategyConfig, w: pd.DataFrame) -> pd.Series:
    """Bars on which the random twin may draw (the strategy's filter, not its trigger)."""
    if config.name == "trend_pullback":
        cond = (w["htf_close"] > w["htf_ema_slow"]) & (w["htf_ema_fast"] > w["htf_ema_slow"])
    else:
        cond = (w["close"] > w["ema_slow"]) & (w["ema_fast"] > w["ema_slow"])
    return (w["features_ready"] & cond).fillna(False)


@dataclass
class Setup:
    strategy: StrategyConfig
    frames: dict[str, pd.DataFrame]
    risk_cfg: Any
    costs: CostModel
    markets: dict[str, Any]
    equity: float
    start: pd.Timestamp
    end: pd.Timestamp


def window_frames(frames: dict[str, pd.DataFrame], start, end, tf) -> dict[str, pd.DataFrame]:
    """Rows needed to replay (start, end]; earlier rows cannot hold positions (engine rule)."""
    return {
        s: f[(f["close_time_utc"] > start - tf) & (f["close_time_utc"] <= end + tf)].reset_index(
            drop=True
        )
        for s, f in frames.items()
    }


def simulate(setup: Setup, strategy) -> dict[str, Any]:
    risk = RiskEngine(setup.risk_cfg, setup.costs, setup.markets, setup.equity)
    engine = BacktestEngine(
        strategy,
        risk,
        setup.costs,
        EngineConfig("BENCHMARK", setup.equity, start=setup.start, end=setup.end),
    )
    res = engine.run(setup.frames)
    pnl = np.array([t.net_pnl for t in res.trades], dtype="float64")
    curve = res.equity_curve
    dd = float((curve["equity"] / curve["equity"].cummax() - 1).min()) if len(curve) else 0.0
    return {
        "trades": int(len(pnl)),
        "net_pnl": float(pnl.sum()),
        "expectancy": float(pnl.mean()) if len(pnl) else math.nan,
        "max_drawdown": dd,
        "result": res,
    }


def _random_frames(frames: dict[str, pd.DataFrame], seed: int) -> dict[str, pd.DataFrame]:
    out = {}
    for i, s in enumerate(sorted(frames)):
        rng = np.random.default_rng([seed, i])
        out[s] = frames[s].assign(**{RAND_COL: rng.random(len(frames[s]))})
    return out


def run_random(setup: Setup, p: float, seed: int) -> dict[str, Any]:
    rs = Setup(**{**setup.__dict__, "frames": _random_frames(setup.frames, seed)})
    out = simulate(rs, make_random(setup.strategy, p))
    out.pop("result")
    return {"seed": seed, "p": p, **out}


_WORKER: dict[str, Any] = {}


def _init_worker(setup: Setup) -> None:
    _WORKER["setup"] = setup


def _worker_run(args: tuple[float, int]) -> dict[str, Any]:
    return run_random(_WORKER["setup"], *args)


def run_many(setup: Setup, p: float, seeds: list[int], workers: int) -> list[dict[str, Any]]:
    """Each simulation is seeded on its own, so the result does not depend on ``workers``."""
    if workers <= 1:
        return [run_random(setup, p, s) for s in seeds]
    with mp.get_context("spawn").Pool(workers, _init_worker, (setup,)) as pool:
        return pool.map(_worker_run, [(p, s) for s in seeds], chunksize=8)


def eligible_bars(setup: Setup) -> int:
    n = 0
    for f in setup.frames.values():
        w = f[(f["close_time_utc"] > setup.start) & (f["close_time_utc"] <= setup.end)]
        n += int(regime_mask(setup.strategy, w).sum())
    return n


def calibrate(
    setup: Setup, target_trades: int, pilot: int, offset: int, workers: int = 1
) -> tuple[float, float]:
    """Scale ``p`` once so the pilot's mean trade count matches the target (count only)."""
    p0 = min(1.0, target_trades / max(1, eligible_bars(setup)))
    runs = run_many(setup, p0, [offset + i for i in range(pilot)], workers)
    pilot_trades = np.mean([r["trades"] for r in runs])
    p = min(1.0, p0 * target_trades / max(pilot_trades, 1e-9))
    return p, float(pilot_trades)


def calibrate_iterative(
    setup: Setup,
    target_trades: int,
    *,
    pilot: int,
    offset: int,
    max_iterations: int,
    tolerance: float,
    workers: int = 1,
) -> dict[str, Any]:
    """Rescale ``p`` until the pilot's mean trade count is within ``tolerance`` of the target
    (trade count only; never PnL). Used for Strategy C (PROGRESS D-11)."""
    p = min(1.0, target_trades / max(1, eligible_bars(setup)))
    history = []
    for it in range(max_iterations):
        runs = run_many(setup, p, [offset + it * pilot + i for i in range(pilot)], workers)
        mean = float(np.mean([r["trades"] for r in runs]))
        history.append({"p": p, "mean_trades": mean})
        if target_trades == 0 or abs(mean - target_trades) <= tolerance * target_trades:
            return {"p": p, "mean_trades": mean, "converged": True, "history": history}
        if p >= 1.0 and mean < target_trades:
            break  # cannot draw more often than every eligible bar
        p = min(1.0, p * target_trades / max(mean, 1e-9))
    return {"p": p, "mean_trades": mean, "converged": False, "history": history}


def random_entry_percentile(
    setup: Setup,
    *,
    n: int,
    pilot: int,
    max_iterations: int,
    tolerance: float,
    seed_offset: int = 0,
    workers: int = 1,
) -> dict[str, Any]:
    """Strategy vs its random-entry twin on one setup: expectancy percentile (PROGRESS D-11)."""
    ref = simulate(setup, build_strategy(setup.strategy))
    cal = calibrate_iterative(
        setup,
        ref["trades"],
        pilot=pilot,
        offset=1_000_000 + seed_offset,
        max_iterations=max_iterations,
        tolerance=tolerance,
        workers=workers,
    )
    sims = pd.DataFrame(run_many(setup, cal["p"], [seed_offset + i for i in range(n)], workers))
    return {
        "strategy_trades": ref["trades"],
        "strategy_expectancy": ref["expectancy"],
        "calibration": cal,
        "random_mean_trades": float(sims["trades"].mean()) if len(sims) else math.nan,
        "random_expectancy_p50": float(sims["expectancy"].median()) if len(sims) else math.nan,
        "percentile_expectancy": percentile(ref["expectancy"], sims["expectancy"].to_numpy())
        if len(sims)
        else math.nan,
        "percentile_net_pnl": percentile(ref["net_pnl"], sims["net_pnl"].to_numpy())
        if len(sims)
        else math.nan,
        "sims": sims,
        "result": ref["result"],
    }


def percentile(value: float, sample: np.ndarray) -> float:
    s = sample[np.isfinite(sample)]
    if not len(s) or not math.isfinite(value):
        return math.nan
    return float(100.0 * ((s < value).sum() + 0.5 * (s == value).sum()) / len(s))


def interpret(pct: float, thresholds: dict[str, float] = PLAN["percentile_thresholds"]) -> str:
    if not math.isfinite(pct):
        return "NO_DATA"
    if pct >= thresholds["entry_has_value"]:
        return "ENTRY_HAS_VALUE"
    if pct >= thresholds["weak_from"]:
        return "WEAK_INCONCLUSIVE"
    return "NO_EVIDENCE_OVER_RANDOM"


def cash_views(curve: pd.DataFrame, start, end, equity0: float, rates) -> list[dict[str, Any]]:
    """(a) strategy as backtested vs cash earning r; (b) both earn r on idle cash: the strategy
    gets simple interest on its cash balance bar by bar (not reinvested into sizing)."""
    years = (pd.Timestamp(end) - pd.Timestamp(start)) / pd.Timedelta(days=365.25)
    ret = float(curve["equity"].iloc[-1] / equity0 - 1) if len(curve) else 0.0
    t = pd.to_datetime(curve["close_time_utc"])
    dt_years = t.diff().fillna(pd.Timedelta(0)) / pd.Timedelta(days=365.25)
    rows = []
    for r in rates:
        cash_only = (1 + r) ** years - 1
        idle_interest = float((curve["cash"].shift(1).fillna(equity0) * r * dt_years).sum())
        with_yield = ret + idle_interest / equity0
        rows.append(
            {
                "rate": r,
                "years": round(float(years), 3),
                "strategy_return": ret,
                "cash_only_return": cash_only,
                "a_excess_vs_cash": ret - cash_only,
                "strategy_plus_idle_yield": with_yield,
                "b_excess_vs_cash": with_yield - cash_only,
            }
        )
    return rows


def block_bootstrap(trades: pd.DataFrame, samples: int, seed: int) -> dict[str, Any]:
    """Resample calendar months (of exit) with replacement; statistic = mean net PnL/trade."""
    if trades.empty:
        return {"months": 0, "trades": 0, "prob_mean_le_zero": None}
    month = pd.to_datetime(trades["exit_time_utc"], utc=True).dt.strftime("%Y-%m")
    g = trades.groupby(month)["net_pnl"].agg(["sum", "count"])
    sums, counts = g["sum"].to_numpy(), g["count"].to_numpy()
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(g), size=(samples, len(g)))
    means = sums[idx].sum(axis=1) / np.maximum(counts[idx].sum(axis=1), 1)
    return {
        "months": int(len(g)),
        "trades": int(counts.sum()),
        "mean_net_pnl": float(sums.sum() / counts.sum()),
        "ci_5": float(np.percentile(means, 5)),
        "ci_95": float(np.percentile(means, 95)),
        "prob_mean_le_zero": float((means <= 0).mean()),
        "assumption": "months independent; trades within a month may be correlated",
    }


def _trades_frame(result) -> pd.DataFrame:
    return pd.DataFrame(
        [{"exit_time_utc": t.exit_time, "net_pnl": t.net_pnl} for t in result.trades],
        columns=["exit_time_utc", "net_pnl"],
    )


def run_benchmark_tests(
    research,
    strategy_path: str,
    symbols: tuple[str, ...],
    *,
    n: int = PLAN["n_simulations"],
    periods: tuple[str, ...] = tuple(PLAN["periods"]),
    out_root: Path | None = None,
    workers: int | None = None,
) -> dict[str, Any]:
    workers = workers if workers is not None else max(1, (os.cpu_count() or 2) - 1)
    if not research.ledger.freezes("BENCHMARK_PLAN"):
        research.ledger.record_freeze("BENCHMARK_PLAN", "d10-priority1", PLAN)
    strat = load_config(strategy_path, StrategyConfig)
    if strat.name != "trend_breakout":
        raise ValueError("the random-entry benchmark mirrors Strategy A (trend_breakout) only")
    tf = timeframe_delta(strat.timeframe)
    costs = CostModel.from_config(research.costs_cfg)
    equity = research.bt_cfg.initial_equity_usdt
    full = {s: research.features(s, strat) for s in symbols}
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    tag = "+".join(s.split("/")[0] for s in symbols)
    root = out_root or research.reports_dir / "benchmarks"
    out_dir = root / f"{strat.name}-{strat.timeframe}-{tag}-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {"plan": PLAN, "strategy": strategy_path, "symbols": list(symbols)}
    for period in periods:
        start, end = research.boundaries.window(period)
        setup = Setup(
            strat,
            window_frames(full, start, end, tf),
            research.risk_cfg,
            costs,
            {s: research.markets_cfg.markets[s] for s in symbols},
            equity,
            start,
            end,
        )
        if end > research.boundaries.validation_end:
            research.ledger.record_holdout_access(
                f"benchmark-{stamp}-{period}",
                "random_entry_benchmark",
                strat.timeframe,
                list(symbols),
                config_hash(strat),
            )
        ref = simulate(setup, build_strategy(strat))
        p, pilot_mean = calibrate(
            setup,
            ref["trades"],
            PLAN["calibration"]["pilot_simulations"],
            PLAN["calibration"]["pilot_seed_offset"],
            workers,
        )
        sims = pd.DataFrame(run_many(setup, p, list(range(n)), workers))
        sims.to_csv(out_dir / f"random_entry_{period}.csv", index=False)
        pct_net = percentile(ref["net_pnl"], sims["net_pnl"].to_numpy())
        pct_exp = percentile(ref["expectancy"], sims["expectancy"].to_numpy())
        trades = _trades_frame(ref["result"])
        summary[period] = {
            "window": [start.isoformat(), end.isoformat()],
            "strategy": {k: ref[k] for k in ("trades", "net_pnl", "expectancy", "max_drawdown")},
            "random": {
                "p": p,
                "pilot_mean_trades": pilot_mean,
                "mean_trades": float(sims["trades"].mean()),
                "net_pnl_p5_p50_p95": [
                    float(x) for x in sims["net_pnl"].quantile([0.05, 0.5, 0.95])
                ],
                "share_positive": float((sims["net_pnl"] > 0).mean()),
            },
            "percentile_net_pnl": pct_net,
            "percentile_expectancy": pct_exp,
            "verdict": interpret(pct_net),
            "cash": cash_views(
                ref["result"].equity_curve, start, end, equity, PLAN["cash_yield_rates"]
            ),
            "block_bootstrap": block_bootstrap(
                trades, PLAN["block_bootstrap"]["samples"], PLAN["block_bootstrap"]["seed"]
            ),
        }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    research.ledger.record_evaluation(
        stage="BENCHMARK_TESTS",
        strategy=strat.name,
        timeframe=strat.timeframe,
        symbols=list(symbols),
        cfg_hash=config_hash(strat),
        base_experiment_id=out_dir.name,
        label=";".join(f"{p}:{summary[p]['verdict']}" for p in periods),
        gate={p: {"verdict": summary[p]["verdict"]} for p in periods},
        report_path=str(out_dir),
    )
    summary["report_dir"] = str(out_dir)
    return summary


def candidate_block_bootstraps(research) -> list[dict[str, Any]]:
    """Monthly block bootstrap for every configuration ever labelled PAPER_CANDIDATE at
    validation, on its stored validation / holdout trades and both combined."""
    cfg = PLAN["block_bootstrap"]
    holdouts = {
        (e["strategy"], e["timeframe"], e["symbols"]): e
        for e in research.ledger.evaluations("FINAL_HOLDOUT")
    }
    rows = []
    for e in research.ledger.evaluations("VALIDATION"):
        if e["label"] != "PAPER_CANDIDATE":
            continue
        key = (e["strategy"], e["timeframe"], e["symbols"])
        val = pd.read_csv(Path(e["report_path"]) / "trades.csv")
        parts = {"validation": val}
        h = holdouts.get(key)
        if h is not None:
            hold = pd.read_csv(Path(h["report_path"]) / "trades.csv")
            parts["holdout"] = hold
            parts["validation+holdout"] = pd.concat([val, hold], ignore_index=True)
        for name, trades in parts.items():
            bb = block_bootstrap(trades, cfg["samples"], cfg["seed"])
            rows.append({"config": " ".join(key), "sample": name, **bb})
    return rows
