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


# --- systematic portfolio data (PROGRESS D-12) -------------------------------------------

POOL_FREEZE = "PORTFOLIO_POOL"


def excluded_bases(configs_dir: str | Path) -> list[str]:
    from quant_trading.config import load_yaml

    return list(load_yaml(Path(configs_dir) / "universe.yaml")["excluded_bases"])


def portfolio_pool(ledger, source=None, configs_dir: str | Path = "configs") -> list[str]:
    """The coin pool frozen once in the ledger: active USDT spot pairs minus static exclusions."""
    frozen = ledger.freezes(POOL_FREEZE)
    if frozen:
        import json

        return list(json.loads(frozen[0]["content_json"])["symbols"])
    if source is None:
        raise RuntimeError("portfolio pool not frozen yet and no source to build it")
    from datetime import UTC, datetime

    ex = set(excluded_bases(configs_dir))
    pairs = source.active_usdt_spot()
    symbols = [s for s, b in pairs if b not in ex]
    ledger.record_freeze(
        POOL_FREEZE,
        "d12-pool-v1",
        {
            "source": source.source_id,
            "fetched_at_utc": datetime.now(UTC).isoformat(),
            "active_usdt_spot_pairs": len(pairs),
            "excluded": sorted(s for s, b in pairs if b in ex),
            "symbols": symbols,
        },
    )
    return symbols


def _panel_env(configs_dir: str | Path):
    from quant_trading.config import BacktestConfig
    from quant_trading.data.panel import PanelStore
    from quant_trading.evaluation.ledger import Ledger

    c = Path(configs_dir)
    data_cfg = load_config(c / "data.yaml", DataConfig)
    bt = load_config(c / "backtest.yaml", BacktestConfig)
    f = data_cfg.fetch
    policy = RetryPolicy(f.max_retries, f.backoff_base_seconds, f.backoff_max_seconds)
    return (
        data_cfg,
        PanelStore(data_cfg.data_dir),
        Ledger(Path(bt.reports_dir) / "ledger.sqlite"),
        policy,
    )


def run_sync_panel(configs_dir: str = "configs", *, source=None, out: TextIO = sys.stdout) -> int:
    from quant_trading.data.panel import BinancePanelSource, sync_panel, write_manifest

    data_cfg, store, ledger, policy = _panel_env(configs_dir)
    source = source or BinancePanelSource(policy, data_cfg.fetch.request_timeout_ms)
    pool = portfolio_pool(ledger, source, configs_dir)
    print(f"pool: {len(pool)} symbols (frozen {POOL_FREEZE})", file=out)
    res = sync_panel(
        source, store, pool, data_cfg.history_start_utc, log=lambda m: print(m, file=out)
    )
    added = sum(r["added"] for r in res["synced"])
    conflicts = sum(r["conflicts"] for r in res["synced"])
    print(
        f"synced {len(res['synced'])} symbols: added={added} conflicts={conflicts} "
        f"failed={len(res['failed'])}",
        file=out,
    )
    man = write_manifest(store, [s for s in pool if store.path(s).exists()], data_cfg.quality)
    print(
        f"panel manifest_id={man['manifest_id']} accepted={len(man['accepted_symbols'])} "
        f"rejected={len(man['rejected_symbols'])}",
        file=out,
    )
    for s, reasons in list(man["rejected_symbols"].items())[:30]:
        print(f"   REJECTED {s}: {'; '.join(reasons)}", file=out)
    return 1 if res["failed"] else 0


def run_sync_funding(configs_dir: str = "configs", *, source=None, out: TextIO = sys.stdout) -> int:
    """Funding for every coin that was ever in the widest universe at a weekly rebalance
    (scope from volumes only; never from strategy results)."""
    import pandas as pd

    from quant_trading.config import PortfolioConfig
    from quant_trading.data.funding import (
        FUNDING_HISTORY_START,
        BinanceFundingSource,
        FundingStore,
        perp_for,
        sync_funding,
    )
    from quant_trading.data.universe_pit import (
        base_of,
        build_matrices,
        ever_members,
        rebalance_dates,
        universes,
    )

    data_cfg, store, ledger, policy = _panel_env(configs_dir)
    pcfg = load_config(Path(configs_dir) / "portfolio.yaml", PortfolioConfig)
    accepted = accepted_panel_symbols(store, data_cfg)
    m = build_matrices(store.load(accepted))
    widest = max(pcfg.universe.top_n, key=pcfg.universe.top_n.get)
    mask = universes(m, pcfg.universe, excluded_bases(configs_dir))[widest]
    dates = rebalance_dates(m.index, "weekly")
    dates = dates[dates >= pd.Timestamp(FUNDING_HISTORY_START)]
    scope = sorted(set(ever_members(mask, dates)) | set(pcfg.universe.fixed_u1))
    source = source or BinanceFundingSource(policy, data_cfg.fetch.request_timeout_ms)
    perps = source.perpetuals()
    fstore = FundingStore(data_cfg.data_dir)
    mapped = {s: perp_for(base_of(s), perps) for s in scope}
    print(
        f"funding scope: {len(scope)} coins ever in {widest}; "
        f"{sum(v is not None for v in mapped.values())} have a USDT-M perpetual",
        file=out,
    )
    import json

    fstore.root.mkdir(parents=True, exist_ok=True)
    (fstore.root / "perps.json").write_text(
        json.dumps({s: p for s, p in mapped.items() if p is not None}, indent=1, sort_keys=True)
    )
    failed = 0
    for s, perp in mapped.items():
        if perp is None:
            continue
        try:
            n = sync_funding(source, fstore, perp)
        except DataFetchError as exc:
            failed += 1
            print(f"FAILED {perp}: {exc}", file=out)
            continue
        df = fstore.read(perp)
        print(
            f"OK {s} -> {perp}: added={n} rows={len(df)} "
            f"first={df['funding_time_utc'].min() if len(df) else None}",
            file=out,
        )
    return 1 if failed else 0


def accepted_panel_symbols(store, data_cfg: DataConfig) -> list[str]:
    """Symbols of the latest panel manifest that passed the data-quality gate."""
    import json

    mdir = store.root / "manifests"
    files = sorted(mdir.glob("*.json"), key=lambda p: p.stat().st_mtime) if mdir.exists() else []
    if not files:
        raise RuntimeError("no panel manifest yet; run `quant-trading data sync-panel`")
    return list(json.loads(files[-1].read_text())["accepted_symbols"])
