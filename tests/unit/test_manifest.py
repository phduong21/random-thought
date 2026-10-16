from datetime import UTC, datetime

import pandas as pd
import pytest

from quant_trading.config import QualityConfig
from quant_trading.data.manifest import (
    ManifestError,
    content_hash,
    create_manifest,
    load_manifest,
    load_snapshot,
)
from quant_trading.data.schema import candles_from_ohlcv
from quant_trading.data.storage import CandleStore
from tests.fixtures.fake_adapter import make_rows

H = 3_600_000
T0 = 1_600_000_000_000 - (1_600_000_000_000 % H)
POLICY = QualityConfig()
KEYS = [("binance", "BTC/USDT", "1h")]


def _df(rows, ingested=datetime(2026, 1, 1, tzinfo=UTC)):
    return candles_from_ohlcv(
        rows,
        exchange="binance",
        symbol="BTC/USDT",
        timeframe="1h",
        server_time_ms=T0 + 10_000 * H,
        source_id="t",
        ingested_at=ingested,
    )


def test_content_hash_ignores_ingestion_time_and_row_order():
    rows = make_rows(T0, 10)
    a = _df(rows)
    b = _df(list(reversed(rows)), ingested=datetime(2027, 1, 1, tzinfo=UTC))
    assert content_hash(a) == content_hash(b)


def test_content_hash_changes_when_market_data_changes():
    rows = make_rows(T0, 10)
    changed = [list(r) for r in rows]
    changed[3][4] += 0.01
    assert content_hash(_df(rows)) != content_hash(_df(changed))


def test_manifest_is_stable_and_immutable(tmp_path):
    store = CandleStore(tmp_path)
    store.upsert(_df(make_rows(T0, 30)))
    m1 = create_manifest(store, tmp_path, KEYS, POLICY)
    m2 = create_manifest(store, tmp_path, KEYS, POLICY)
    assert m1["manifest_id"] == m2["manifest_id"]
    assert m1["accepted"] is True
    entry = m1["entries"][0]
    assert entry["rows"] == 30
    assert entry["assessment"]["status"] == "ACCEPTED"
    assert load_manifest(tmp_path, m1["manifest_id"]) == m1


def test_new_data_gives_new_manifest_and_old_snapshot_survives(tmp_path):
    store = CandleStore(tmp_path)
    store.upsert(_df(make_rows(T0, 30)))
    m1 = create_manifest(store, tmp_path, KEYS, POLICY)
    store.upsert(_df(make_rows(T0, 40)[30:]))
    m2 = create_manifest(store, tmp_path, KEYS, POLICY)
    assert m1["manifest_id"] != m2["manifest_id"]
    old = load_snapshot(tmp_path, m1, "BTC/USDT", "1h")
    new = load_snapshot(tmp_path, m2, "BTC/USDT", "1h")
    assert (len(old), len(new)) == (30, 40)


def test_tampered_snapshot_is_detected(tmp_path):
    store = CandleStore(tmp_path)
    store.upsert(_df(make_rows(T0, 30)))
    m = create_manifest(store, tmp_path, KEYS, POLICY)
    snap = tmp_path / m["entries"][0]["snapshot_path"]
    df = pd.read_parquet(snap)
    df.loc[5, "close"] = 1.0
    df.to_parquet(snap, index=False)
    with pytest.raises(ManifestError, match="hash mismatch"):
        load_snapshot(tmp_path, m, "BTC/USDT", "1h")


def test_rejected_dataset_is_marked_in_manifest(tmp_path):
    store = CandleStore(tmp_path)
    rows = make_rows(T0, 100)
    del rows[10:20]  # 10% missing > 0.5% tolerance
    store.upsert(_df(rows))
    m = create_manifest(store, tmp_path, KEYS, POLICY)
    assert m["accepted"] is False
    assert m["entries"][0]["assessment"]["status"] == "REJECTED"


def test_missing_manifest_raises(tmp_path):
    with pytest.raises(ManifestError):
        load_manifest(tmp_path, "deadbeef")


def test_quality_policy_change_gives_new_manifest(tmp_path):
    store = CandleStore(tmp_path)
    rows = make_rows(T0, 300)
    del rows[100:130]  # 30 missing hours
    store.upsert(_df(rows))
    loose = QualityConfig(max_missing_bar_fraction=0.5, segment_split_gap_hours=48)
    strict = QualityConfig(max_missing_bar_fraction=0.5, segment_split_gap_hours=24)
    m1 = create_manifest(store, tmp_path, KEYS, loose)
    m2 = create_manifest(store, tmp_path, KEYS, strict)
    assert m1["manifest_id"] != m2["manifest_id"]
    assert len(m1["entries"][0]["assessment"]["segments"]) == 1
    assert len(m2["entries"][0]["assessment"]["segments"]) == 2
