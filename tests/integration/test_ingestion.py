import json
from datetime import UTC, datetime

import pytest

from quant_trading.data.exchange_adapter import DataFetchError, RetryPolicy, TransientDataError
from quant_trading.data.ingestion import sync_candles
from quant_trading.data.storage import CandleStore
from tests.fixtures.fake_adapter import FakeAdapter, make_rows

H = 3_600_000
T0 = 1_600_000_000_000 - (1_600_000_000_000 % H)
POLICY = RetryPolicy(max_retries=2, backoff_base_seconds=0.01, backoff_max_seconds=0.01)
ALL = make_rows(T0, 50)


def _sync(ad, store, log_path, start_ms=T0):
    return sync_candles(
        ad,
        store,
        symbol="BTC/USDT",
        timeframe="1h",
        history_start=datetime.fromtimestamp(start_ms / 1000, tz=UTC),
        page_limit=7,
        policy=POLICY,
        ingest_log=log_path,
        sleep=lambda _: None,
    )


def test_initial_then_incremental_sync(tmp_path):
    store = CandleStore(tmp_path)
    log_path = tmp_path / "ingest_log.jsonl"
    # server time inside candle 20 -> candles 0..19 final, 20 forming
    ad = FakeAdapter({("BTC/USDT", "1h"): ALL}, server_time_ms=T0 + 20 * H + 10)
    r1 = _sync(ad, store, log_path)
    assert r1.status == "OK"
    assert r1.added == 20
    assert r1.rejected_non_final == 1
    assert len(store.read("binance", "BTC/USDT", "1h")) == 20

    # later: server time inside candle 30; only new candles requested
    ad.set_server_time(T0 + 30 * H + 10)
    ad.calls.clear()
    r2 = _sync(ad, store, log_path)
    assert ad.calls[0][2] == T0 + 20 * H  # starts right after last stored candle
    assert r2.added == 10
    assert r2.duplicates_identical == 0
    df = store.read("binance", "BTC/USDT", "1h")
    assert len(df) == 30
    assert df["open_time_utc"].is_unique

    # nothing new: no additions, nothing duplicated
    r3 = _sync(ad, store, log_path)
    assert r3.added == 0
    assert len(store.read("binance", "BTC/USDT", "1h")) == 30

    records = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert [r["status"] for r in records] == ["OK", "OK", "OK"]
    for key in (
        "requested_start",
        "requested_end",
        "returned_first",
        "returned_last",
        "started_at",
        "source_id",
        "conflicts",
    ):
        assert key in records[0]


def test_history_start_is_rounded_up_to_candle_boundary(tmp_path):
    store = CandleStore(tmp_path)
    ad = FakeAdapter({("BTC/USDT", "1h"): ALL}, server_time_ms=T0 + 5 * H + 10)
    _sync(ad, store, tmp_path / "log.jsonl", start_ms=T0 + 1)
    assert ad.calls[0][2] == T0 + H


def test_failed_sync_is_logged_and_raised_and_store_unchanged(tmp_path):
    store = CandleStore(tmp_path)
    log_path = tmp_path / "ingest_log.jsonl"
    ad = FakeAdapter(
        {("BTC/USDT", "1h"): ALL},
        server_time_ms=T0 + 20 * H,
        fail_plan=[TransientDataError("down")] * 5,
    )
    with pytest.raises(DataFetchError):
        _sync(ad, store, log_path)
    rec = json.loads(log_path.read_text().splitlines()[-1])
    assert rec["status"] == "FAILED"
    assert "down" in rec["error"]
    assert store.read("binance", "BTC/USDT", "1h").empty
