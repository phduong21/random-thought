"""Candle schema and timestamp convention.

Convention (see README "Conventions"):
- ``open_time_utc`` is the natural key (exchange kline open time, UTC).
- ``close_time_utc = open_time_utc + timeframe`` (exclusive end boundary), derived here only.
- ``is_final`` is true when ``close_time_utc <= exchange server time`` at download.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import numpy as np
import pandas as pd

TIMEFRAME_MS: dict[str, int] = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}

NATURAL_KEY = ["exchange", "symbol", "timeframe", "open_time_utc"]
PRICE_COLUMNS = ["open", "high", "low", "close"]
MARKET_COLUMNS = [*PRICE_COLUMNS, "volume"]

CANDLE_DTYPES: dict[str, str] = {
    "exchange": "string",
    "symbol": "string",
    "timeframe": "string",
    "open_time_utc": "datetime64[ms, UTC]",
    "close_time_utc": "datetime64[ms, UTC]",
    "open": "float64",
    "high": "float64",
    "low": "float64",
    "close": "float64",
    "volume": "float64",
    "is_final": "bool",
    "source_id": "string",
    "ingested_at": "datetime64[ms, UTC]",
    "data_version": "string",
}
CANDLE_COLUMNS = list(CANDLE_DTYPES)

# Version of the stored candle layout; bump when columns or conventions change.
DATA_VERSION = "candles-v1"


class SchemaError(ValueError):
    """A candle frame does not match the declared schema."""


def timeframe_ms(timeframe: str) -> int:
    try:
        return TIMEFRAME_MS[timeframe]
    except KeyError as exc:
        raise SchemaError(f"unsupported timeframe {timeframe!r}") from exc


def timeframe_delta(timeframe: str) -> pd.Timedelta:
    return pd.Timedelta(milliseconds=timeframe_ms(timeframe))


def empty_candles() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=t) for c, t in CANDLE_DTYPES.items()})


def candles_from_ohlcv(
    rows: Sequence[Sequence[float]],
    *,
    exchange: str,
    symbol: str,
    timeframe: str,
    server_time_ms: int,
    source_id: str,
    ingested_at: datetime,
) -> pd.DataFrame:
    """Build a schema-conformant frame from ``[open_ms, o, h, l, c, v]`` rows.

    Values are taken as-is (no repair). Missing numeric values become NaN, never zero, so the
    validator can flag them.
    """
    tf_ms = timeframe_ms(timeframe)
    if not rows:
        return empty_candles()
    arr = np.array([list(r)[:6] for r in rows], dtype="float64")
    if arr.ndim != 2 or arr.shape[1] != 6:
        raise SchemaError("each OHLCV row must have 6 fields [ts, o, h, l, c, v]")
    open_ms = arr[:, 0].astype("int64")
    df = pd.DataFrame(
        {
            "exchange": exchange,
            "symbol": symbol,
            "timeframe": timeframe,
            "open_time_utc": pd.to_datetime(open_ms, unit="ms", utc=True),
            "close_time_utc": pd.to_datetime(open_ms + tf_ms, unit="ms", utc=True),
            "open": arr[:, 1],
            "high": arr[:, 2],
            "low": arr[:, 3],
            "close": arr[:, 4],
            "volume": arr[:, 5],
            "is_final": (open_ms + tf_ms) <= server_time_ms,
            "source_id": source_id,
            "ingested_at": pd.Timestamp(ingested_at).tz_convert("UTC"),
            "data_version": DATA_VERSION,
        }
    )
    return coerce_schema(df)


def coerce_schema(df: pd.DataFrame) -> pd.DataFrame:
    missing = [c for c in CANDLE_COLUMNS if c not in df.columns]
    if missing:
        raise SchemaError(f"missing candle columns: {missing}")
    out = df[CANDLE_COLUMNS].copy()
    for col, dtype in CANDLE_DTYPES.items():
        if dtype.startswith("datetime64"):
            s = out[col]
            if not isinstance(s.dtype, pd.DatetimeTZDtype):
                raise SchemaError(f"column {col} must be timezone-aware UTC")
            out[col] = s.dt.tz_convert("UTC").astype(dtype)
        else:
            out[col] = out[col].astype(dtype)
    return out.reset_index(drop=True)


def check_schema(df: pd.DataFrame) -> None:
    """Raise ``SchemaError`` unless ``df`` has exactly the declared columns and dtypes."""
    if list(df.columns) != CANDLE_COLUMNS:
        raise SchemaError(f"columns {list(df.columns)} != {CANDLE_COLUMNS}")
    for col, dtype in CANDLE_DTYPES.items():
        if str(df[col].dtype) != dtype:
            raise SchemaError(f"column {col} has dtype {df[col].dtype}, expected {dtype}")
