"""Research runs, protocol and gates of the daily portfolio (PROGRESS D-12, P17.2-P18.2).

Every run goes through the same engine (``backtest/rebalance.py``) and is recorded in the
experiment ledger. Development may be looked at freely (in-sample, at most 2 recorded
revisions). Validation runs once for the frozen protocol (``PORTFOLIO_PROTOCOL``); the label is
decided by the predeclared gates only. The pseudo-OOS period was already "seen" (it is the A 4h
holdout), so it is reported but never gates anything.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from quant_trading.backtest.costs import LiquidityCostModel
from quant_trading.backtest.metrics import equity_metrics, monthly_returns
from quant_trading.backtest.rebalance import RebalanceResult, RebalanceSettings, run_rebalance
from quant_trading.config import (
    BacktestConfig,
    DataConfig,
    PortfolioConfig,
    PortfolioSignals,
    config_hash,
    load_config,
)
from quant_trading.data.commands import POOL_FREEZE, accepted_panel_symbols, excluded_bases
from quant_trading.data.funding import FundingStore
from quant_trading.data.panel import PanelStore
from quant_trading.data.universe_pit import (
    Matrices,
    adv30,
    build_matrices,
    ever_members,
    rebalance_dates,
    universes,
    utc,
)
from quant_trading.evaluation.ledger import Ledger, code_version
from quant_trading.evaluation.overfitting import (
    deflated_sharpe_of,
    pbo_cscv,
    weekly_block_bootstrap,
)
from quant_trading.evaluation.portfolio_benchmarks import (
    RandomSetup,
    calibrate_q,
    cash_curve,
    equal_weight_fn,
    liquidity_weight_fn,
    run_many,
    turnover_per_year,
)
from quant_trading.strategies.portfolio import (
    PortfolioSignalModel,
    SignalInputs,
    funding_hot_matrix,
)

PROTOCOL_KIND = "PORTFOLIO_PROTOCOL"
VALIDATION_STAGE = "PORTFOLIO_VALIDATION"
KINDS = ("P", "S1", "S2")


class PortfolioProtocolError(RuntimeError):
    pass


@dataclass
class RunOut:
    label: str
    universe: str
    kind: str
    period: str
    result: RebalanceResult
    summary: dict[str, Any]
    returns: pd.Series
    equity: pd.Series
    experiment_id: str | None = None
    report_dir: Path | None = None


def daily_returns(eq: pd.Series, initial: float) -> pd.Series:
    prev = eq.shift(1)
    prev.iloc[0] = initial
    return eq / prev - 1.0


def summarize(res: RebalanceResult, initial: float) -> dict[str, Any]:
    curve = res.equity_curve
    if curve.empty:
        return {"days": 0}
    eq = curve.set_index("close_time_utc")["equity"]
    em = equity_metrics(eq, initial, "1d")
    net = float(eq.iloc[-1] - initial)
    costs = res.costs
    fees = float(res.portfolio.total_fees)
    gross = net + costs
    exposure = (curve["gross_exposure"] / curve["equity"]).to_numpy()
    return {
        **em,
        "days": int(len(curve)),
        "net_pnl": net,
        "gross_pnl_before_costs": gross,
        "fees": fees,
        "slippage": float(res.portfolio.total_slippage),
        "costs": costs,
        "cost_share_of_gross": costs / gross if gross > 0 else None,
        "turnover_per_year": turnover_per_year(res.orders, curve),
        "avg_exposure": float(np.mean(exposure)),
        "time_invested_share": float(np.mean(curve["open_positions"] > 0)),
        "avg_holdings": float(curve["open_positions"].mean()),
        "rebalances": res.rebalances,
        "orders": int(len(res.orders)),
        "breaker_events": res.breaker_events,
    }


class PortfolioResearch:
    def __init__(self, configs_dir: str | Path = "configs", *, end: pd.Timestamp | None = None):
        c = Path(configs_dir)
        self.configs_dir = c
        self.cfg = load_config(c / "portfolio.yaml", PortfolioConfig)
        self.data_cfg = load_config(c / "data.yaml", DataConfig)
        bt = load_config(c / "backtest.yaml", BacktestConfig)
        self.reports = Path(bt.reports_dir) / "portfolio"
        self.ledger = Ledger(Path(bt.reports_dir) / "ledger.sqlite")
        store = PanelStore(self.data_cfg.data_dir)
        accepted = accepted_panel_symbols(store, self.data_cfg)
        self.manifest_id = _latest_manifest_id(store)
        end = utc(end or self.cfg.splits["pseudo_oos"][1])
        full = build_matrices(store.load(accepted), end=end)
        self.excluded = excluded_bases(c)
        u = universes(full, self.cfg.universe, self.excluded)
        widest = max(self.cfg.universe.top_n, key=self.cfg.universe.top_n.get)
        keep = sorted(set(ever_members(u[widest], full.index)) | set(self.cfg.universe.fixed_u1))
        self.m = Matrices(*(getattr(full, f)[keep] for f in _FIELDS))
        self.universes = {k: v[keep] for k, v in u.items()}
        self.adv = adv30(self.m, self.cfg.universe.adv_window_days)
        self.funding_hot = self._funding(keep)
        self._code = code_version()

    def _funding(self, symbols: list[str]) -> pd.DataFrame | None:
        fs = FundingStore(self.data_cfg.data_dir)
        mp = fs.root / "perps.json"
        if not mp.exists():
            return None
        perps = json.loads(mp.read_text())
        data = {s: fs.read(perps[s]) for s in symbols if s in perps}
        sg = self.cfg.signals
        return funding_hot_matrix(
            data,
            self.m.index,
            sg.funding_window_days,
            sg.funding_lookback_days,
            sg.funding_quantile,
            sg.funding_min_history_days,
        )

    # --- building blocks -------------------------------------------------------------------

    def window(self, period: str) -> tuple[pd.Timestamp, pd.Timestamp]:
        if period == "development+validation":
            return (
                utc(self.cfg.splits["development"][0]),
                utc(self.cfg.splits["validation"][1]),
            )
        a, b = self.cfg.splits[period]
        return utc(a), utc(b)

    def settings(self, *, benchmark: bool = False) -> RebalanceSettings:
        k = self.cfg.constraints
        return RebalanceSettings(
            initial_equity=k.initial_equity_usdt,
            max_weight=1.0 if benchmark else k.max_weight_per_coin,
            max_gross=k.max_gross,
            buffer=k.rebalance_buffer,
            min_order_usdt=k.min_order_usdt,
            breaker_drawdown=None if benchmark else k.breaker_drawdown,
        )

    def costs(self, stress: bool = False) -> LiquidityCostModel:
        return LiquidityCostModel.from_config(self.cfg.costs, stress=stress)

    def signals(self, **overrides: Any) -> PortfolioSignals:
        return self.cfg.signals.model_copy(update=overrides)

    def grid(self) -> list[tuple[str, PortfolioSignals]]:
        g = self.cfg.grid
        out = []
        for lb in g.s1_lookbacks:
            for w in g.s2_window:
                for rb in g.rebalance:
                    for tv in g.target_vol:
                        name = f"s1={'/'.join(map(str, lb))} s2={w} {rb} vol={tv:.0%}"
                        out.append(
                            (
                                name,
                                self.signals(
                                    s1_lookbacks=lb, s2_window=w, rebalance=rb, target_vol=tv
                                ),
                            )
                        )
        return out

    def model(self, sig: PortfolioSignals, universe: str) -> PortfolioSignalModel:
        inp = SignalInputs(self.m, self.universes[universe], self.funding_hot)
        return PortfolioSignalModel(sig, inp, self.cfg.constraints)

    def run(
        self,
        sig: PortfolioSignals,
        *,
        universe: str = "U2",
        kind: str = "P",
        period: str = "development",
        stress: bool = False,
        record: bool = True,
        write: bool = False,
        label: str = "",
    ) -> RunOut:
        start, end = self.window(period)
        model = self.model(sig, universe)
        res = run_rebalance(
            self.m,
            self.adv,
            lambda t: model.target(t, kind),
            rebalance_dates(self.m.index, sig.rebalance),
            start,
            end,
            self.settings(),
            self.costs(stress),
        )
        name = label or f"{kind}{'+S3' if sig.funding_overlay else ''}"
        out = self._wrap(res, name, universe, kind, period)
        if record:
            self._record(
                out, {"signals": sig, "kind": kind, "universe": universe, "stress": stress}, write
            )
        return out

    def benchmark(self, which: str, universe: str, period: str, *, record: bool = True) -> RunOut:
        start, end = self.window(period)
        u = self.universes[universe]
        rb = rebalance_dates(self.m.index, self.cfg.signals.rebalance)
        if which == "equal_weight":
            fn = equal_weight_fn(u)
        elif which == "liquidity_weight":
            fn = liquidity_weight_fn(u, self.adv)
        elif which == "btc_buy_and_hold":
            from quant_trading.backtest.rebalance import Target

            first = self.m.index[self.m.index > start][0]
            rb = pd.DatetimeIndex([first])

            def fn(t):
                return Target({"BTC/USDT": 1.0})
        else:
            raise ValueError(which)
        res = run_rebalance(
            self.m, self.adv, fn, rb, start, end, self.settings(benchmark=True), self.costs()
        )
        out = self._wrap(res, which, universe, "BENCHMARK", period)
        if record:
            self._record(out, {"benchmark": which, "universe": universe}, False)
        return out

    def cash(self, period: str) -> pd.Series:
        start, end = self.window(period)
        idx = self.m.index[(self.m.index > start) & (self.m.index <= end)]
        rate = self.cfg.benchmarks.get("cash_rate", 0.0)
        return cash_curve(idx, self.cfg.constraints.initial_equity_usdt, rate)

    def _wrap(self, res, name, universe, kind, period) -> RunOut:
        init = self.cfg.constraints.initial_equity_usdt
        eq = res.equity_curve.set_index("close_time_utc")["equity"]
        return RunOut(
            name, universe, kind, period, res, summarize(res, init), daily_returns(eq, init), eq
        )

    def _record(self, out: RunOut, identity: dict[str, Any], write: bool) -> None:
        ident = {
            k: (v.model_dump(mode="json") if hasattr(v, "model_dump") else v)
            for k, v in identity.items()
        }
        h = config_hash(
            {
                **ident,
                "constraints": self.cfg.constraints.model_dump(mode="json"),
                "costs": self.cfg.costs.model_dump(mode="json"),
            }
        )
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        eid = f"{self.cfg.name}-{out.label}-{out.universe}-{out.period}-{h[:8]}-{stamp}"
        start, end = self.window(out.period)
        rd = None
        if write:
            rd = self.reports / eid
            write_report(rd, out)
        record = {
            "experiment_id": eid,
            "strategy": {"name": self.cfg.name, "version": self.cfg.version},
            "timeframe": "1d",
            "symbols": [out.universe],
            "period": out.period,
            "window": {"start": start.isoformat(), "end": end.isoformat()},
            "config_hash": h,
            "identity": ident,
            "manifest_id": self.manifest_id,
            "code_version": self._code,
            "notes": f"D-12 {out.label}",
        }
        self.ledger.record_experiment(
            record,
            status="COMPLETED",
            metrics=_jsonable(out.summary),
            report_path=str(rd) if rd else None,
        )
        out.experiment_id, out.report_dir = eid, rd

    def family_trials(self) -> int:
        rows = self.ledger.experiments(strategy=self.cfg.name)
        hashes = {
            r["config_hash"]
            for r in rows
            if "benchmark" not in json.loads(r["record_json"]).get("identity", {})
        }
        return len(hashes)


_FIELDS = ("open", "high", "low", "close", "quote_volume")


def _latest_manifest_id(store: PanelStore) -> str:
    files = sorted((store.root / "manifests").glob("*.json"), key=lambda p: p.stat().st_mtime)
    return json.loads(files[-1].read_text())["manifest_id"]


def _jsonable(x: Any) -> Any:
    return json.loads(json.dumps(x, default=str))


def write_report(d: Path, out: RunOut) -> None:
    d.mkdir(parents=True, exist_ok=True)
    out.result.equity_curve.to_csv(d / "equity_curve.csv", index=False)
    out.result.weights.to_csv(d / "weights.csv", index=False)
    out.result.orders.to_csv(d / "orders.csv", index=False)
    (d / "metrics.json").write_text(json.dumps(_jsonable(out.summary), indent=2))


# --------------------------------------------------------------------------------------
# gates
# --------------------------------------------------------------------------------------


def regime_stats(p_eq: pd.Series, b_eq: pd.Series, initial: float, threshold: float) -> dict:
    pm = monthly_returns(p_eq, initial).set_index("month")["return"]
    bm = monthly_returns(b_eq, initial).set_index("month")["return"]
    df = pd.DataFrame({"p": pm, "b": bm}).dropna()
    bull, bear = df[df["b"] > threshold], df[df["b"] < -threshold]
    return {
        "bull_months": int(len(bull)),
        "bear_months": int(len(bear)),
        "p_bull_mean": float(bull["p"].mean()) if len(bull) else None,
        "b_bull_mean": float(bull["b"].mean()) if len(bull) else None,
        "p_bear_mean": float(bear["p"].mean()) if len(bear) else None,
        "b_bear_mean": float(bear["b"].mean()) if len(bear) else None,
    }


def apply_gates(g, ev: dict[str, Any]) -> dict[str, Any]:
    """``ev`` holds every measured input; returns label and the pass/fail/insufficient lists."""
    passed, failed, insufficient = [], [], []

    def check(ok: bool | None, text: str) -> None:
        if ok is None:
            insufficient.append(text)
        else:
            (passed if ok else failed).append(text)

    if ev["rebalances"] < g.min_rebalances:
        insufficient.append(f"only {ev['rebalances']} rebalances (< {g.min_rebalances})")
    d = ev["dsr"]["dsr"]
    check(
        None if not math.isfinite(d) else d >= g.min_dsr,
        f"DSR {d:.3f} (N={ev['dsr']['n_trials']}, need >= {g.min_dsr})",
    )
    check(ev["pbo"]["pbo"] < g.max_pbo, f"PBO {ev['pbo']['pbo']:.3f} (need < {g.max_pbo})")
    sp, sb = ev["sharpe"], ev["benchmark_sharpe"]
    check(
        sp is not None and sb is not None and sp > sb, f"Sharpe {_f(sp)} vs equal-weight {_f(sb)}"
    )
    pb = ev["sharpe_diff_bootstrap"]["prob_le_zero"]
    check(
        None if pb is None else pb <= g.max_bootstrap_prob_sharpe_not_better,
        f"weekly bootstrap P(Sharpe diff <= 0) = {_f(pb)} "
        f"(need <= {g.max_bootstrap_prob_sharpe_not_better})",
    )
    dd, bdd = -ev["max_drawdown"], -ev["benchmark_max_drawdown"]
    check(
        dd <= g.max_dd_ratio_to_equal_weight * bdd,
        f"max DD {dd:.1%} vs {g.max_dd_ratio_to_equal_weight:.0%} of equal-weight {bdd:.1%}",
    )
    check(dd <= g.max_drawdown, f"max DD {dd:.1%} (need <= {g.max_drawdown:.0%})")
    cs = ev["cost_share_of_gross"]
    check(
        cs is not None and cs <= g.max_cost_share_of_gross,
        "costs "
        + ("vs non-positive gross" if cs is None else f"{cs:.1%} of gross")
        + f" (need <= {g.max_cost_share_of_gross:.0%})",
    )
    rp = ev["random_percentile"]
    check(
        rp >= g.min_random_percentile,
        f"Sharpe percentile vs random portfolios {rp:.1f} (need >= {g.min_random_percentile})",
    )
    r = ev["regimes"]
    if r["bull_months"]:
        check(
            r["p_bull_mean"] >= r["b_bull_mean"] - g.max_bull_shortfall,
            f"bull months mean {r['p_bull_mean']:+.1%} vs equal-weight {r['b_bull_mean']:+.1%}",
        )
    if r["bear_months"]:
        check(
            r["p_bear_mean"] > r["b_bear_mean"],
            f"bear months mean {r['p_bear_mean']:+.1%} vs equal-weight {r['b_bear_mean']:+.1%}",
        )
    gap = ev["survivorship_sharpe_gap"]
    text = f"Sharpe(U3) - Sharpe(U2) = {_f(gap)} (limit {g.max_survivorship_sharpe_gap})"
    if gap is None or gap > g.max_survivorship_sharpe_gap:
        insufficient.append(text)
    else:
        passed.append(text)
    label = "INSUFFICIENT_EVIDENCE" if insufficient else "REJECTED" if failed else "PAPER_CANDIDATE"
    return {"label": label, "passed": passed, "failed": failed, "insufficient": insufficient}


def _f(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.3f}"


# --------------------------------------------------------------------------------------
# protocol
# --------------------------------------------------------------------------------------


def paper_pool(r: PortfolioResearch) -> list[str]:
    """Coins ever in the widest universe at a weekly rebalance of the pseudo-OOS period."""
    start, end = r.window("pseudo_oos")
    widest = max(r.cfg.universe.top_n, key=r.cfg.universe.top_n.get)
    dates = rebalance_dates(r.m.index, "weekly")
    dates = dates[(dates > start) & (dates <= end)]
    return sorted(set(ever_members(r.universes[widest], dates)) | set(r.cfg.universe.fixed_u1))


def protocol_content(r: PortfolioResearch) -> dict[str, Any]:
    pool = r.ledger.freezes(POOL_FREEZE)
    return {
        "config": r.cfg.model_dump(mode="json"),
        "panel_manifest_id": r.manifest_id,
        "pool_freeze_hash": pool[0]["content_hash"] if pool else None,
        "research_symbols": len(r.m.symbols),
        "funding_coins": 0 if r.funding_hot is None else int(r.funding_hot.shape[1]),
        "grid_size": len(r.grid()),
        "paper_pool": paper_pool(r),
    }


def _hash(content: dict) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


def protocol_name(r: PortfolioResearch) -> str:
    return f"{r.cfg.name}-{r.cfg.version}"


def freeze_protocol(r: PortfolioResearch) -> str:
    name = protocol_name(r)
    if any(f["name"] == name for f in r.ledger.freezes(PROTOCOL_KIND)):
        raise PortfolioProtocolError(f"{name} is already frozen")
    return r.ledger.record_freeze(PROTOCOL_KIND, name, protocol_content(r))


def assert_frozen(r: PortfolioResearch) -> dict[str, Any]:
    name = protocol_name(r)
    rows = [f for f in r.ledger.freezes(PROTOCOL_KIND) if f["name"] == name]
    if not rows:
        raise PortfolioProtocolError(f"{name} has not been frozen")
    content = protocol_content(r)
    if _hash(content) != rows[-1]["content_hash"]:
        raise PortfolioProtocolError(f"{name} changed after it was frozen")
    return {"hash": rows[-1]["content_hash"], **content}


def validation_done(r: PortfolioResearch) -> list[dict]:
    name = protocol_name(r)
    return [
        e
        for e in r.ledger.evaluations(VALIDATION_STAGE)
        if json.loads(e["gate_json"]).get("protocol") == name
    ]


# --------------------------------------------------------------------------------------
# pipelines
# --------------------------------------------------------------------------------------


def _row(o: RunOut) -> dict[str, Any]:
    s = o.summary
    return {
        "run": o.label,
        "universe": o.universe,
        "net_return": s.get("net_return"),
        "cagr": s.get("annualized_return"),
        "vol": s.get("annualized_volatility"),
        "sharpe": s.get("sharpe"),
        "max_dd": s.get("max_drawdown"),
        "avg_exposure": s.get("avg_exposure"),
        "turnover_per_year": s.get("turnover_per_year"),
        "cost_share": s.get("cost_share_of_gross"),
        "breakers": sum(1 for e in s.get("breaker_events", []) if "resumed" not in e),
        "experiment_id": o.experiment_id,
    }


def period_table(r: PortfolioResearch, period: str, sigs: dict[str, tuple]) -> list[RunOut]:
    outs = []
    for u in ("U1", "U2", "U3"):
        for label, (sig, kind) in sigs.items():
            outs.append(r.run(sig, universe=u, kind=kind, period=period, write=True, label=label))
        outs.append(r.benchmark("equal_weight", u, period))
        if u != "U1":
            outs.append(r.benchmark("liquidity_weight", u, period))
    outs.append(r.benchmark("btc_buy_and_hold", "U1", period))
    return outs


def yearly(o: RunOut) -> dict[str, float]:
    eq = o.equity
    ends = eq.groupby(eq.index.year).last()
    starts = ends.shift(1)
    starts.iloc[0] = o.result.portfolio.initial_cash
    return {str(y): float(ends[y] / starts[y] - 1) for y in ends.index}


def run_development(r: PortfolioResearch) -> dict[str, Any]:
    base = r.cfg.signals
    sigs = {
        "P": (base, "P"),
        "S1": (base, "S1"),
        "S2": (base, "S2"),
        "P+S3": (base.model_copy(update={"funding_overlay": True}), "P"),
    }
    outs = period_table(r, "development", sigs)
    rows = [_row(o) for o in outs]
    cash = r.cash("development")
    init = r.cfg.constraints.initial_equity_usdt
    rows.append({"run": "cash", "universe": "-", "net_return": float(cash.iloc[-1] / init - 1)})
    years = {f"{o.label} {o.universe}": yearly(o) for o in outs}
    out = {"period": "development", "rows": rows, "yearly_returns": years}
    d = r.reports / "development"
    d.mkdir(parents=True, exist_ok=True)
    (d / "summary.json").write_text(json.dumps(_jsonable(out), indent=2))
    return out


def run_validation(r: PortfolioResearch, *, workers: int | None = None) -> dict[str, Any]:
    proto = assert_frozen(r)
    if validation_done(r):
        raise PortfolioProtocolError("validation already evaluated for this protocol (single use)")
    g = r.cfg.gates
    gu = r.cfg.universe.gate_universe
    base = r.cfg.signals
    s3 = base.model_copy(update={"funding_overlay": True})
    init = r.cfg.constraints.initial_equity_usdt
    workers = workers if workers is not None else max(1, (os.cpu_count() or 2) - 1)

    runs = {
        "P": {
            u: r.run(base, universe=u, period="validation", write=True, label="P")
            for u in ("U1", "U2", "U3")
        },
        "P+S3": {
            u: r.run(s3, universe=u, period="validation", write=True, label="P+S3")
            for u in ("U1", "U2", "U3")
        },
    }
    stress = {
        k: r.run(sig, universe=gu, period="validation", stress=True, label=f"{k} stress")
        for k, sig in (("P", base), ("P+S3", s3))
    }
    bench = {
        "equal_weight": r.benchmark("equal_weight", gu, "validation"),
        "liquidity_weight": r.benchmark("liquidity_weight", gu, "validation"),
        "btc_buy_and_hold": r.benchmark("btc_buy_and_hold", "U1", "validation"),
    }
    ew = bench["equal_weight"]

    # grid: validation Sharpe spread (DSR) and dev+val return matrix (PBO)
    grid_val, grid_full = [], []
    for name, sig in r.grid():
        grid_val.append(r.run(sig, universe=gu, period="validation", label=f"grid {name}"))
        grid_full.append(
            r.run(sig, universe=gu, period="development+validation", label=f"grid {name}")
        )
    trial_sharpes = [o.summary.get("sharpe") for o in grid_val]
    n_trials = max(g.min_trials, r.family_trials())
    mat = pd.concat([o.returns for o in grid_full], axis=1).dropna().to_numpy()
    pbo = pbo_cscv(mat, g.pbo_blocks)

    # random portfolios matched on exposure and turnover of P
    p = runs["P"][gu]
    start, end = r.window("validation")
    setup = RandomSetup(
        m=r.m,
        adv=r.adv,
        universe=r.universes[gu],
        dates=rebalance_dates(r.m.index, base.rebalance),
        start=start,
        end=end,
        settings=r.settings(),
        costs=r.costs(),
        exposure=p.summary["avg_exposure"],
    )
    cal = calibrate_q(
        setup,
        p.summary["turnover_per_year"],
        pilot=50,
        offset=10_000_000 + g.random_seed_offset,
        workers=workers,
    )
    rnd = run_many(
        setup, cal["q"], [g.random_seed_offset + i for i in range(g.random_portfolios)], workers
    )
    rnd_sharpes = np.array([x["sharpe"] if x["sharpe"] is not None else np.nan for x in rnd])

    def evaluate(key: str) -> dict[str, Any]:
        o = runs[key][gu]
        s = o.summary
        pct = _percentile(s["sharpe"], rnd_sharpes)
        u3, u2 = runs[key]["U3"].summary.get("sharpe"), s.get("sharpe")
        ev = {
            "rebalances": s["rebalances"],
            "dsr": deflated_sharpe_of(o.returns.to_numpy(), trial_sharpes, n_trials),
            "pbo": pbo,
            "sharpe": s.get("sharpe"),
            "benchmark_sharpe": ew.summary.get("sharpe"),
            "sharpe_diff_bootstrap": weekly_block_bootstrap(
                o.returns, ew.returns, g.bootstrap_samples, g.bootstrap_seed
            ),
            "max_drawdown": s["max_drawdown"],
            "benchmark_max_drawdown": ew.summary["max_drawdown"],
            "cost_share_of_gross": s.get("cost_share_of_gross"),
            "random_percentile": pct,
            "regimes": regime_stats(o.equity, ew.equity, init, g.regime_month_threshold),
            "survivorship_sharpe_gap": None if u3 is None or u2 is None else u3 - u2,
            "stress_sharpe": stress[key].summary.get("sharpe"),
            "stress_net_return": stress[key].summary.get("net_return"),
        }
        return {"inputs": ev, **apply_gates(g, ev)}

    results = {"P": evaluate("P"), "P+S3": evaluate("P+S3")}
    s3_vs_p = weekly_block_bootstrap(
        runs["P+S3"][gu].returns, runs["P"][gu].returns, g.bootstrap_samples, g.bootstrap_seed
    )
    s3_on = (
        results["P+S3"]["label"] == "PAPER_CANDIDATE"
        and s3_vs_p["prob_le_zero"] is not None
        and s3_vs_p["prob_le_zero"] <= g.max_bootstrap_prob_sharpe_not_better
    )
    out = {
        "protocol": protocol_name(r),
        "protocol_hash": proto["hash"],
        "evaluated_at_utc": datetime.now(UTC).isoformat(),
        "results": results,
        "s3_vs_p_bootstrap": s3_vs_p,
        "s3_enabled": s3_on,
        "random": {
            "calibration": cal,
            "sharpe_p5_p50_p95": _pcts(rnd_sharpes),
            "mean_turnover": float(np.mean([x["turnover_per_year"] for x in rnd])),
        },
        "grid": [
            {
                "config": n,
                "validation_sharpe": o.summary.get("sharpe"),
                "dev_val_sharpe": f.summary.get("sharpe"),
            }
            for (n, _), o, f in zip(r.grid(), grid_val, grid_full, strict=True)
        ],
        "table": [_row(o) for d in runs.values() for o in d.values()]
        + [_row(o) for o in stress.values()]
        + [_row(o) for o in bench.values()],
        "cash_4pct_return": float(r.cash("validation").iloc[-1] / init - 1),
    }
    for key in ("P", "P+S3"):
        o = runs[key][gu]
        r.ledger.record_evaluation(
            stage=VALIDATION_STAGE,
            strategy=r.cfg.name,
            timeframe="1d",
            symbols=[gu],
            cfg_hash=proto["hash"],
            base_experiment_id=o.experiment_id,
            label=results[key]["label"],
            gate={"protocol": protocol_name(r), "variant": key, **_jsonable(results[key])},
            report_path=str(o.report_dir),
        )
    d = r.reports / "validation"
    d.mkdir(parents=True, exist_ok=True)
    (d / "summary.json").write_text(json.dumps(_jsonable(out), indent=2))
    return out


def run_pseudo_oos(r: PortfolioResearch) -> dict[str, Any]:
    if not validation_done(r):
        raise PortfolioProtocolError("pseudo-OOS is reported only after the single validation")
    base = r.cfg.signals
    sigs = {"P": (base, "P"), "P+S3": (base.model_copy(update={"funding_overlay": True}), "P")}
    outs = period_table(r, "pseudo_oos", sigs)
    init = r.cfg.constraints.initial_equity_usdt
    p3 = next(o for o in outs if o.label == "P" and o.universe == "U3")
    first = {s: r.m.close[s].first_valid_index() for s in r.m.symbols}
    late = {
        s for s, t in first.items() if t is not None and t >= pd.Timestamp("2021-01-01", tz="UTC")
    }
    pnl = _pnl_by_symbol(p3)
    total = sum(pnl.values())
    out = {
        "period": "pseudo_oos",
        "note": "already seen (A 4h holdout window): report only, never a gate",
        "rows": [_row(o) for o in outs],
        "cash_4pct_return": float(r.cash("pseudo_oos").iloc[-1] / init - 1),
        "survivorship_u3": {
            "coins_held": len(pnl),
            "coins_listed_2021_or_later": sorted(s for s in pnl if s in late),
            "pnl_from_late_listings": float(sum(v for s, v in pnl.items() if s in late)),
            "total_pnl": float(total),
        },
        "a_4h_holdout_reference": "A 4h BTC+ETH holdout (same window): +3.75%, DD -9.0%",
    }
    d = r.reports / "pseudo_oos"
    d.mkdir(parents=True, exist_ok=True)
    (d / "summary.json").write_text(json.dumps(_jsonable(out), indent=2))
    return out


def _pnl_by_symbol(o: RunOut) -> dict[str, float]:
    pf = o.result.portfolio
    pnl: dict[str, float] = {}
    for t in pf.trades:
        pnl[t.symbol] = pnl.get(t.symbol, 0.0) + t.net_pnl
    for s, p in pf.positions.items():
        pnl[s] = pnl.get(s, 0.0) + p.quantity * pf.mark_of(s) - p.buy_notional - p.entry_fee
    return pnl


def _percentile(x: float | None, sample: np.ndarray) -> float:
    s = sample[np.isfinite(sample)]
    if x is None or not len(s):
        return math.nan
    return float(100.0 * ((s < x).sum() + 0.5 * (s == x).sum()) / len(s))


def _pcts(a: np.ndarray) -> list[float]:
    s = a[np.isfinite(a)]
    return [float(np.percentile(s, q)) for q in (5, 50, 95)] if len(s) else []
