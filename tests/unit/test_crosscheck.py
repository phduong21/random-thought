from datetime import UTC, datetime

from quant_trading.data.crosscheck import cross_check, resample_ohlcv
from quant_trading.data.schema import candles_from_ohlcv
from tests.fixtures.fake_adapter import make_rows

H = 3_600_000
T0 = 1_600_000_000_000 - (1_600_000_000_000 % (4 * H))


def _df(rows, tf):
    return candles_from_ohlcv(
        rows,
        exchange="binance",
        symbol="BTC/USDT",
        timeframe=tf,
        server_time_ms=T0 + 10_000 * H,
        source_id="t",
        ingested_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _native_from(rows_1h):
    out = []
    for i in range(0, len(rows_1h), 4):
        b = rows_1h[i : i + 4]
        out.append(
            [
                b[0][0],
                b[0][1],
                max(r[2] for r in b),
                min(r[3] for r in b),
                b[-1][4],
                sum(r[5] for r in b),
            ]
        )
    return out


def test_resample_aggregates_correctly():
    rows = make_rows(T0, 8)
    rs = resample_ohlcv(_df(rows, "1h"), "1h", "4h")
    assert len(rs) == 2
    first = rs.iloc[0]
    assert first["open"] == rows[0][1]
    assert first["high"] == max(r[2] for r in rows[:4])
    assert first["low"] == min(r[3] for r in rows[:4])
    assert first["close"] == rows[3][4]
    assert first["volume"] == sum(r[5] for r in rows[:4])
    assert rs["complete"].all()


def test_matching_series_pass():
    rows = make_rows(T0, 40)
    res = cross_check(_df(rows, "1h"), _df(_native_from(rows), "4h"), "1h", "4h")
    assert res.ok and res.compared == 10


def test_mismatch_detected():
    rows = make_rows(T0, 40)
    native = _native_from(rows)
    native[3][4] += 1.0  # close differs
    res = cross_check(_df(rows, "1h"), _df(native, "4h"), "1h", "4h")
    assert res.price_mismatches == 1 and not res.ok
    assert len(res.examples) == 1


def test_incomplete_bucket_is_not_compared():
    rows = make_rows(T0, 40)
    native = _native_from(rows)
    del rows[5]
    res = cross_check(_df(rows, "1h"), _df(native, "4h"), "1h", "4h")
    assert res.incomplete_buckets == 1
    assert res.compared == 9
    assert res.ok
