"""Paper account of the daily portfolio (PROGRESS D-12, P19.1). Simulated fills only.

Every cycle (only once a new daily candle has closed):
1. sync the daily candles of the frozen coin pool (public endpoints), starting
   ``history_days`` before the paper start; funding too when the overlay is on;
2. rebuild the point-in-time universe and signals from those candles;
3. deterministically replay ``backtest/rebalance.py`` from the account's own paper start;
4. persist rebalance decisions, fills and equity idempotently. A replay that disagrees with a
   stored record is a DIVERGENCE (alert), never a silent overwrite.

A rebalance decided at Monday 00:00 UTC is persisted at once; its fills at the next open are
recorded once that day has closed (all prices were known at the fill time).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from quant_trading.backtest.costs import LiquidityCostModel
from quant_trading.backtest.rebalance import RebalanceResult, RebalanceSettings, run_rebalance
from quant_trading.config import PaperPortfolio, PortfolioConfig, config_hash, load_config
from quant_trading.data.exchange_adapter import DataFetchError, RetryPolicy
from quant_trading.data.funding import FundingStore, perp_for, sync_funding
from quant_trading.data.panel import BinancePanelSource, PanelStore, panel_quality, sync_panel
from quant_trading.data.universe_pit import (
    adv30,
    base_of,
    build_matrices,
    rebalance_dates,
    universes,
    utc,
)
from quant_trading.logging_utils import get_logger, log_event
from quant_trading.paper.store import DivergenceError, PaperStore, difference, now_iso
from quant_trading.strategies.portfolio import (
    PortfolioSignalModel,
    SignalInputs,
    funding_hot_matrix,
)

log = get_logger("paper.portfolio")

PORTFOLIO_SCHEMA = """
CREATE TABLE IF NOT EXISTS portfolio_rebalances (
    account TEXT NOT NULL, rebalance_close_utc TEXT NOT NULL, record_json TEXT NOT NULL,
    persisted_at_utc TEXT NOT NULL, PRIMARY KEY (account, rebalance_close_utc)
);
CREATE TABLE IF NOT EXISTS portfolio_orders (
    order_id TEXT PRIMARY KEY, account TEXT NOT NULL, time_utc TEXT NOT NULL,
    symbol TEXT NOT NULL, side TEXT NOT NULL, record_json TEXT NOT NULL,
    persisted_at_utc TEXT NOT NULL
);
"""
SCHEMA_VERSION = "2"  # 1 = event-engine accounts only; 2 adds the portfolio tables


def migrate(db: PaperStore) -> None:
    """Additive migration: existing tables and rows are untouched."""
    with db.tx() as c:
        c.executescript(PORTFOLIO_SCHEMA)
    if db.get_meta("schema_version") != SCHEMA_VERSION:
        db.set_meta("schema_version", SCHEMA_VERSION)


def portfolio_account_id(cfg: PortfolioConfig, pp: PaperPortfolio) -> str:
    sig = cfg.signals.model_copy(update={"funding_overlay": pp.funding_overlay})
    h = config_hash(
        {
            "signals": sig.model_dump(mode="json"),
            "universe": cfg.universe.model_dump(mode="json"),
            "constraints": cfg.constraints.model_dump(mode="json"),
            "costs": cfg.costs.model_dump(mode="json"),
            "gate_universe": pp.universe,
            "pool": sorted(pp.symbols),
        }
    )
    tag = pp.universe + ("+S3" if pp.funding_overlay else "")
    return f"PAPER:{cfg.name}:{cfg.version}:1d:{tag}:{h[:12]}"


@dataclass
class Replay:
    result: RebalanceResult
    model: PortfolioSignalModel
    matrices: Any
    universe: pd.DataFrame
    benchmark_equal_weight: pd.Series
    data_rejected: list[str]


class PortfolioPaper:
    def __init__(
        self,
        pp: PaperPortfolio,
        *,
        configs_dir: Path,
        data_dir: str,
        db: PaperStore,
        excluded: list[str],
        policy: RetryPolicy,
        quality,
        clock: Callable[[], datetime],
        source_factory: Callable[[], Any] | None = None,
        funding_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.pp = pp
        self.cfg = load_config(pp.config_path, PortfolioConfig)
        self.signals = self.cfg.signals.model_copy(update={"funding_overlay": pp.funding_overlay})
        self.account = portfolio_account_id(self.cfg, pp)
        self.store = PanelStore(data_dir)
        self.funding = FundingStore(data_dir)
        self.db = db
        self.excluded = excluded
        self.policy = policy
        self.quality = quality
        self.clock = clock
        self.source_factory = source_factory or (lambda: BinancePanelSource(policy))
        self.funding_factory = funding_factory
        self.start = utc(pp.paper_start_utc)
        self._cache: tuple[Any, Replay] | None = None
        migrate(db)

    # --- data ------------------------------------------------------------------------------

    def history_start(self) -> datetime:
        return (self.start - pd.Timedelta(days=self.pp.history_days)).to_pydatetime()

    def sync(self) -> list[str]:
        try:
            src = self.source_factory()
            res = sync_panel(
                src,
                self.store,
                list(self.pp.symbols),
                self.history_start(),
                log=lambda m: None,
                only_if_due=True,
                now=self.clock,
            )
        except DataFetchError as exc:
            return [f"panel: {exc}"]
        failures = [f"{s}: {e}" for s, e in res["failed"].items()]
        if self.pp.funding_overlay and self.funding_factory is not None:
            failures += self._sync_funding()
        return failures

    def _sync_funding(self) -> list[str]:
        try:
            src = self.funding_factory()
            perps = src.perpetuals()
        except DataFetchError as exc:
            return [f"funding: {exc}"]
        out = []
        start = self.history_start()
        for s in self.pp.symbols:
            perp = perp_for(base_of(s), perps)
            if perp is None:
                continue
            try:
                sync_funding(src, self.funding, perp, start=start)
            except DataFetchError as exc:
                out.append(f"{perp}: {exc}")
        return out

    def _funding_hot(self, m) -> pd.DataFrame | None:
        if not self.pp.funding_overlay:
            return None
        files = {s: self.funding.path(f"{base_of(s)}USDT") for s in m.symbols}
        files.update(
            {
                s: self.funding.path(f"1000{base_of(s)}USDT")
                for s in m.symbols
                if not files[s].exists()
            }
        )
        data = {s: pd.read_parquet(p) for s, p in files.items() if p.exists()}
        sg = self.signals
        return funding_hot_matrix(
            data,
            m.index,
            sg.funding_window_days,
            sg.funding_lookback_days,
            sg.funding_quantile,
            sg.funding_min_history_days,
        )

    # --- replay ----------------------------------------------------------------------------

    def replay(self) -> Replay | None:
        panel, rejected = {}, []
        for s in self.pp.symbols:
            df = self.store.read(s)
            if df.empty:
                continue
            q = panel_quality(df, s, self.quality)
            structural = [r for r in q["reasons"] if "missing bar fraction" not in r]
            if structural:
                rejected.append(s)
                continue
            panel[s] = df
        if not panel:
            return None
        key = tuple((s, len(df), df["close_time_utc"].max()) for s, df in sorted(panel.items()))
        if self._cache is not None and self._cache[0] == key:
            return self._cache[1]
        m = build_matrices(panel)
        u = universes(m, self.cfg.universe, self.excluded)[self.pp.universe]
        model = PortfolioSignalModel(
            self.signals, SignalInputs(m, u, self._funding_hot(m)), self.cfg.constraints
        )
        k = self.cfg.constraints
        settings = RebalanceSettings(
            k.initial_equity_usdt,
            k.max_weight_per_coin,
            k.max_gross,
            k.rebalance_buffer,
            k.min_order_usdt,
            k.breaker_drawdown,
        )
        costs = LiquidityCostModel.from_config(self.cfg.costs)
        adv = adv30(m, self.cfg.universe.adv_window_days)
        dates = rebalance_dates(m.index, self.signals.rebalance)
        end = m.index[-1]
        res = run_rebalance(
            m, adv, lambda t: model.target(t, "P"), dates, self.start, end, settings, costs
        )
        from quant_trading.evaluation.portfolio_benchmarks import equal_weight_fn

        bench_settings = RebalanceSettings(
            k.initial_equity_usdt, 1.0, 1.0, k.rebalance_buffer, k.min_order_usdt, None
        )
        ew = run_rebalance(
            m, adv, equal_weight_fn(u), dates, self.start, end, bench_settings, costs
        )
        ew_curve = (
            ew.equity_curve.set_index("close_time_utc")["equity"]
            if len(ew.equity_curve)
            else pd.Series(dtype=float)
        )
        rep = Replay(res, model, m, u, ew_curve, rejected)
        self._cache = (key, rep)
        return rep

    def cycle(self, *, fetch: bool = True) -> dict[str, Any]:
        failures = self.sync() if fetch else []
        for f in failures:
            self.db.alert("ERROR", "DATA_NOT_READY", f"portfolio fetch failed {f}", self.account)
        rep = self.replay()
        meta = self.db.ensure_account(
            self.account,
            self.pp.config_path,
            ["PORTFOLIO"],
            config_hash(self.signals),
            self.start.isoformat(),
            self.cfg.constraints.initial_equity_usdt,
        )
        if pd.Timestamp(meta["paper_start_utc"]) != self.start:
            msg = (
                f"{self.account} paper start changed from {meta['paper_start_utc']} to "
                f"{self.start.isoformat()}; use a new account instead"
            )
            self.db.alert("CRITICAL", "PAPER_START_CHANGED", msg, self.account)
            return {"status": "FAILED", "error": msg}
        if rep is None:
            self.db.alert(
                "CRITICAL", "DATA_NOT_READY", "no daily candles for the portfolio", self.account
            )
            return {"status": "SKIPPED", "error": "no data"}
        for s in rep.data_rejected:
            key = f"alerted:panel:{self.account}:{s}"
            if self.db.get_meta(key) is None:
                self.db.alert(
                    "CRITICAL",
                    "DATA_NOT_READY",
                    f"{s} daily candles failed validation; left out of the universe",
                    self.account,
                )
                self.db.set_meta(key, now_iso())
        try:
            new = self.persist(rep.result)
        except DivergenceError as exc:
            key = f"alerted:div:{self.account}:{exc}"
            if self.db.get_meta(key) is None:
                self.db.alert("CRITICAL", "DIVERGENCE", f"replay diverged: {exc}", self.account)
                self.db.set_meta(key, now_iso())
            return {"status": "FAILED", "error": str(exc)}
        for ev in rep.result.breaker_events:
            key = f"alerted:breaker:{self.account}:{ev['time']}"
            if self.db.get_meta(key) is None:
                code = "BREAKER_RESUMED" if ev.get("resumed") else "DRAWDOWN_CIRCUIT_BREAKER"
                self.db.alert("WARNING", code, f"portfolio breaker: {ev}", self.account)
                self.db.set_meta(key, now_iso())
        log_event(log, logging.INFO, "portfolio cycle", mode="PAPER", new=new)
        return {"status": "OK", "new": new, "fetch_failures": failures}

    # --- persistence -------------------------------------------------------------------------

    def persist(self, res: RebalanceResult) -> dict[str, int]:
        new = {"rebalances": 0, "orders": 0, "equity": 0}
        ts = now_iso()
        w = res.weights
        with self.db.tx() as c:
            if len(w):
                for t, grp in w.groupby("rebalance_close_utc", sort=True):
                    rec = json.dumps(
                        _clean(grp.drop(columns=["rebalance_close_utc"]).to_dict("records")),
                        sort_keys=True,
                    )
                    new["rebalances"] += _checked(
                        c,
                        "portfolio_rebalances",
                        "account=? AND rebalance_close_utc=?",
                        (self.account, pd.Timestamp(t).isoformat()),
                        rec,
                        (self.account, pd.Timestamp(t).isoformat(), rec, ts),
                    )
            for o in res.orders.to_dict("records") if len(res.orders) else []:
                t = pd.Timestamp(o["time_utc"]).isoformat()
                oid = f"{self.account}:{t}:{o['symbol']}:{o['side']}"
                rec = json.dumps(_clean([o])[0], sort_keys=True)
                new["orders"] += _checked(
                    c,
                    "portfolio_orders",
                    "order_id=?",
                    (oid,),
                    rec,
                    (oid, self.account, t, o["symbol"], o["side"], rec, ts),
                )
            for e in res.equity_curve.to_dict("records"):
                cur = c.execute(
                    "INSERT OR IGNORE INTO equity VALUES (?,?,?,?,?,?,?)",
                    (
                        self.account,
                        pd.Timestamp(e["close_time_utc"]).isoformat(),
                        e["equity"],
                        e["cash"],
                        e["gross_exposure"],
                        e["open_positions"],
                        int(e["entries_paused"]),
                    ),
                )
                new["equity"] += cur.rowcount
        return new


def _checked(c, table: str, where: str, key: tuple, rec: str, row: tuple) -> int:
    old = c.execute(f"SELECT record_json FROM {table} WHERE {where}", key).fetchone()
    if old is not None:
        diff = difference(json.loads(old[0]), json.loads(rec))
        if diff is not None:
            raise DivergenceError(f"{table} {key} differs from the persisted record: {diff}")
        return 0
    marks = ",".join("?" * len(row))
    c.execute(f"INSERT INTO {table} VALUES ({marks})", row)
    return 1


def _clean(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        d = {}
        for k, v in r.items():
            if isinstance(v, pd.Timestamp):
                v = v.isoformat()
            elif isinstance(v, float) and v != v:
                v = None
            elif hasattr(v, "item"):
                v = v.item()
            d[k] = v
        out.append(d)
    return out


def now_utc() -> datetime:
    return datetime.now(UTC)
