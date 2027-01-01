"""Paper trading: same features, strategy, decision and risk code as research; simulated fills only.

Design (PROGRESS N-29): every cycle
1. refuses to run if trade-capable credentials are present (paper never needs them);
2. syncs new *closed* candles from public endpoints and validates them;
3. flags stale data (latest closed candle older than ``stale_after_bars`` bar lengths);
4. deterministically replays the shared ``BacktestEngine`` (mode PAPER) from the paper start
   over all stored candles, with positions kept open at the end;
5. persists decisions / order events / equity rows idempotently. Records that already exist must
   be identical, otherwise a DIVERGENCE alert is raised (e.g. revised exchange data).

Because the replay is deterministic and starts from the same frozen config and the same paper
start, a restart restores positions, pending intents, cooldowns and circuit-breaker state exactly
and never duplicates an entry or exit. A signal at close t is persisted at close t; its simulated
fill at the open of t+1 is appended once bar t+1 has closed (all prices were available at the
fill time; nothing fills retroactively at an earlier price).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.engine import BacktestEngine, BacktestResult, EngineConfig
from quant_trading.backtest.portfolio import AccountingError
from quant_trading.config import (
    ConfigError,
    CostsConfig,
    DataConfig,
    MarketsConfig,
    PaperConfig,
    PaperStrategy,
    RiskConfig,
    StrategyConfig,
    check_strategy_against_risk,
    config_hash,
    load_config,
)
from quant_trading.data.exchange_adapter import (
    CcxtAdapter,
    DataFetchError,
    MarketDataAdapter,
    RetryPolicy,
)
from quant_trading.data.ingestion import sync_candles
from quant_trading.data.schema import timeframe_delta
from quant_trading.data.storage import CandleStore, symbol_slug
from quant_trading.data.validation import assess_dataset, validate_candles
from quant_trading.features.feature_pipeline import compute_features
from quant_trading.logging_utils import get_logger, log_event
from quant_trading.paper.store import DivergenceError, PaperStore
from quant_trading.risk.engine import RiskEngine
from quant_trading.strategies import build_strategy

log = get_logger("paper")

CREDENTIAL_PATTERN = re.compile(
    r"(API_?KEY|API_?SECRET|SECRET_?KEY|PASSPHRASE|PRIVATE_?KEY)", re.IGNORECASE
)


class PaperSafetyError(RuntimeError):
    """Paper mode found something that could enable real trading; it refuses to run."""


def find_credentials(env: dict[str, str], dotenv: Path | None = None) -> list[str]:
    names = [k for k, v in env.items() if CREDENTIAL_PATTERN.search(k) and v.strip()]
    if dotenv is not None and dotenv.exists():
        for line in dotenv.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                if CREDENTIAL_PATTERN.search(k) and v.strip():
                    names.append(f".env:{k.strip()}")
    return sorted(set(names))


class PaperRiskEngine(RiskEngine):
    """Risk engine that applies recorded manual circuit-breaker resets during replay."""

    def __init__(self, *args: Any, resets: list[datetime] | None = None, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self._resets = sorted(resets or [])

    def on_bar_close(self, time: datetime, equity: float) -> None:
        while self._resets and self._resets[0] <= time:
            self._resets.pop(0)
            if self.entries_paused:
                self.manual_reset(time, equity)
        super().on_bar_close(time, equity)


@dataclass
class AccountResult:
    account: str
    status: str  # OK | FAILED | SKIPPED
    new_records: dict[str, int] = field(default_factory=dict)
    result: BacktestResult | None = None
    error: str | None = None


@dataclass
class CycleResult:
    status: str
    accounts: list[AccountResult]
    stale: dict[str, bool]
    data_rejected: list[str]
    fetch_failures: list[str]


def account_id(strategy: StrategyConfig, symbols: list[str]) -> str:
    tag = "+".join(symbol_slug(s).split("-")[0] for s in symbols)
    return (
        f"PAPER:{strategy.name}:{strategy.version}:{strategy.timeframe}:{tag}:"
        f"{config_hash(strategy)[:12]}"
    )


def default_adapter(cfg: DataConfig) -> MarketDataAdapter:
    return CcxtAdapter(cfg.exchange, timeout_ms=cfg.fetch.request_timeout_ms)


class PaperTrader:
    def __init__(
        self,
        configs_dir: str | Path = "configs",
        paper_config: str | Path | None = None,
        *,
        adapter_factory: Callable[[DataConfig], MarketDataAdapter] = default_adapter,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        env: dict[str, str] | None = None,
        dotenv: Path | None = Path(".env"),
        sleep: Callable[[float], None] | None = None,
        panel_source_factory: Callable[[], Any] | None = None,
        funding_factory: Callable[[], Any] | None = None,
    ) -> None:
        c = Path(configs_dir)
        self.cfg = load_config(paper_config or c / "paper.yaml", PaperConfig)
        creds = find_credentials(dict(os.environ) if env is None else env, dotenv)
        if creds:
            raise PaperSafetyError(
                "paper mode refuses to run while trade-capable credentials are configured: "
                + ", ".join(creds)
            )
        if not self.cfg.strategies:
            raise PaperSafetyError("no frozen candidate strategies configured in paper.yaml")
        self.data_cfg = load_config(c / "data.yaml", DataConfig)
        self.costs_cfg = load_config(c / "costs.yaml", CostsConfig)
        self.risk_cfg = load_config(c / "risk.yaml", RiskConfig)
        self.markets = load_config(c / "markets.yaml", MarketsConfig)
        self.store = CandleStore(self.data_cfg.data_dir)
        self.db = PaperStore(Path(self.cfg.state_dir) / "paper.sqlite")
        self.adapter_factory = adapter_factory
        self.clock = clock
        self.sleep = sleep
        self.strategies: list[tuple[PaperStrategy, StrategyConfig]] = []
        self._feature_cache: dict[tuple[str, str], tuple[Any, pd.DataFrame]] = {}
        seen: set[str] = set()
        for ps in self.cfg.strategies:
            sc = load_config(ps.strategy_path, StrategyConfig)
            check_strategy_against_risk(sc, self.risk_cfg)
            bad = [s for s in ps.symbols if s not in sc.symbols or s not in self.markets.markets]
            if bad:
                raise ConfigError(
                    f"{ps.strategy_path}: {bad} not eligible for the strategy or missing from "
                    "markets.yaml"
                )
            acct = account_id(sc, list(ps.symbols))
            if acct in seen:
                raise ConfigError(f"duplicate paper account {acct}")
            seen.add(acct)
            self.strategies.append((ps, sc))
        self.portfolios = self._portfolios(c, panel_source_factory, funding_factory, seen)

    def _portfolios(self, c: Path, panel_factory, funding_factory, seen: set[str]) -> list:
        from quant_trading.data.commands import excluded_bases
        from quant_trading.data.funding import BinanceFundingSource
        from quant_trading.paper.portfolio import PortfolioPaper

        f = self.data_cfg.fetch
        policy = RetryPolicy(f.max_retries, f.backoff_base_seconds, f.backoff_max_seconds)
        out = []
        for pp in self.cfg.portfolios:
            port = PortfolioPaper(
                pp,
                configs_dir=c,
                data_dir=self.data_cfg.data_dir,
                db=self.db,
                excluded=excluded_bases(c),
                policy=policy,
                quality=self.data_cfg.quality,
                clock=self.clock,
                source_factory=panel_factory,
                funding_factory=funding_factory or (lambda: BinanceFundingSource(policy)),
            )
            if port.account in seen:
                raise ConfigError(f"duplicate paper account {port.account}")
            seen.add(port.account)
            out.append(port)
        return out

    # ------------------------------------------------------------------------------------

    def _pairs(self) -> list[tuple[str, str]]:
        """Decision timeframes plus any higher-timeframe context a strategy reads (C: 4h)."""
        pairs = set()
        for ps, sc in self.strategies:
            htf = getattr(sc.parameters, "htf_timeframe", None)
            for s in ps.symbols:
                pairs.add((s, sc.timeframe))
                if htf is not None:
                    pairs.add((s, htf))
        return sorted(pairs)

    def _features(self, symbol: str, sc: StrategyConfig, candles: dict, segments: dict):
        """Features are recomputed only when the stored candles changed (the loop re-checks
        every few minutes, usually without a new candle)."""
        htf = getattr(sc.parameters, "htf_timeframe", None)
        parts = [(symbol, sc.timeframe)] + ([(symbol, htf)] if htf else [])
        key = (
            symbol,
            config_hash(sc),
            tuple(
                (len(candles[k]), candles[k]["open_time_utc"].max(), tuple(segments[k]))
                for k in parts
            ),
        )
        hit = self._feature_cache.get((symbol, config_hash(sc)))
        if hit is not None and hit[0] == key:
            return hit[1]
        df = compute_features(
            candles[(symbol, sc.timeframe)],
            sc,
            segments[(symbol, sc.timeframe)],
            htf_candles=candles[(symbol, htf)] if htf else None,
            htf_segments=segments[(symbol, htf)] if htf else None,
        )
        self._feature_cache[(symbol, config_hash(sc))] = (key, df)
        return df

    def _alert_once(self, key: str, severity: str, code: str, msg: str, account: str | None = None):
        if self.db.get_meta(f"alerted:{key}") is None:
            self.db.alert(severity, code, msg, account)
            self.db.set_meta(f"alerted:{key}", self.clock().isoformat())
            log_event(
                log,
                logging.WARNING if severity != "CRITICAL" else logging.ERROR,
                msg,
                mode="PAPER",
                reason_code=code,
            )

    def sync_data(self) -> list[str]:
        failures = []
        try:
            adapter = self.adapter_factory(self.data_cfg)
        except Exception as exc:  # adapter construction failure is a data failure
            self.db.alert("ERROR", "DATA_NOT_READY", f"market data adapter unavailable: {exc}")
            return [f"*: {exc}"]
        policy = RetryPolicy(
            self.data_cfg.fetch.max_retries,
            self.data_cfg.fetch.backoff_base_seconds,
            self.data_cfg.fetch.backoff_max_seconds,
        )
        for symbol, tf in self._pairs():
            try:
                kw = {"sleep": self.sleep} if self.sleep else {}
                sync_candles(
                    adapter,
                    self.store,
                    symbol=symbol,
                    timeframe=tf,
                    history_start=self.data_cfg.history_start_utc,
                    page_limit=self.data_cfg.fetch.page_limit,
                    policy=policy,
                    ingest_log=Path(self.data_cfg.data_dir) / "ingest_log.jsonl",
                    now=self.clock,
                    **kw,
                )
            except DataFetchError as exc:
                failures.append(f"{symbol} {tf}: {exc}")
                self.db.alert("ERROR", "DATA_NOT_READY", f"fetch failed {symbol} {tf}: {exc}")
        return failures

    def _paper_start(
        self, account: str, frames: dict[str, pd.DataFrame], ps: PaperStrategy | None = None
    ) -> pd.Timestamp:
        if ps is not None and ps.paper_start_utc is not None:
            return pd.Timestamp(ps.paper_start_utc)
        if self.cfg.paper_start_utc is not None:
            return pd.Timestamp(self.cfg.paper_start_utc)
        stored = self.db.get_meta(f"paper_start:{account}")
        if stored:
            return pd.Timestamp(stored)
        start = min(f["close_time_utc"].max() for f in frames.values())
        self.db.set_meta(f"paper_start:{account}", start.isoformat())
        return start

    def cycle(self, *, fetch: bool = True) -> CycleResult:
        cycle_id = self.db.start_cycle()
        fetch_failures = self.sync_data() if fetch else []
        now = self.clock()
        candles: dict[tuple[str, str], pd.DataFrame] = {}
        segments: dict[tuple[str, str], list] = {}
        stale: dict[str, bool] = {}
        rejected: list[str] = []
        for symbol, tf in self._pairs():
            df = self.store.read(self.data_cfg.exchange, symbol, tf)
            key = f"{symbol} {tf}"
            if df.empty:
                rejected.append(key)
                self.db.alert("CRITICAL", "DATA_NOT_READY", f"no stored candles for {key}")
                continue
            report = validate_candles(
                df, tf, suspicious_range_fraction=(self.data_cfg.quality.suspicious_range_fraction)
            )
            assessment = assess_dataset(report, self.data_cfg.quality)
            if not report.structurally_valid:
                rejected.append(key)
                self.db.alert(
                    "CRITICAL", "DATA_NOT_READY", f"{key} failed validation: {report.errors}"
                )
                continue
            last_close = df["close_time_utc"].max()
            age = pd.Timestamp(now) - last_close
            stale[key] = age > self.cfg.stale_after_bars * timeframe_delta(tf)
            if stale[key]:
                self._alert_once(
                    f"stale:{key}:{last_close.isoformat()}",
                    "WARNING",
                    "STALE_MARKET_DATA",
                    f"{key} latest closed candle {last_close.isoformat()} is "
                    f"{age} old; no new decisions possible",
                )
            candles[(symbol, tf)] = df
            segments[(symbol, tf)] = [(s.first_open, s.last_open) for s in assessment.segments]
        results = []
        for ps, sc in self.strategies:
            results.append(self._run_account(ps, sc, candles, segments, rejected))
        for port in self.portfolios:
            try:
                r = port.cycle(fetch=fetch)
            except Exception as exc:  # one account failing never stops the others
                self.db.alert("ERROR", "CYCLE_FAILED", f"{port.account}: {exc!r}", port.account)
                r = {"status": "FAILED", "error": repr(exc)}
            results.append(
                AccountResult(port.account, r["status"], r.get("new", {}), error=r.get("error"))
            )
        status = "OK" if all(r.status == "OK" for r in results) else "DEGRADED"
        self.db.finish_cycle(
            cycle_id,
            status,
            {
                "accounts": {
                    r.account: {"status": r.status, "new": r.new_records, "error": r.error}
                    for r in results
                },
                "stale": stale,
                "rejected": rejected,
                "fetch_failures": fetch_failures,
            },
        )
        return CycleResult(status, results, stale, rejected, fetch_failures)

    def _run_account(
        self,
        ps: PaperStrategy,
        sc: StrategyConfig,
        candles: dict,
        segments: dict,
        rejected: list[str],
    ) -> AccountResult:
        account = account_id(sc, list(ps.symbols))
        htf = getattr(sc.parameters, "htf_timeframe", None)
        needed = [(s, tf) for s in ps.symbols for tf in (sc.timeframe, htf) if tf is not None]
        missing = [f"{s} {tf}" for s, tf in needed if (s, tf) not in candles]
        if missing:
            self.db.alert(
                "CRITICAL",
                "DATA_NOT_READY",
                f"{account} skipped: data unavailable/invalid for {missing}",
                account,
            )
            return AccountResult(account, "SKIPPED", error=f"data unavailable: {missing}")
        frames = {s: self._features(s, sc, candles, segments) for s in ps.symbols}
        start = self._paper_start(account, frames, ps)
        meta = self.db.ensure_account(
            account,
            ps.strategy_path,
            list(ps.symbols),
            config_hash(sc),
            start.isoformat(),
            self.cfg.initial_equity_usdt,
        )
        if pd.Timestamp(meta["paper_start_utc"]) != start:
            # replaying from another start would silently disagree with the stored records
            msg = (
                f"{account} paper start changed from {meta['paper_start_utc']} to "
                f"{start.isoformat()}; use a new account instead of moving an existing one"
            )
            self._alert_once(
                f"start:{account}:{start.isoformat()}",
                "CRITICAL",
                "PAPER_START_CHANGED",
                msg,
                account,
            )
            return AccountResult(account, "FAILED", error=msg)
        for s in ps.symbols:
            f = frames[s]
            self.db.record_bars_received(
                s,
                sc.timeframe,
                [t.isoformat() for t in f.loc[f["close_time_utc"] > start, "open_time_utc"]],
            )
        costs = CostModel.from_config(self.costs_cfg)
        resets = [pd.Timestamp(t).to_pydatetime() for t in self.db.manual_resets(account)]
        risk = PaperRiskEngine(
            self.risk_cfg,
            costs,
            {s: self.markets.markets[s] for s in ps.symbols},
            self.cfg.initial_equity_usdt,
            resets=resets,
        )
        engine = BacktestEngine(
            build_strategy(sc),
            risk,
            costs,
            EngineConfig(
                account,
                self.cfg.initial_equity_usdt,
                mode="PAPER",
                start=start,
                close_out_at_end=False,
            ),
        )
        try:
            result = engine.run(frames)
        except AccountingError as exc:
            self._alert_once(
                f"acct:{account}:{exc}",
                "CRITICAL",
                "ACCOUNTING_RECONCILIATION_FAILED",
                str(exc),
                account,
            )
            return AccountResult(account, "FAILED", error=str(exc))
        try:
            new = self.db.persist_cycle(
                account,
                [d.to_record() for d in result.decisions],
                [o.model_dump(mode="json") for o in result.orders],
                [
                    {**r, "close_time_utc": pd.Timestamp(r["close_time_utc"]).isoformat()}
                    for r in result.equity_curve.to_dict("records")
                ],
            )
        except DivergenceError as exc:
            self._alert_once(
                f"div:{account}:{exc}",
                "CRITICAL",
                "DIVERGENCE",
                f"replay diverged from persisted state: {exc}",
                account,
            )
            return AccountResult(account, "FAILED", error=str(exc), result=result)
        for inv in result.invalidations:
            self._alert_once(
                f"gap:{account}:{inv['expected_open']}",
                "WARNING",
                "EXIT_DELAYED_DATA_GAP",
                f"{inv['symbol']} exit expected at {inv['expected_open']} filled "
                f"at {inv['filled_open']} after a data gap",
                account,
            )
        for ev in risk.breaker_events:
            self._alert_once(
                f"breaker:{account}:{ev['time']}:{ev['type']}",
                "CRITICAL",
                ev["type"],
                f"circuit breaker: {ev}",
                account,
            )
        return AccountResult(account, "OK", new, result)

    def run_forever(self, max_cycles: int | None = None) -> None:
        import time

        n = 0
        while max_cycles is None or n < max_cycles:
            res = self.cycle()
            log_event(
                log,
                logging.INFO,
                "paper cycle",
                mode="PAPER",
                status=res.status,
                new={a.account: a.new_records for a in res.accounts},
            )
            n += 1
            if max_cycles is None or n < max_cycles:
                time.sleep(self.cfg.poll_interval_seconds)
