from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from quant_trading.data.schema import (
    CANDLE_COLUMNS,
    DATA_VERSION,
    SchemaError,
    candles_from_ohlcv,
    check_schema,
    coerce_schema,
    empty_candles,
    timeframe_ms,
)

H = 3_600_000
T0 = 1_700_000_000_000 - (1_700_000_000_000 % H)  # an exact hour boundary
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _rows(n, start=T0, step=H):
    return [[start + i * step, 100.0 + i, 101.0 + i, 99.0 + i, 100.5 + i, 10.0] for i in range(n)]


def _build(rows, server_time_ms, tf="1h"):
    return candles_from_ohlcv(
        rows,
        exchange="binance",
        symbol="BTC/USDT",
        timeframe=tf,
        server_time_ms=server_time_ms,
        source_id="test",
        ingested_at=NOW,
    )


def test_builds_schema_conformant_frame():
    df = _build(_rows(3), server_time_ms=T0 + 10 * H)
    check_schema(df)
    assert list(df.columns) == CANDLE_COLUMNS
    assert (df["data_version"] == DATA_VERSION).all()
    assert str(df["open_time_utc"].dt.tz) == "UTC"


def test_close_time_is_open_plus_timeframe():
    df = _build(_rows(2, step=4 * H), server_time_ms=T0 + 100 * H, tf="4h")
    assert (df["close_time_utc"] - df["open_time_utc"] == pd.Timedelta(hours=4)).all()


def test_is_final_uses_close_time_vs_server_time():
    # server time is inside the 3rd candle -> first two final, third not
    df = _build(_rows(3), server_time_ms=T0 + 2 * H + 1)
    assert df["is_final"].tolist() == [True, True, False]
    # exactly at the close boundary the candle is final
    df = _build(_rows(1), server_time_ms=T0 + H)
    assert df["is_final"].tolist() == [True]


def test_missing_values_stay_nan_not_zero():
    rows = _rows(1)
    rows[0][5] = None
    df = _build(rows, server_time_ms=T0 + 2 * H)
    assert np.isnan(df.loc[0, "volume"])


def test_empty_rows_give_empty_schema_frame():
    df = _build([], server_time_ms=T0)
    check_schema(df)
    assert len(df) == 0
    check_schema(empty_candles())


def test_bad_row_width_rejected():
    with pytest.raises(SchemaError):
        _build([[T0, 1.0, 2.0]], server_time_ms=T0)


def test_check_schema_detects_wrong_dtype_and_columns():
    df = _build(_rows(2), server_time_ms=T0 + 5 * H)
    with pytest.raises(SchemaError):
        check_schema(df.drop(columns=["volume"]))
    bad = df.copy()
    bad["open"] = bad["open"].astype("object")
    with pytest.raises(SchemaError):
        check_schema(bad)


def test_coerce_rejects_naive_timestamps():
    df = _build(_rows(1), server_time_ms=T0 + 5 * H)
    df["open_time_utc"] = df["open_time_utc"].dt.tz_localize(None)
    with pytest.raises(SchemaError, match="UTC"):
        coerce_schema(df)


def test_unknown_timeframe_rejected():
    with pytest.raises(SchemaError):
        timeframe_ms("15m")
