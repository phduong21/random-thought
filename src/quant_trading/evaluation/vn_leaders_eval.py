"""Single validation and single holdout of the calm-leaders portfolio (PROGRESS D-14)."""

from __future__ import annotations

import hashlib
import json
import multiprocessing as mp
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from quant_trading.evaluation.overfitting import deflated_sharpe, moments, weekly_block_bootstrap
from quant_trading.evaluation.vn_eval import YEAR, VnResearch, returns, sharpe, summary
from quant_trading.strategies.vn_leaders import BlendSignals, LeaderSignals
from quant_trading.strategies.vn_momentum import VnResult, simulate, week_starts

PROTOCOL = "VN_LEADERS_PROTOCOL"
STAGES = {
    "validation": "VN_LEADERS_VALIDATION",
    "holdout": "VN_LEADERS_HOLDOUT",
    "final": "VN_BLEND_FINAL",
}
EQUAL_WEIGHT_VND = 2e9  # a small account cannot buy a lot of each of ~70 stocks

_JOB: tuple | None = None


def _init(*job: Any) -> None:
    global _JOB
    _JOB = job


def _random_sharpe(seed: int) -> float:
    sig, a, b, ex, weeks, replace = _JOB
    fn = sig.follow_random(np.random.default_rng(seed), replace)
    res = simulate(sig, fn, a, b, ex, decide_on=weeks)
    return sharpe(returns(res, ex["initial_vnd"]).to_numpy())


