"""Implementations of ``quant-trading data sync`` and ``quant-trading data validate``."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from quant_trading.config import DataConfig, load_config
from quant_trading.data.exchange_adapter import (
    CcxtAdapter,
    DataFetchError,
    MarketDataAdapter,
    RetryPolicy,
    jittered,
)
from quant_trading.data.ingestion import sync_candles
from quant_trading.data.manifest import create_manifest
from quant_trading.data.storage import CandleStore

AdapterFactory = Callable[[DataConfig], MarketDataAdapter]


def default_adapter(cfg: DataConfig) -> MarketDataAdapter:
    return CcxtAdapter(cfg.exchange, timeout_ms=cfg.fetch.request_timeout_ms)


def _selected(cfg: DataConfig, symbols: list[str] | None, timeframes: list[str] | None):
    syms = symbols or list(cfg.symbols)
    tfs = timeframes or list(cfg.timeframes)
    unknown = [s for s in syms if s not in cfg.symbols] + [
        t for t in tfs if t not in cfg.timeframes
    ]
    if unknown:
        raise ValueError(f"not configured in data config: {unknown}")
    return [(s, t) for s in syms for t in tfs]


def run_sync(
    config_path: str,
    symbols: list[str] | None = None,
    timeframes: list[str] | None = None,
    *,
    adapter_factory: AdapterFactory = default_adapter,
    out: TextIO = sys.stdout,
    sleep: Callable[[float], None] | None = None,
) -> int:
    cfg = load_config(config_path, DataConfig)
    adapter = adapter_factory(cfg)
    store = CandleStore(cfg.data_dir)
    policy = RetryPolicy(
        cfg.fetch.max_retries, cfg.fetch.backoff_base_seconds, cfg.fetch.backoff_max_seconds
    )
    failures = 0
    for symbol, tf in _selected(cfg, symbols, timeframes):
        try:
            r = sync_candles(
                adapter,
                store,
                symbol=symbol,
                timeframe=tf,
                history_start=cfg.history_start_utc,
                page_limit=cfg.fetch.page_limit,
                policy=policy,
                ingest_log=Path(cfg.data_dir) / "ingest_log.jsonl",
                sleep=sleep or jittered(),
            )
        except DataFetchError as exc:
            failures += 1
            print(f"FAILED {symbol} {tf}: {exc}", file=out)
            continue
        last = store.last_open_time(adapter.exchange_id, symbol, tf)
        print(
            f"OK {symbol} {tf}: added={r.added} identical_dupes={r.duplicates_identical} "
            f"conflicts={r.conflicts} forming_candle_skipped={r.rejected_non_final} "
            f"last_stored_open={last.isoformat() if last is not None else None}",
            file=out,
        )
    return 1 if failures else 0


def run_validate(config_path: str, *, out: TextIO = sys.stdout) -> int:
    cfg = load_config(config_path, DataConfig)
    store = CandleStore(cfg.data_dir)
    keys = [(cfg.exchange, s, t) for s, t in _selected(cfg, None, None)]
    manifest = create_manifest(store, cfg.data_dir, keys, cfg.quality)
    for e in manifest["entries"]:
        q, a = e["quality"], e["assessment"]
        print(
            f"{a['status']} {e['symbol']} {e['timeframe']}: rows={e['rows']} "
            f"range={e['first_open_utc']}..{e['last_open_utc']} "
            f"missing={q['missing_bars']} ({q['missing_fraction']:.4%}) gaps={len(q['gaps'])} "
            f"segments={len(a['segments'])} warnings={q['warnings']} errors={q['errors']}",
            file=out,
        )
        for reason in a["reasons"]:
            print(f"   reason: {reason}", file=out)
    print(
        f"manifest_id={manifest['manifest_id']} accepted={manifest['accepted']} "
        f"file={Path(cfg.data_dir) / 'manifests' / (manifest['manifest_id'] + '.json')}",
        file=out,
    )
    return 0 if manifest["accepted"] else 1


def run_rank_universe(
    config_path: str,
    configs_dir: str = "configs",
    *,
    freeze: bool = False,
    source=None,
    out: TextIO = sys.stdout,
) -> int:
    """Rank coins by the predeclared D-08 rule; ``freeze`` records the selection once."""
    import csv
    from datetime import UTC, datetime

    from quant_trading.config import BacktestConfig, UniverseConfig
    from quant_trading.data.universe import BinanceUniverseSource, select_universe
    from quant_trading.evaluation.ledger import Ledger

    cfg = load_config(config_path, UniverseConfig)
    data_cfg = load_config(Path(configs_dir) / "data.yaml", DataConfig)
    bt = load_config(Path(configs_dir) / "backtest.yaml", BacktestConfig)
    ledger = Ledger(Path(bt.reports_dir) / "ledger.sqlite")
    if freeze and ledger.freezes("SYMBOL_UNIVERSE"):
        print("SYMBOL_UNIVERSE is already frozen; the selection is single-use", file=out)
        return 1
    if source is None:
        f = data_cfg.fetch
        source = BinanceUniverseSource(
            RetryPolicy(f.max_retries, f.backoff_base_seconds, f.backoff_max_seconds),
            f.request_timeout_ms,
        )
    pairs = source.active_symbols(cfg.quote)
    stats = [source.stats(sym, base, cfg) for sym, base in pairs]
    result = select_universe(stats, cfg)
    fetched_at = datetime.now(UTC).isoformat()
    out_dir = Path(bt.reports_dir) / "universe"
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "ranking.csv"
    with csv_path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(result["ranking"][0]))
        w.writeheader()
        w.writerows(result["ranking"])
    print(f"{len(pairs)} active {cfg.quote} spot pairs ranked ({source.source})", file=out)
    for r in result["ranking"][:40]:
        mark = "SELECTED" if r["selected"] else (r["excluded"] or "eligible, below top_n")
        print(
            f"{r['volume_rank']:>4} {r['symbol']:<12} {r['quote_volume_usdt'] / 1e9:9.2f}B "
            f"listed={(r['first_open_utc'] or '-')[:10]}  {mark}",
            file=out,
        )
    print(f"selected: {', '.join(result['selected'])}", file=out)
    print(f"ranking={csv_path}", file=out)
    if freeze:
        h = ledger.record_freeze(
            "SYMBOL_UNIVERSE",
            "d08-v1",
            {
                "rule": cfg.model_dump(mode="json"),
                "source": source.source,
                "fetched_at_utc": fetched_at,
                "selected": result["selected"],
                "ranking": result["ranking"],
            },
        )
        print(f"frozen SYMBOL_UNIVERSE {h}", file=out)
    return 0
