"""Incremental candle ingestion with an append-only ingest log.

Each sync fetches only candles after the last stored one (or from ``history_start``), stores
final candles, and appends one JSON line to ``<data_dir>/ingest_log.jsonl`` recording the
requested/returned ranges, counts, and any failure. A failed sync is logged and re-raised.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from quant_trading.data.exchange_adapter import MarketDataAdapter, RetryPolicy, fetch_range
from quant_trading.data.schema import candles_from_ohlcv, timeframe_ms
from quant_trading.data.storage import CandleStore
from quant_trading.logging_utils import get_logger, log_event

log = get_logger("data.ingestion")


def _iso(ms: int | None) -> str | None:
    return None if ms is None else pd.Timestamp(ms, unit="ms", tz="UTC").isoformat()


@dataclass(frozen=True)
class SyncResult:
    exchange: str
    symbol: str
    timeframe: str
    status: str  # OK | FAILED
    requested_start: str | None
    requested_end: str | None
    returned_first: str | None
    returned_last: str | None
    rows_returned: int
    added: int
    duplicates_identical: int
    conflicts: int
    rejected_non_final: int
    started_at: str
    finished_at: str
    source_id: str
    error: str | None = None


def append_ingest_log(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")


def sync_candles(
    adapter: MarketDataAdapter,
    store: CandleStore,
    *,
    symbol: str,
    timeframe: str,
    history_start: datetime,
    page_limit: int,
    policy: RetryPolicy,
    ingest_log: Path,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> SyncResult:
    tf_ms = timeframe_ms(timeframe)
    exchange = adapter.exchange_id
    started = now()
    start_ms: int | None = None
    end_ms: int | None = None
    try:
        last = store.last_open_time(exchange, symbol, timeframe)
        if last is None:
            hs = int(pd.Timestamp(history_start).value // 1_000_000)
            start_ms = hs - (hs % tf_ms) + (tf_ms if hs % tf_ms else 0)  # first boundary >= start
        else:
            start_ms = int(last.value // 1_000_000) + tf_ms
        server_ms = adapter.server_time_ms()
        end_ms = server_ms + 1  # include the forming candle so it is seen (and rejected) explicitly

        def _on_retry(attempt: int, delay: float, exc: Exception) -> None:
            log_event(
                log,
                logging.WARNING,
                "transient fetch failure, retrying",
                symbol=symbol,
                timeframe=timeframe,
                attempt=attempt,
                delay_s=delay,
                error=str(exc),
            )

        rows = fetch_range(
            adapter,
            symbol,
            timeframe,
            start_ms,
            end_ms,
            page_limit=page_limit,
            policy=policy,
            sleep=sleep,
            on_retry=_on_retry,
        )
        df = candles_from_ohlcv(
            rows,
            exchange=exchange,
            symbol=symbol,
            timeframe=timeframe,
            server_time_ms=server_ms,
            source_id=adapter.source_id,
            ingested_at=started,
        )
        upsert = store.upsert(df)
        opens = [int(r[0]) for r in rows]
        result = SyncResult(
            exchange=exchange,
            symbol=symbol,
            timeframe=timeframe,
            status="OK",
            requested_start=_iso(start_ms),
            requested_end=_iso(end_ms),
            returned_first=_iso(min(opens)) if opens else None,
            returned_last=_iso(max(opens)) if opens else None,
            rows_returned=len(rows),
            added=upsert.added,
            duplicates_identical=upsert.duplicates_identical,
            conflicts=upsert.conflicts,
            rejected_non_final=upsert.rejected_non_final,
            started_at=started.isoformat(),
            finished_at=now().isoformat(),
            source_id=adapter.source_id,
        )
    except Exception as exc:
        failed = SyncResult(
            exchange=exchange,
            symbol=symbol,
            timeframe=timeframe,
            status="FAILED",
            requested_start=_iso(start_ms),
            requested_end=_iso(end_ms),
            returned_first=None,
            returned_last=None,
            rows_returned=0,
            added=0,
            duplicates_identical=0,
            conflicts=0,
            rejected_non_final=0,
            started_at=started.isoformat(),
            finished_at=now().isoformat(),
            source_id=adapter.source_id,
            error=f"{type(exc).__name__}: {exc}",
        )
        append_ingest_log(ingest_log, asdict(failed))
        log_event(
            log,
            logging.ERROR,
            "sync failed",
            symbol=symbol,
            timeframe=timeframe,
            reason_code="DATA_NOT_READY",
            error=failed.error,
        )
        raise
    append_ingest_log(ingest_log, asdict(result))
    log_event(
        log,
        logging.INFO,
        "sync done",
        symbol=symbol,
        timeframe=timeframe,
        **{k: v for k, v in asdict(result).items() if k in ("added", "conflicts", "rows_returned")},
    )
    return result
