"""Synthetic candle fixtures (no network). Deterministic given the seed."""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pandas as pd

from quant_trading.data.schema import candles_from_ohlcv, timeframe_ms

T0_MS = 1_600_000_000_000 - (1_600_000_000_000 % (4 * 3_600_000))


def random_walk_rows(n: int, timeframe: str = "1h", seed: int = 0, start_ms: int = T0_MS):
    rng = np.random.default_rng(seed)
    tf = timeframe_ms(timeframe)
    close = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    open_ = np.concatenate([[100.0], close[:-1]]) * (1 + rng.normal(0, 0.001, n))
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.005, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.005, n))
    vol = rng.uniform(1, 10, n)
    return [[start_ms + i * tf, open_[i], high[i], low[i], close[i], vol[i]] for i in range(n)]


def candles(rows, timeframe: str = "1h", symbol: str = "BTC/USDT") -> pd.DataFrame:
    return candles_from_ohlcv(
        rows,
        exchange="binance",
        symbol=symbol,
        timeframe=timeframe,
        server_time_ms=rows[-1][0] + 10 * timeframe_ms(timeframe) if rows else 0,
        source_id="synthetic",
        ingested_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def single_segment(df: pd.DataFrame):
    return [(df["open_time_utc"].min(), df["open_time_utc"].max())]
