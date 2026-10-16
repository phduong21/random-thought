import pytest

from quant_trading.data.exchange_adapter import (
    CcxtAdapter,
    DataFetchError,
    RetryPolicy,
    TransientDataError,
    fetch_range,
    with_retry,
)
from tests.fixtures.fake_adapter import FakeAdapter, make_rows

H = 3_600_000
T0 = 1_600_000_000_000 - (1_600_000_000_000 % H)
POLICY = RetryPolicy(max_retries=3, backoff_base_seconds=1.0, backoff_max_seconds=5.0)


def _no_sleep(_):
    pass


def test_paginates_across_multiple_pages_in_order():
    rows = make_rows(T0, 25)
    ad = FakeAdapter({("BTC/USDT", "1h"): rows}, server_time_ms=T0 + 100 * H)
    out = fetch_range(ad, "BTC/USDT", "1h", T0, T0 + 25 * H, page_limit=10, policy=POLICY)
    assert [r[0] for r in out] == [r[0] for r in rows]
    assert [c[2] for c in ad.calls] == [T0, T0 + 10 * H, T0 + 20 * H]


def test_end_is_exclusive_and_start_inclusive():
    rows = make_rows(T0, 10)
    ad = FakeAdapter({("BTC/USDT", "1h"): rows}, server_time_ms=T0 + 100 * H)
    out = fetch_range(ad, "BTC/USDT", "1h", T0 + 2 * H, T0 + 5 * H, page_limit=100, policy=POLICY)
    assert [r[0] for r in out] == [T0 + 2 * H, T0 + 3 * H, T0 + 4 * H]


def test_empty_page_stops_without_inventing_data():
    rows = make_rows(T0, 3)
    ad = FakeAdapter({("BTC/USDT", "1h"): rows}, server_time_ms=T0 + 100 * H)
    out = fetch_range(ad, "BTC/USDT", "1h", T0, T0 + 50 * H, page_limit=10, policy=POLICY)
    assert len(out) == 3


def test_empty_range_makes_no_request():
    ad = FakeAdapter({("BTC/USDT", "1h"): []}, server_time_ms=T0)
    assert fetch_range(ad, "BTC/USDT", "1h", T0, T0, page_limit=10, policy=POLICY) == []
    assert ad.calls == []


def test_gap_in_exchange_data_is_preserved_not_filled():
    rows = make_rows(T0, 3) + make_rows(T0 + 10 * H, 3)
    ad = FakeAdapter({("BTC/USDT", "1h"): rows}, server_time_ms=T0 + 100 * H)
    out = fetch_range(ad, "BTC/USDT", "1h", T0, T0 + 20 * H, page_limit=2, policy=POLICY)
    assert [r[0] for r in out] == [r[0] for r in rows]


def test_non_advancing_pagination_raises():
    class Stuck(FakeAdapter):
        def fetch_ohlcv_page(self, symbol, timeframe, since_ms, limit):
            return [[T0 - H, 1, 1, 1, 1, 1]]

    ad = Stuck({("BTC/USDT", "1h"): []}, server_time_ms=T0 + 10 * H)
    with pytest.raises(DataFetchError, match="did not advance"):
        fetch_range(ad, "BTC/USDT", "1h", T0, T0 + 5 * H, page_limit=10, policy=POLICY)


def test_transient_errors_are_retried_with_bounded_backoff():
    rows = make_rows(T0, 3)
    ad = FakeAdapter(
        {("BTC/USDT", "1h"): rows},
        server_time_ms=T0 + 10 * H,
        fail_plan=[TransientDataError("t1"), TransientDataError("t2")],
    )
    sleeps = []
    out = fetch_range(
        ad, "BTC/USDT", "1h", T0, T0 + 3 * H, page_limit=10, policy=POLICY, sleep=sleeps.append
    )
    assert len(out) == 3
    assert sleeps == [1.0, 2.0]


def test_backoff_is_capped():
    assert [POLICY.delay(i) for i in range(5)] == [1.0, 2.0, 4.0, 5.0, 5.0]


def test_persistent_transient_error_gives_up_with_error_not_empty_data():
    ad = FakeAdapter(
        {("BTC/USDT", "1h"): make_rows(T0, 3)},
        server_time_ms=T0 + 10 * H,
        fail_plan=[TransientDataError("down")] * 10,
    )
    with pytest.raises(DataFetchError, match="giving up after 4 attempts"):
        fetch_range(
            ad, "BTC/USDT", "1h", T0, T0 + 3 * H, page_limit=10, policy=POLICY, sleep=_no_sleep
        )
    assert len(ad.calls) == 4  # 1 try + 3 retries


def test_permanent_error_is_not_retried():
    ad = FakeAdapter(
        {("BTC/USDT", "1h"): make_rows(T0, 3)},
        server_time_ms=T0 + 10 * H,
        fail_plan=[DataFetchError("bad symbol")],
    )
    with pytest.raises(DataFetchError, match="bad symbol"):
        fetch_range(
            ad, "BTC/USDT", "1h", T0, T0 + 3 * H, page_limit=10, policy=POLICY, sleep=_no_sleep
        )
    assert len(ad.calls) == 1


def test_with_retry_reports_attempts():
    calls = iter([TransientDataError("x"), 42])
    seen = []

    def fn():
        v = next(calls)
        if isinstance(v, Exception):
            raise v
        return v

    assert with_retry(fn, POLICY, sleep=_no_sleep, on_retry=lambda a, d, e: seen.append(a)) == 42
    assert seen == [1]


def test_ccxt_adapter_translates_errors_without_network(monkeypatch):
    import ccxt

    ad = CcxtAdapter("binance")

    def boom(*a, **k):
        raise ccxt.NetworkError("timeout")

    monkeypatch.setattr(ad._ex, "fetch_ohlcv", boom)
    with pytest.raises(TransientDataError):
        ad.fetch_ohlcv_page("BTC/USDT", "1h", T0, 10)

    def bad(*a, **k):
        raise ccxt.BadSymbol("nope")

    monkeypatch.setattr(ad._ex, "fetch_ohlcv", bad)
    with pytest.raises(DataFetchError) as exc:
        ad.fetch_ohlcv_page("XXX/USDT", "1h", T0, 10)
    assert not isinstance(exc.value, TransientDataError)


def test_ccxt_adapter_has_no_credentials():
    ad = CcxtAdapter("binance")
    assert not ad._ex.apiKey and not ad._ex.secret
    assert ad.source_id.startswith("ccxt-")
