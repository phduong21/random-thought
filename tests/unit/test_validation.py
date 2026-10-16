from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from quant_trading.config import QualityConfig
from quant_trading.data.schema import candles_from_ohlcv
from quant_trading.data.validation import assess_dataset, validate_candles
from tests.fixtures.fake_adapter import make_rows

H = 3_600_000
T0 = 1_600_000_000_000 - (1_600_000_000_000 % (4 * H))
POLICY = QualityConfig(
    max_missing_bar_fraction=0.2, segment_split_gap_hours=3.0, suspicious_range_fraction=0.25
)


def _df(rows, tf="1h", server=None):
    return candles_from_ohlcv(
        rows,
        exchange="binance",
        symbol="BTC/USDT",
        timeframe=tf,
        server_time_ms=server if server is not None else T0 + 10_000 * H,
        source_id="t",
        ingested_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _validate(df, tf="1h"):
    return validate_candles(df, tf, suspicious_range_fraction=0.25)


def test_clean_dataset_is_valid():
    rep = _validate(_df(make_rows(T0, 20)))
    assert rep.structurally_valid
    assert rep.n_rows == 20 and rep.expected_bars == 20 and rep.missing_bars == 0
    assert rep.gaps == []
    a = assess_dataset(rep, POLICY)
    assert a.accepted and a.status == "ACCEPTED"
    assert len(a.segments) == 1 and a.segments[0].span_bars == 20


def test_duplicates_detected():
    rows = make_rows(T0, 5)
    rep = _validate(_df(rows + [rows[2]]))
    assert rep.duplicate_rows == 1
    assert not assess_dataset(rep, POLICY).accepted


def test_out_of_order_detected():
    rows = make_rows(T0, 5)
    rows[1], rows[2] = rows[2], rows[1]
    rep = _validate(_df(rows))
    assert rep.out_of_order_rows == 1
    assert not rep.structurally_valid


def test_misaligned_timestamp_detected():
    rows = make_rows(T0, 3)
    rows[1][0] += 60_000  # one minute off the hour boundary
    rep = _validate(_df(rows))
    assert rep.misaligned_rows == 1
    assert not rep.structurally_valid


def test_4h_alignment_rejects_1h_offsets():
    rows = make_rows(T0, 3, timeframe="4h")
    rows[2][0] = rows[1][0] + 5 * H
    rep = _validate(_df(rows, tf="4h"), tf="4h")
    assert rep.misaligned_rows == 1


def test_bad_close_time_detected():
    df = _df(make_rows(T0, 3))
    df.loc[1, "close_time_utc"] = df.loc[1, "close_time_utc"] + pd.Timedelta(minutes=1)
    assert _validate(df).bad_close_time_rows == 1


def test_non_final_detected():
    df = _df(make_rows(T0, 3), server=T0 + 2 * H + 1)
    rep = _validate(df)
    assert rep.non_final_rows == 1
    assert not rep.structurally_valid


@pytest.mark.parametrize(
    ("col_idx", "value", "attr"),
    [
        (4, np.nan, "nonfinite_rows"),
        (2, np.inf, "nonfinite_rows"),
        (1, 0.0, "nonpositive_price_rows"),
        (3, -1.0, "nonpositive_price_rows"),
        (5, -3.0, "negative_volume_rows"),
    ],
)
def test_bad_values_detected(col_idx, value, attr):
    rows = make_rows(T0, 3)
    rows[1][col_idx] = value
    rep = _validate(_df(rows))
    assert getattr(rep, attr) == 1
    assert not assess_dataset(rep, POLICY).accepted


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.__setitem__(2, r[4] - 0.5),  # high below close
        lambda r: r.__setitem__(3, r[1] + 0.5),  # low above open
    ],
)
def test_ohlc_violations_detected(mutate):
    rows = make_rows(T0, 3)
    mutate(rows[1])
    rep = _validate(_df(rows))
    assert rep.ohlc_violation_rows == 1


def test_suspicious_candles_are_warnings_not_errors():
    rows = make_rows(T0, 4)
    rows[1][5] = 0.0
    rows[2][2] = rows[2][3] * 2  # range 100%
    rep = _validate(_df(rows))
    assert rep.zero_volume_rows == 1
    assert rep.extreme_range_rows == 1
    assert rep.structurally_valid
    assert len(rep.warnings) == 2


def test_gaps_are_reported_and_never_filled():
    rows = make_rows(T0, 10)
    del rows[4:6]  # 2 missing bars
    df = _df(rows)
    rep = _validate(df)
    assert rep.missing_bars == 2
    assert len(rep.gaps) == 1
    g = rep.gaps[0]
    assert g.missing_bars == 2
    assert g.first_missing_open == pd.Timestamp(T0 + 4 * H, unit="ms", tz="UTC")
    assert g.last_missing_open == pd.Timestamp(T0 + 5 * H, unit="ms", tz="UTC")
    assert len(df) == 8  # validator does not modify data
    a = assess_dataset(rep, POLICY)
    assert a.accepted
    assert a.excluded_ranges == rep.gaps
    assert len(a.segments) == 1  # short gap does not split


def test_long_gap_splits_segments():
    rows = make_rows(T0, 40)
    del rows[5:10]  # 5 missing hours (12.5%) > segment_split_gap_hours=3
    a = assess_dataset(_validate(_df(rows)), POLICY)
    assert a.accepted
    assert [s.span_bars for s in a.segments] == [5, 30]
    assert a.segments[1].first_open == pd.Timestamp(T0 + 10 * H, unit="ms", tz="UTC")


def test_too_many_missing_bars_rejects_dataset():
    rows = make_rows(T0, 10)
    del rows[2:6]  # 4 of 10 missing = 40% > 20%
    a = assess_dataset(_validate(_df(rows)), POLICY)
    assert not a.accepted
    assert any("missing bar fraction" in r for r in a.reasons)


def test_empty_dataset_rejected():
    rep = _validate(_df([]))
    assert "dataset is empty" in rep.errors
    assert not assess_dataset(rep, POLICY).accepted


def test_report_is_serialisable():
    import json

    rows = make_rows(T0, 10)
    del rows[3]
    rep = _validate(_df(rows))
    json.dumps(rep.as_dict())
    json.dumps(assess_dataset(rep, POLICY).as_dict())


def test_split_threshold_is_time_based_across_timeframes():
    policy = QualityConfig(max_missing_bar_fraction=0.2, segment_split_gap_hours=24.0)
    # 1h: 20 missing hours does not split; 30 missing hours does
    rows = make_rows(T0, 400)
    del rows[100:120]
    assert len(assess_dataset(_validate(_df(rows)), policy).segments) == 1
    rows = make_rows(T0, 400)
    del rows[100:130]
    assert len(assess_dataset(_validate(_df(rows)), policy).segments) == 2
    # 4h: 7 missing bars = 28 hours splits
    rows = make_rows(T0, 100, timeframe="4h")
    del rows[50:57]
    assert len(assess_dataset(_validate(_df(rows, tf="4h"), tf="4h"), policy).segments) == 2