class LeadersResearch(VnResearch):
    def __init__(self, config: str | Path = "configs/vn_leaders.yaml", data_dir="data") -> None:
        super().__init__(config, data_dir)
        self.out = Path("reports/vn_leaders")

    def leaders(self, **change: Any) -> LeaderSignals:
        return LeaderSignals(self.p, *self._rules(change))

    def _rules(self, change: dict[str, Any]) -> tuple[dict, dict]:
        universe, signals = dict(self.cfg["universe"]), dict(self.cfg["signals"])
        for k, v in change.items():
            (universe if k in universe else signals)[k] = v
        if "holdings" in change:
            signals["keep_rank"] = int(round(1.5 * change["holdings"]))
        return universe, signals

    def play(self, sig: LeaderSignals, a, b, *, session: int = 0, **kw: Any) -> VnResult:
        weeks = week_starts(self.p.dates, session)
        return simulate(sig, sig.follow(), a, b, self.ex, decide_on=weeks, **kw)

    def equal(self, sig: LeaderSignals, a, b) -> VnResult:
        ex = {**self.ex, "initial_vnd": EQUAL_WEIGHT_VND, "rebalance_buffer": 0.005}
        return simulate(sig, sig.equal_weight, a, b, ex)

    def index_returns(self, a, b) -> pd.Series:
        s = pd.Series(self.p.index, index=self.p.dates).pct_change()
        return (
            s[(s.index > a) & (s.index <= b)]
            + self.cfg["benchmarks"]["index_dividend_yield"] / YEAR
        )

    def measure(self, a, b, *, random: bool, workers: int = 8) -> dict[str, Any]:
        init, g = self.ex["initial_vnd"], self.cfg["gates"]
        sig = self.leaders()
        res, eq = self.play(sig, a, b), self.equal(sig, a, b)
        r, e, x = returns(res, init), returns(eq, EQUAL_WEIGHT_VND), self.index_returns(a, b)
        curve = np.r_[1.0, (1 + x).cumprod()]
        rows = {
            "strategy": summary(res, init),
            "strategy_stress": summary(self.play(sig, a, b, stress=True), init),
            "equal_weight": summary(eq, EQUAL_WEIGHT_VND),
            "vnindex_with_dividends": {
                "return": float(curve[-1] - 1),
                "cagr": float(curve[-1] ** (YEAR / len(x)) - 1),
                "sharpe": sharpe(x.to_numpy()),
                "max_drawdown": float((curve / np.maximum.accumulate(curve) - 1).min()),
            },
        }
        names = [set(d["target"]) for d in res.decisions]
        new = [len(n - o) / len(n) for o, n in zip(names, names[1:], strict=False) if n]
        out: dict[str, Any] = {"rows": rows, "replaced_per_review": float(np.mean(new))}
        out["years"] = {
            k: {int(y): float((1 + v).prod() - 1) for y, v in s.groupby(s.index.year)}
            for k, s in (("strategy", r), ("equal_weight", e), ("vnindex_with_dividends", x))
        }
        boot = weekly_block_bootstrap(
            r.tz_localize("UTC"),
            e.reindex(r.index).tz_localize("UTC"),
            g["bootstrap_samples"],
            g["bootstrap_seed"],
        )
        out["bootstrap_prob_not_better"] = boot["prob_le_zero"]
        boot = weekly_block_bootstrap(
            r.tz_localize("UTC"),
            x.reindex(r.index).tz_localize("UTC"),
            g["bootstrap_samples"],
            g["bootstrap_seed"],
        )
        out["bootstrap_prob_not_better_than_index"] = boot["prob_le_zero"]
        skew, kurt = moments(r.to_numpy())
        psr = deflated_sharpe(sharpe(r.to_numpy()) / np.sqrt(YEAR), 0.0, 1, len(r), skew, kurt)
        out["probabilistic_sharpe"] = psr["dsr"]
        if random:
            job = (sig, a, b, self.ex, week_starts(self.p.dates), out["replaced_per_review"])
            with mp.get_context("spawn").Pool(workers, _init, job) as pool:
                rnd = np.array(pool.map(_random_sharpe, range(g["random_portfolios"]), 16))
            out["random_percentile"] = float(100 * (rnd < rows["strategy"]["sharpe"]).mean())
            out["random_sharpe_p5_p50_p95"] = [float(v) for v in np.percentile(rnd, [5, 50, 95])]
        return out

    def around(self, a, b) -> dict[str, Any]:
        """Nearby rules and other review days, each against the equal-weight benchmark."""
        n, init = self.cfg["neighbours"], self.ex["initial_vnd"]
        base = sharpe(returns(self.equal(self.leaders(), a, b), EQUAL_WEIGHT_VND).to_numpy())
        near = {}
        for h in n["holdings"]:
            for s in n["market_sma_days"]:
                for w in n["weak_market_exposure"]:
                    for f in n["min_value_vnd"]:
                        sig = self.leaders(
                            holdings=h, market_sma_days=s, weak_market_exposure=w, min_value_vnd=f
                        )
                        q = returns(self.play(sig, a, b), init).to_numpy()
                        near[f"n{h} sma{s} weak{w} {f / 1e9:.0f}bn"] = sharpe(q)
        days = [
            sharpe(returns(self.play(self.leaders(), a, b, session=k), init).to_numpy())
            for k in range(5)
        ]
        index = sharpe(self.index_returns(a, b).to_numpy())
        return {
            "index_sharpe": index,
            "share_above_index": float(np.mean([v > index for v in near.values()])),
            "weekdays_above_index": int(sum(d > index for d in days)),
            "equal_weight_sharpe": base,
            "neighbour_sharpes": near,
            "share_above": float(np.mean([v > base for v in near.values()])),
            "weekday_sharpes": days,
            "weekdays_above": int(sum(d > base for d in days)),
        }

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
        h = rows[-1]["content_hash"]
        if any(e["config_hash"] == h for e in self.ledger.evaluations(STAGES[stage])):
            raise RuntimeError(f"{stage} was already used for this protocol")
        return h

    def validate(self) -> dict[str, Any]:
        protocol = self._single_use("validation")
        a, b = self.window("validation")
        out, near, g = self.measure(a, b, random=True), self.around(a, b), self.cfg["gates"]
        v, rows = g["validation"], out["rows"]
        s, e, x = rows["strategy"], rows["equal_weight"], rows["vnindex_with_dividends"]
        cost = s["cost_share_of_gross"]
        checks = {
            "positive_return": s["return"] > 0,
            "sharpe_above_equal_weight": s["sharpe"] > e["sharpe"],
            "sharpe_above_index": s["sharpe"] > x["sharpe"],
            "bootstrap": out["bootstrap_prob_not_better"] <= v["max_bootstrap_prob_not_better"],
            "random": out["random_percentile"] >= v["min_random_percentile"],
            "drawdown": -s["max_drawdown"] <= v["max_drawdown"],
            "costs": cost is not None and cost <= v["max_cost_share_of_gross"],
            "neighbours": near["share_above"] >= v["min_neighbours_above_equal_weight"],
            "weekdays": near["weekdays_above"] >= v["min_weekdays_above_equal_weight"],
        }
        label = "PASSED" if all(checks.values()) else "REJECTED"
        out |= {"label": label, "checks": checks, "around": near}
        self._save("validation", protocol, label, out)
        return out

    def holdout(self) -> dict[str, Any]:
        protocol = self._single_use("holdout")
        done = self.ledger.evaluations(STAGES["validation"])
        if not any(d["config_hash"] == protocol and d["label"] == "PASSED" for d in done):
            raise RuntimeError("the holdout opens only after passing validation")
        a, b = self.window("holdout")
        out, g = self.measure(a, b, random=True), self.cfg["gates"]
        both = self.measure(*self.window("validation", "holdout"), random=False)
        rows = out["rows"]
        s, e, x = rows["strategy"], rows["equal_weight"], rows["vnindex_with_dividends"]
        c = g["combined"]
        checks = {
            "positive_return": s["return"] > 0,
            "sharpe_above_equal_weight": s["sharpe"] > e["sharpe"],
            "sharpe_above_index": s["sharpe"] > x["sharpe"],
            "random": out["random_percentile"] >= g["holdout"]["min_random_percentile"],
            "drawdown": -s["max_drawdown"] <= g["holdout"]["max_drawdown"],
            "combined_bootstrap": both["bootstrap_prob_not_better"]
            <= c["max_bootstrap_prob_not_better"],
            "combined_sharpe": both["probabilistic_sharpe"] >= c["min_probabilistic_sharpe"],
        }
        label = "PAPER_CANDIDATE" if all(checks.values()) else "REJECTED"
        out |= {"label": label, "checks": checks, "combined": both}
        self._save("holdout", protocol, label, out)
        return out

    def _save(self, stage: str, protocol: str, label: str, out: dict[str, Any]) -> None:
        clean = json.loads(json.dumps(out, default=lambda v: v.item()))
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / f"{stage}.json").write_text(json.dumps(clean, indent=2))
        self.ledger.record_evaluation(
            stage=STAGES[stage],
            strategy=self.cfg["name"],
            timeframe="1d",
            symbols=["HOSE"],
            cfg_hash=protocol,
            base_experiment_id=f"vn-leaders-{stage}",
            label=label,
            gate=clean,
            report_path=str(self.out / f"{stage}.json"),
        )


