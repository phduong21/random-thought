"""Development, single validation and single holdout of the HOSE momentum portfolio (D-13)."""

from __future__ import annotations

import hashlib
import json
import multiprocessing as mp
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from quant_trading.data.vn import VnStore
from quant_trading.evaluation.ledger import Ledger, code_version
from quant_trading.evaluation.overfitting import (
    deflated_sharpe,
    moments,
    pbo_cscv,
    weekly_block_bootstrap,
)
from quant_trading.strategies.vn_momentum import VnPanel, VnResult, VnSignals, build_panel, simulate

YEAR = 250.0
PROTOCOL = "VN_PROTOCOL"
STAGES = {"validation": "VN_VALIDATION", "holdout": "VN_HOLDOUT"}
INDEX_URL = (
    "https://services.entrade.com.vn/chart-api/v2/ohlcs/index"
    "?resolution=1D&symbol=VNINDEX&from=946684800&to={to}"
)


def fetch_index() -> pd.Series:
    """VNINDEX daily closes (Entrade: VNDirect's public history of the index starts in 2017)."""
    url = INDEX_URL.format(to=int(datetime.now(UTC).timestamp()))
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        got = json.load(response)
    day = (pd.to_datetime(got["t"], unit="s") + pd.Timedelta(hours=7)).normalize()
    return pd.Series(got["c"], index=day, name="vnindex").groupby(level=0).last()


def sharpe(r: np.ndarray) -> float:
    sd = r.std(ddof=1)
    return float(r.mean() / sd * np.sqrt(YEAR)) if sd > 0 else 0.0


def returns(res: VnResult, initial: float) -> pd.Series:
    eq = np.r_[initial, res.equity]
    return pd.Series(eq[1:] / eq[:-1] - 1, index=res.dates)


def summary(res: VnResult, initial: float) -> dict[str, Any]:
    r = returns(res, initial)
    eq = np.r_[initial, res.equity]
    years = len(r) / YEAR
    gross = res.equity[-1] - initial + res.costs
    return {
        "return": float(eq[-1] / initial - 1),
        "cagr": float((eq[-1] / initial) ** (1 / years) - 1),
        "vol": float(r.std(ddof=1) * np.sqrt(YEAR)),
        "sharpe": sharpe(r.to_numpy()),
        "max_drawdown": float((eq / np.maximum.accumulate(eq) - 1).min()),
        "avg_exposure": float(1 - np.mean(res.cash / res.equity)),
        "cost_share_of_gross": float(res.costs / gross) if gross > 0 else None,
        "turnover_per_year": float(res.traded / res.equity.mean() / years),
        "rebalances": len(res.decisions),
        "orders": len(res.orders),
        "dropped_orders": res.dropped,
        "written_off": res.written_off,
    }


def dsr(r: np.ndarray, trials: list[float], n: int) -> dict[str, float]:
    skew, kurt = moments(r)
    var = float(np.var(np.array(trials) / np.sqrt(YEAR), ddof=1))
    return deflated_sharpe(sharpe(r) / np.sqrt(YEAR), var, n, len(r), skew, kurt)


_JOB: tuple | None = None


def _init(*job: Any) -> None:
    global _JOB
    _JOB = job


def _random_sharpe(seed: int) -> float:
    sig, start, end, ex = _JOB
    rng = np.random.default_rng(seed)
    res = simulate(sig, lambda t: sig.random(t, rng), start, end, ex)
    return sharpe(returns(res, ex["initial_vnd"]).to_numpy())


