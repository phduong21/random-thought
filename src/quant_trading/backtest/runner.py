"""Reproducible experiment runner.

Wires: configs -> data manifest (acceptance gate) -> verified snapshots -> causal features ->
engine (strategy + independent risk engine + costs) -> benchmarks -> metrics -> ledger -> report.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from quant_trading.backtest import metrics as M
from quant_trading.backtest.benchmarks import buy_and_hold_curve, cash_curve, equal_weight_curve
from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.engine import BacktestEngine, BacktestResult, EngineConfig
from quant_trading.config import (
    BacktestConfig,
    CostsConfig,
    DataConfig,
    EvaluationConfig,
    FrozenSplits,
    MarketsConfig,
    RiskConfig,
    StrategyConfig,
    check_strategy_against_risk,
    config_hash,
    load_config,
    parse_config,
)
from quant_trading.data.manifest import create_manifest, load_snapshot
from quant_trading.data.storage import CandleStore, symbol_slug
from quant_trading.evaluation.ledger import Ledger, code_version
from quant_trading.evaluation.splits import SplitBoundaries, bars_in_window, compute_boundaries
from quant_trading.features.feature_pipeline import compute_features, feature_metadata, warmup_bars
from quant_trading.risk.engine import RiskEngine
from quant_trading.strategies import build_strategy

BENCHMARK_CORE = ("BTC/USDT", "ETH/USDT")


class DataRejectedError(RuntimeError):
    pass


class HoldoutAccessError(RuntimeError):
    pass


@dataclass(frozen=True)
class RunSpec:
    strategy_path: str
    symbols: tuple[str, ...]
    period: str = "development"
    allow_holdout: bool = False
    slippage_override: float | None = None
    param_overrides: dict[str, Any] | None = None
    window: tuple[pd.Timestamp, pd.Timestamp] | None = None  # explicit window (walk-forward)
    label: str | None = None
    notes: str | None = None
    write_report: bool = True
    # Per-run risk limits (e.g. a multi-coin basket allowing more positions). Part of the run
    # hash and recorded with the run; ``configs/risk.yaml`` itself never changes.
    risk_overrides: dict[str, Any] | None = None


@dataclass
class ExperimentOutput:
    experiment_id: str
    record: dict[str, Any]
    metrics: dict[str, Any]
    result: BacktestResult
    benchmarks: dict[str, pd.Series]
    report_dir: Path | None
    status: str
    extras: dict[str, Any] = field(default_factory=dict)


class Research:
    """Loads configuration and data once; runs many experiments against the same manifest."""

    def __init__(
        self,
        configs_dir: str | Path = "configs",
        *,
        reports_dir: str | Path | None = None,
        ledger_path: str | Path | None = None,
    ) -> None:
        c = Path(configs_dir)
        self.configs_dir = c
        self.data_cfg = load_config(c / "data.yaml", DataConfig)
        self.costs_cfg = load_config(c / "costs.yaml", CostsConfig)
        self.risk_cfg = load_config(c / "risk.yaml", RiskConfig)
        self.bt_cfg = load_config(c / "backtest.yaml", BacktestConfig)
        self.eval_cfg = load_config(c / "evaluation.yaml", EvaluationConfig)
        self.markets_cfg = load_config(c / "markets.yaml", MarketsConfig)
        self.reports_dir = Path(reports_dir or self.bt_cfg.reports_dir)
        self.ledger = Ledger(ledger_path or self.reports_dir / "ledger.sqlite")
        store = CandleStore(self.data_cfg.data_dir)
        keys = [
            (self.data_cfg.exchange, s, t)
            for s in self.data_cfg.symbols
            for t in self.data_cfg.timeframes
        ]
        self.manifest = create_manifest(store, self.data_cfg.data_dir, keys, self.data_cfg.quality)
        frozen = c / "splits.yaml"
        if frozen.exists():
            fs = load_config(frozen, FrozenSplits)
            self.boundaries = SplitBoundaries(
                *(
                    pd.Timestamp(t)
                    for t in (fs.start, fs.development_end, fs.validation_end, fs.end)
                )
            )
        else:
            self.boundaries = compute_boundaries(self.manifest, self.eval_cfg.splits)
        self._candles: dict[tuple[str, str], pd.DataFrame] = {}
        self._features: dict[tuple[str, str], pd.DataFrame] = {}

    # --- data ----------------------------------------------------------------------------

    def _entry(self, symbol: str, timeframe: str) -> dict:
        for e in self.manifest["entries"]:
            if e["symbol"] == symbol and e["timeframe"] == timeframe:
                return e
        raise DataRejectedError(f"{symbol} {timeframe} not in manifest")

    def candles(self, symbol: str, timeframe: str) -> pd.DataFrame:
        key = (symbol, timeframe)
        if key not in self._candles:
            e = self._entry(symbol, timeframe)
            if not e["assessment"]["accepted"]:
                raise DataRejectedError(
                    f"{symbol} {timeframe} rejected by data quality gate: "
                    f"{e['assessment']['reasons']}"
                )
            self._candles[key] = load_snapshot(
                self.data_cfg.data_dir, self.manifest, symbol, timeframe
            )
        return self._candles[key]

    def segments(self, symbol: str, timeframe: str) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
        return [
            (pd.Timestamp(s["first_open"]), pd.Timestamp(s["last_open"]))
            for s in self._entry(symbol, timeframe)["assessment"]["segments"]
        ]

    def features(self, symbol: str, strategy_cfg: StrategyConfig) -> pd.DataFrame:
        key = (symbol, config_hash(strategy_cfg))
        if key not in self._features:
            tf = strategy_cfg.timeframe
            htf = getattr(strategy_cfg.parameters, "htf_timeframe", None)
            mkt = getattr(strategy_cfg.parameters, "market_symbol", None)
            self._features[key] = compute_features(
                self.candles(symbol, tf),
                strategy_cfg,
                self.segments(symbol, tf),
                htf_candles=self.candles(symbol, htf) if htf else None,
                htf_segments=self.segments(symbol, htf) if htf else None,
                market_candles=self.candles(mkt, tf) if mkt else None,
                market_segments=self.segments(mkt, tf) if mkt else None,
            )
        return self._features[key]

    # --- run -----------------------------------------------------------------------------

    def strategy_config(self, spec: RunSpec) -> StrategyConfig:
        cfg = load_config(spec.strategy_path, StrategyConfig)
        if spec.param_overrides:
            data = cfg.model_dump(mode="json")
            data["parameters"] = {**data["parameters"], **spec.param_overrides}
            cfg = parse_config(data, StrategyConfig, source=f"{spec.strategy_path}+overrides")
        return cfg

    def window(self, spec: RunSpec) -> tuple[pd.Timestamp, pd.Timestamp]:
        if spec.window is not None:
            return spec.window
        return self.boundaries.window(spec.period)

    def risk_config(self, spec: RunSpec) -> RiskConfig:
        if not spec.risk_overrides:
            return self.risk_cfg
        data = {**self.risk_cfg.model_dump(mode="json"), **spec.risk_overrides}
        return parse_config(data, RiskConfig, source="risk.yaml+overrides")

    def run(self, spec: RunSpec) -> ExperimentOutput:
        strat_cfg = self.strategy_config(spec)
        risk_cfg = self.risk_config(spec)
        check_strategy_against_risk(strat_cfg, risk_cfg)
        tf = strat_cfg.timeframe
        symbols = list(spec.symbols)
        for s in symbols:
            if s not in strat_cfg.symbols:
                raise ValueError(f"{s} not eligible for {strat_cfg.name}")
        start, end = self.window(spec)
        touches_holdout = end > self.boundaries.validation_end
        if touches_holdout and not spec.allow_holdout:
            raise HoldoutAccessError(
                "window reaches into the final holdout; pass allow_holdout only for the single "
                "frozen final evaluation"
            )
        costs = CostModel.from_config(self.costs_cfg, spec.slippage_override)
        markets = {s: self.markets_cfg.markets[s] for s in symbols}
        run_hash = config_hash(
            strat_cfg,
            risk_cfg,
            {"fee": costs.fee_rate_per_side, "slip": costs.slippage_rate_per_side},
            self.bt_cfg,
            self.markets_cfg,
            self.data_cfg.quality,
            {"symbols": symbols, "start": start.isoformat(), "end": end.isoformat()},
        )
        sym_tag = "+".join(symbol_slug(s).split("-")[0] for s in symbols)
        period_tag = spec.label or spec.period
        experiment_id = (
            f"{strat_cfg.name}-{tf}-{sym_tag}-{period_tag}-{run_hash[:8]}-"
            f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:4]}"
        )
        account = f"BACKTEST:{strat_cfg.name}:{tf}:{sym_tag}:{run_hash[:12]}"
        record: dict[str, Any] = {
            "experiment_id": experiment_id,
            "mode": "BACKTEST",
            "strategy": {
                "name": strat_cfg.name,
                "version": strat_cfg.version,
                "config_hash": config_hash(strat_cfg),
                "parameters": strat_cfg.parameters.model_dump(mode="json"),
            },
            "timeframe": tf,
            "symbols": symbols,
            "account_model": "combined shared account" if len(symbols) > 1 else "isolated",
            "period": spec.period if spec.window is None else (spec.label or "custom"),
            "window": {"start": start.isoformat(), "end": end.isoformat()},
            "split_boundaries": self.boundaries.as_dict(),
            "touches_holdout": touches_holdout,
            "config_hash": run_hash,
            "manifest_id": self.manifest["manifest_id"],
            "data_source": {
                "exchange": self.data_cfg.exchange,
                "entries": {
                    f"{s} {tf}": {
                        "content_sha256": self._entry(s, tf)["content_sha256"],
                        "rows": self._entry(s, tf)["rows"],
                    }
                    for s in symbols
                },
            },
            "costs": {
                "fee_rate_per_side": costs.fee_rate_per_side,
                "fee_assumption": self.costs_cfg.fee_assumption,
                "slippage_rate_per_side": costs.slippage_rate_per_side,
            },
            "risk": risk_cfg.model_dump(mode="json"),
            "execution": self.bt_cfg.execution.model_dump(mode="json"),
            "initial_equity_usdt": self.bt_cfg.initial_equity_usdt,
            "warmup": feature_metadata(strat_cfg),
            "code_version": code_version(),
            "notes": spec.notes,
        }
        try:
            frames = {s: self.features(s, strat_cfg) for s in symbols}
            strategy = build_strategy(strat_cfg)
            risk = RiskEngine(risk_cfg, costs, markets, self.bt_cfg.initial_equity_usdt)
            engine = BacktestEngine(
                strategy,
                risk,
                costs,
                EngineConfig(account, self.bt_cfg.initial_equity_usdt, start=start, end=end),
            )
            result = engine.run(frames)
        except Exception as exc:
            self.ledger.record_experiment(record, status="FAILED", error=repr(exc))
            raise
        if touches_holdout:
            self.ledger.record_holdout_access(
                experiment_id, strat_cfg.name, tf, symbols, config_hash(strat_cfg)
            )
            record["holdout_status_after_run"] = self.ledger.holdout_status(
                strat_cfg.name, tf, symbols
            )

        benchmarks = self.benchmarks(tf, start, end, costs, result, symbols)
        metrics = self.compute_metrics(
            result, benchmarks, tf, frames, start, end, risk, warmup_bars(strat_cfg)
        )
        status = "COMPLETED" if result.valid else "INVALID"
        report_dir = None
        if spec.write_report:
            from quant_trading.reporting.report import write_run_report

            report_dir = write_run_report(
                self.reports_dir / experiment_id,
                record=record,
                metrics=metrics,
                result=result,
                benchmarks=benchmarks,
                manifest=self.manifest,
                strategy_cfg=strat_cfg,
                status=status,
            )
        self.ledger.record_experiment(
            record,
            status=status,
            metrics=metrics,
            report_path=str(report_dir) if report_dir else None,
            error=None if result.valid else "invalidated segment(s): " + str(result.invalidations),
        )
        return ExperimentOutput(
            experiment_id, record, metrics, result, benchmarks, report_dir, status
        )

    def benchmarks(
        self,
        timeframe: str,
        start: pd.Timestamp,
        end: pd.Timestamp,
        costs: CostModel,
        result: BacktestResult,
        symbols: list[str] | None = None,
    ) -> dict[str, pd.Series]:
        """BTC, ETH and the run's own symbols, so adding coins to the data config never changes
        the benchmarks of earlier runs (PROGRESS P12.4)."""
        eq = self.bt_cfg.initial_equity_usdt
        names = list(dict.fromkeys([*BENCHMARK_CORE, *(symbols or [])]))
        raw = {s: self.candles(s, timeframe) for s in names}
        out = {
            f"buy_and_hold_{symbol_slug(s).split('-')[0]}": buy_and_hold_curve(
                f, eq, costs, start, end
            )
            for s, f in raw.items()
        }
        core = {s: raw[s] for s in BENCHMARK_CORE}
        out["equal_weight_BTC_ETH"] = equal_weight_curve(core, eq, costs, start, end)
        idx = (
            pd.DatetimeIndex(result.equity_curve["close_time_utc"])
            if not result.equity_curve.empty
            else pd.DatetimeIndex([])
        )
        out["cash"] = cash_curve(idx, eq)
        return out

    def compute_metrics(
        self,
        result: BacktestResult,
        benchmarks: dict[str, pd.Series],
        timeframe: str,
        frames: dict[str, pd.DataFrame],
        start: pd.Timestamp,
        end: pd.Timestamp,
        risk: RiskEngine,
        warmup: int,
    ) -> dict[str, Any]:
        eq0 = result.initial_equity
        curve = result.equity_curve
        equity = (
            pd.Series(curve["equity"].to_numpy(), index=pd.DatetimeIndex(curve["close_time_utc"]))
            if not curve.empty
            else pd.Series(dtype="float64")
        )
        decisions = result.decisions
        warm = sum(1 for d in decisions if d.data.quality_status == "WARMUP")
        actions: dict[str, int] = {}
        for d in decisions:
            actions[d.display_action] = actions.get(d.display_action, 0) + 1
        m = {
            "equity": M.equity_metrics(equity, eq0, timeframe),
            "trades": M.trade_metrics(result.trades, eq0),
            "per_symbol": M.per_symbol(result.trades),
            "exposure": M.exposure_metrics(curve),
            "benchmarks": M.compare_to_benchmarks(equity, benchmarks, eq0, timeframe),
            "risk_blocks": dict(result.block_counts),
            "circuit_breaker_events": risk.breaker_events,
            "invalidations": result.invalidations,
            "decision_counts": actions,
            "bars_in_window": {s: bars_in_window(f, start, end) for s, f in frames.items()},
            "warmup_decisions_in_window": warm,
            "warmup_bars_required": warmup,
            "orders": {
                "filled": sum(1 for o in result.orders if o.status == "FILLED"),
                "cancelled": sum(1 for o in result.orders if o.status == "CANCELLED"),
            },
        }
        tm = m["trades"]
        if tm["closed_trades"]:
            net_check = equity.iloc[-1] - eq0 if not equity.empty else 0.0
            m["reconciliation"] = {
                "final_equity_minus_initial": float(result.final_equity - eq0),
                "sum_trade_net_pnl": tm["total_net_pnl"],
                "difference": float(result.final_equity - eq0 - tm["total_net_pnl"]),
                "curve_last_minus_initial": float(net_check),
            }
        return m