class BlendResearch(LeadersResearch):
    """D-15: designed on 2014 -> mid-2023, then one single run on 2023-07 -> 2026-12."""

    PROTOCOL = "VN_BLEND_PROTOCOL"
    STAGE = "VN_BLEND_FINAL"

    def __init__(self, config: str | Path = "configs/vn_blend.yaml", data_dir="data") -> None:
        super().__init__(config, data_dir)
        self.out = Path("reports/vn_blend")
        self.fundamentals = pd.read_parquet(self.store.root / "fundamentals.parquet")

    def leaders(self, **change: Any) -> BlendSignals:
        return BlendSignals(self.p, *self._rules(change), self.fundamentals)

    def content(self) -> dict[str, Any]:
        h = hashlib.sha256(pd.util.hash_pandas_object(self.fundamentals, index=False).to_numpy())
        return {**super().content(), "fundamentals_hash": h.hexdigest()}

    def freeze(self) -> str:
        if self.ledger.freezes(self.PROTOCOL):
            raise RuntimeError("already frozen")
        name = f"{self.cfg['name']}-{self.cfg['version']}"
        return self.ledger.record_freeze(self.PROTOCOL, name, self.content())

    def final(self) -> dict[str, Any]:
        rows = self.ledger.freezes(self.PROTOCOL)
        blob = json.dumps(self.content(), sort_keys=True, default=str).encode()
        if not rows or rows[-1]["content_hash"] != hashlib.sha256(blob).hexdigest():
            raise RuntimeError("protocol not frozen, or rules/data changed after the freeze")
        protocol = rows[-1]["content_hash"]
        if self.ledger.evaluations(self.STAGE):
            raise RuntimeError("the final test was already used")
        a, b = self.window("holdout")
        out, near = self.measure(a, b, random=True), self.around(a, b)
        g, m = self.cfg["gates"]["final"], out["rows"]
        s, e, x = m["strategy"], m["equal_weight"], m["vnindex_with_dividends"]
        cost, p = s["cost_share_of_gross"], out["bootstrap_prob_not_better_than_index"]
        checks = {
            "positive_return": s["return"] > 0,
            "sharpe_above_index": s["sharpe"] > x["sharpe"],
            "sharpe_above_equal_weight": s["sharpe"] > e["sharpe"],
            "bootstrap_vs_index": p <= g["max_bootstrap_prob_not_better_than_index"],
            "random": out["random_percentile"] >= g["min_random_percentile"],
            "drawdown": -s["max_drawdown"] <= g["max_drawdown"],
            "costs": cost is not None and cost <= g["max_cost_share_of_gross"],
            "neighbours": near["share_above_index"] >= g["min_neighbours_above_index"],
            "weekdays": near["weekdays_above_index"] >= g["min_weekdays_above_index"],
        }
        label = "PAPER_CANDIDATE" if all(checks.values()) else "REJECTED"
        out |= {"label": label, "checks": checks, "around": near}
        self._save("final", protocol, label, out)
        return out
