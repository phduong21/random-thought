from datetime import UTC, datetime

import pandas as pd
import pytest

from quant_trading.data.schema import candles_from_ohlcv, check_schema
from quant_trading.data.storage import CandleStore
from tests.fixtures.fake_adapter import make_rows

H = 3_600_000
T0 = 1_600_000_000_000 - (1_600_000_000_000 % H)


def _df(rows, server=T0 + 1000 * H, symbol="BTC/USDT"):
    return candles_from_ohlcv(
        rows,
        exchange="binance",
        symbol=symbol,
        timeframe="1h",
        server_time_ms=server,
        source_id="t",
        ingested_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def test_roundtrip_preserves_schema(tmp_path):
    store = CandleStore(tmp_path)
    res = store.upsert(_df(make_rows(T0, 5)))
    assert res.added == 5
    df = store.read("binance", "BTC/USDT", "1h")
    check_schema(df)
    assert len(df) == 5
    assert store.path("binance", "BTC/USDT", "1h").name == "1h.parquet"
    assert "BTC-USDT" in str(store.path("binance", "BTC/USDT", "1h"))


def test_dedupe_on_natural_key(tmp_path):
    store = CandleStore(tmp_path)
    rows = make_rows(T0, 8)
    store.upsert(_df(rows[:5]))
    res = store.upsert(_df(rows[3:]))  # rows 3,4 overlap and are identical
    assert res.added == 3
    assert res.duplicates_identical == 2
    assert res.conflicts == 0
    df = store.read("binance", "BTC/USDT", "1h")
    assert len(df) == 8
    assert df["open_time_utc"].is_unique
    assert df["open_time_utc"].is_monotonic_increasing


def test_conflicting_redelivery_keeps_stored_value_and_counts_conflict(tmp_path):
    store = CandleStore(tmp_path)
    store.upsert(_df(make_rows(T0, 3)))
    changed = make_rows(T0, 3)
    changed[1][4] = 999.0
    res = store.upsert(_df(changed))
    assert res.conflicts == 1
    assert res.duplicates_identical == 2
    assert res.added == 0
    assert store.read("binance", "BTC/USDT", "1h")["close"].iloc[1] != 999.0


def test_within_batch_duplicates_dropped(tmp_path):
    store = CandleStore(tmp_path)
    rows = make_rows(T0, 3)
    res = store.upsert(_df(rows + [rows[0]]))
    assert res.added == 3


def test_non_final_candles_are_not_stored(tmp_path):
    store = CandleStore(tmp_path)
    res = store.upsert(_df(make_rows(T0, 3), server=T0 + 2 * H + 5))
    assert res.rejected_non_final == 1
    assert res.added == 2
    assert store.read("binance", "BTC/USDT", "1h")["is_final"].all()


def test_out_of_order_input_is_stored_sorted(tmp_path):
    store = CandleStore(tmp_path)
    store.upsert(_df(list(reversed(make_rows(T0, 4)))))
    df = store.read("binance", "BTC/USDT", "1h")
    assert df["open_time_utc"].is_monotonic_increasing


def test_mixed_symbols_rejected(tmp_path):
    store = CandleStore(tmp_path)
    mixed = pd.concat([_df(make_rows(T0, 1)), _df(make_rows(T0, 1), symbol="ETH/USDT")])
    with pytest.raises(ValueError):
        store.upsert(mixed)


def test_failed_write_leaves_previous_file_intact(tmp_path, monkeypatch):
    store = CandleStore(tmp_path)
    store.upsert(_df(make_rows(T0, 3)))

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(pd.DataFrame, "to_parquet", boom)
    with pytest.raises(OSError):
        store.upsert(_df(make_rows(T0 + 3 * H, 2)))
    monkeypatch.undo()
    assert len(store.read("binance", "BTC/USDT", "1h")) == 3
    leftovers = list(store.path("binance", "BTC/USDT", "1h").parent.glob("*.tmp"))
    assert leftovers == []


def test_last_open_time(tmp_path):
    store = CandleStore(tmp_path)
    assert store.last_open_time("binance", "BTC/USDT", "1h") is None
    store.upsert(_df(make_rows(T0, 3)))
    assert store.last_open_time("binance", "BTC/USDT", "1h") == pd.Timestamp(
        T0 + 2 * H, unit="ms", tz="UTC"
    )