class VnResearch:
    def __init__(self, config: str | Path = "configs/vn_momentum.yaml", data_dir="data") -> None:
        self.cfg = yaml.safe_load(Path(config).read_text())
        self.ex = self.cfg["execution"]
        self.store = VnStore(data_dir)
        stocks = pd.read_parquet(self.store.root / "stocks.parquet")
        index = pd.read_parquet(self.store.root / "vnindex.parquet")["vnindex"]
        index = index[index.index >= "2012-01-01"]
        index = index[index.index <= self.cfg["splits"]["holdout"][1]]
        self.p: VnPanel = build_panel(self.store, stocks["code"].tolist(), index)
        self.ledger = Ledger("reports/ledger.sqlite")
        self.out = Path("reports/vn")
        h = hashlib.sha256()
        for a in (self.p.adj_close, self.p.close, self.p.value, self.p.index):
            h.update(np.nan_to_num(a).tobytes())
        self.data_hash = h.hexdigest()

    def signals(self, **override: Any) -> VnSignals:
        return VnSignals(self.p, self.cfg["universe"], {**self.cfg["signals"], **override})

    def window(self, *names: str) -> tuple[pd.Timestamp, pd.Timestamp]:
        s = self.cfg["splits"]
        return pd.Timestamp(s[names[0]][0]), pd.Timestamp(s[names[-1]][1])

    def index_result(self, *names: str) -> dict[str, float]:
        a, b = self.window(*names)
        s = pd.Series(self.p.index, index=self.p.dates)
        base = s[s.index <= a].iloc[-1]
        s = s[(s.index > a) & (s.index <= b)]
        eq = np.r_[base, s.to_numpy()]
        r = eq[1:] / eq[:-1] - 1
        dd = float((eq / np.maximum.accumulate(eq) - 1).min())
        return {"return": float(eq[-1] / base - 1), "sharpe": sharpe(r), "max_drawdown": dd}

    def record(self, name: str, period: str, out: dict[str, Any], override: dict) -> None:
        ident = {"run": name, "signals": {**self.cfg["signals"], **override}, "execution": self.ex}
        h = hashlib.sha256(json.dumps(ident, sort_keys=True).encode()).hexdigest()
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        a, b = self.window(*period.split("+"))
        self.ledger.record_experiment(
            {
                "experiment_id": f"vn_momentum-{name}-{period}-{h[:8]}-{stamp}",
                "strategy": {"name": self.cfg["name"], "version": self.cfg["version"]},
                "timeframe": "1d",
                "symbols": ["HOSE"],
                "period": period,
                "window": {"start": str(a), "end": str(b)},
                "config_hash": h,
                "manifest_id": self.data_hash[:16],
                "code_version": self._code,
                "identity": ident,
            },
            status="COMPLETED",
            metrics=out,
        )

    @property
    def _code(self) -> dict:
        if not hasattr(self, "_cv"):
            self._cv = code_version()
        return self._cv

    def compare(self, period: str) -> dict[str, Any]:
        sig, (a, b) = self.signals(), self.window(period)
        runs = {
            "strategy": simulate(sig, sig.target, a, b, self.ex),
            "strategy_stress": simulate(sig, sig.target, a, b, self.ex, stress=True),
            "equal_weight": simulate(sig, sig.equal_weight, a, b, self.ex),
        }
        rows = {k: summary(v, self.ex["initial_vnd"]) for k, v in runs.items()}
        for k, v in rows.items():
            self.record(k, period, v, {})
        rows["vnindex"] = self.index_result(period)
        years = {}
        for k, v in runs.items():
            r = returns(v, self.ex["initial_vnd"])
            years[k] = {int(y): float((1 + g).prod() - 1) for y, g in r.groupby(r.index.year)}
        return {"rows": rows, "years": years, "runs": runs}

    def grid(self) -> list[dict[str, Any]]:
        g = self.cfg["grid"]
        return [
            {"momentum_days": m, "holdings": n, "regime_sma_days": s}
            for m in g["momentum_days"]
            for n in g["holdings"]
            for s in g["regime_sma_days"]
        ]

    def content(self) -> dict[str, Any]:
        return {"config": self.cfg, "data_hash": self.data_hash, "stocks": len(self.p.codes)}

    def freeze(self) -> str:
        name = f"{self.cfg['name']}-{self.cfg['version']}"
        if any(f["name"] == name for f in self.ledger.freezes(PROTOCOL)):
            raise RuntimeError(f"{name} is already frozen")
        return self.ledger.record_freeze(PROTOCOL, name, self.content())

    def _single_use(self, stage: str) -> str:
        name = f"{self.cfg['name']}-{self.cfg['version']}"
        rows = [f for f in self.ledger.freezes(PROTOCOL) if f["name"] == name]
        blob = json.dumps(self.content(), sort_keys=True, default=str).encode()
        if not rows or rows[-1]["content_hash"] != hashlib.sha256(blob).hexdigest():
            raise RuntimeError("protocol not frozen, or rules/data changed after the freeze")
        done = self.ledger.evaluations(STAGES[stage])
        if any(e["config_hash"] == rows[-1]["content_hash"] for e in done):
            raise RuntimeError(f"{stage} was already used for this protocol")
        return rows[-1]["content_hash"]

    def validate(self, workers: int = 8) -> dict[str, Any]:
        protocol = self._single_use("validation")
        g, init = self.cfg["gates"], self.ex["initial_vnd"]
        cmp = self.compare("validation")
        a, b = self.window("validation")
        full = self.window("development", "validation")
        r = returns(cmp["runs"]["strategy"], init)
        ew = returns(cmp["runs"]["equal_weight"], init)
        trials, matrix = [], []
        for over in self.grid():
            sig = self.signals(**over)
            one = simulate(sig, sig.target, a, b, self.ex)
            trials.append(sharpe(returns(one, init).to_numpy()))
            self.record("grid", "validation", summary(one, init), over)
            both = simulate(sig, sig.target, *full, self.ex)
            matrix.append(returns(both, init).to_numpy())
        with mp.get_context("spawn").Pool(workers, _init, (self.signals(), a, b, self.ex)) as pool:
            rnd = np.array(pool.map(_random_sharpe, range(g["random_portfolios"]), chunksize=16))
        s, e = cmp["rows"]["strategy"], cmp["rows"]["equal_weight"]
        deflated = dsr(r.to_numpy(), trials, len(trials))
        pbo = pbo_cscv(np.column_stack(matrix), g["pbo_blocks"])
        boot = weekly_block_bootstrap(
            r.tz_localize("UTC"), ew.tz_localize("UTC"), g["bootstrap_samples"], g["bootstrap_seed"]
        )
        pct = float(100 * (rnd < s["sharpe"]).mean())
        limit = g["max_dd_ratio_to_equal_weight"]
        cost = s["cost_share_of_gross"]
        checks = {
            "dsr": (deflated["dsr"], deflated["dsr"] >= g["min_dsr"]),
            "pbo": (pbo["pbo"], pbo["pbo"] < g["max_pbo"]),
            "sharpe_above_equal_weight": (s["sharpe"] - e["sharpe"], s["sharpe"] > e["sharpe"]),
            "bootstrap_prob_not_better": (
                boot["prob_le_zero"],
                boot["prob_le_zero"] <= g["max_bootstrap_prob_sharpe_not_better"],
            ),
            "drawdown_ratio": (
                s["max_drawdown"] / e["max_drawdown"],
                s["max_drawdown"] >= limit * e["max_drawdown"],
            ),
            "max_drawdown": (s["max_drawdown"], -s["max_drawdown"] <= g["max_drawdown"]),
            "cost_share": (cost, cost is not None and cost <= g["max_cost_share_of_gross"]),
            "random_percentile": (pct, pct >= g["min_random_percentile"]),
        }
        enough = s["rebalances"] >= g["min_rebalances"]
        ok = all(v[1] for v in checks.values())
        label = "INSUFFICIENT_EVIDENCE" if not enough else "PASSED" if ok else "REJECTED"
        out = {
            "label": label,
            "checks": {k: {"value": v[0], "passed": bool(v[1])} for k, v in checks.items()},
            "rows": cmp["rows"],
            "years": cmp["years"],
            "random_sharpe_p5_p50_p95": [float(x) for x in np.percentile(rnd, [5, 50, 95])],
            "grid_sharpe_min_max": [min(trials), max(trials)],
        }
        self._finish("validation", protocol, label, out)
        return out

    def holdout(self) -> dict[str, Any]:
        protocol = self._single_use("holdout")
        passed = [
            e
            for e in self.ledger.evaluations(STAGES["validation"])
            if e["config_hash"] == protocol and e["label"] == "PASSED"
        ]
        if not passed:
            raise RuntimeError("the holdout opens only after passing validation")
        g, cmp = self.cfg["holdout_gates"], self.compare("holdout")
        s, e = cmp["rows"]["strategy"], cmp["rows"]["equal_weight"]
        ok = (
            s["return"] > g["min_return"]
            and s["sharpe"] > e["sharpe"]
            and -s["max_drawdown"] <= g["max_drawdown"]
        )
        out = {
            "label": "PAPER_CANDIDATE" if ok else "REJECTED",
            "rows": cmp["rows"],
            "years": cmp["years"],
        }
        self._finish("holdout", protocol, out["label"], out)
        return out

    def _finish(self, stage: str, protocol: str, label: str, out: dict[str, Any]) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        path = self.out / f"{stage}.json"
        path.write_text(json.dumps(out, indent=2, default=float))
        self.ledger.record_evaluation(
            stage=STAGES[stage],
            strategy=self.cfg["name"],
            timeframe="1d",
            symbols=["HOSE"],
            cfg_hash=protocol,
            base_experiment_id=f"vn-{stage}",
            label=label,
            gate=json.loads(json.dumps(out, default=float)),
            report_path=str(path),
        )
