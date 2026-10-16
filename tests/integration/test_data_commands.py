import io

import yaml

from quant_trading.data.commands import run_sync, run_validate
from tests.fixtures.fake_adapter import FakeAdapter, make_rows

H = 3_600_000
T0 = 1_600_000_000_000 - (1_600_000_000_000 % (4 * H))


def _write_cfg(tmp_path):
    cfg = {
        "exchange": "binance",
        "symbols": ["BTC/USDT", "ETH/USDT"],
        "timeframes": ["1h", "4h"],
        "history_start_utc": "2020-09-13T00:00:00Z",
        "data_dir": str(tmp_path / "data"),
    }
    p = tmp_path / "data.yaml"
    p.write_text(yaml.safe_dump(cfg))
    return str(p)


def _adapter(server_ms):
    data = {}
    for sym in ("BTC/USDT", "ETH/USDT"):
        data[(sym, "1h")] = make_rows(T0, 200)
        data[(sym, "4h")] = make_rows(T0, 50, timeframe="4h")
    return FakeAdapter(data, server_time_ms=server_ms)


def test_sync_then_validate_reports_changes(tmp_path):
    cfg = _write_cfg(tmp_path)
    ad = _adapter(T0 + 100 * H + 5)
    out = io.StringIO()
    assert run_sync(cfg, adapter_factory=lambda c: ad, out=out, sleep=lambda _: None) == 0
    text = out.getvalue()
    assert "OK BTC/USDT 1h: added=100" in text
    assert "OK ETH/USDT 4h: added=25" in text

    out2 = io.StringIO()
    assert run_sync(cfg, adapter_factory=lambda c: ad, out=out2, sleep=lambda _: None) == 0
    assert "added=0" in out2.getvalue()

    out3 = io.StringIO()
    assert run_validate(cfg, out=out3) == 0
    v = out3.getvalue()
    assert v.count("ACCEPTED") == 4
    assert "manifest_id=" in v


def test_sync_failure_returns_nonzero_and_reports(tmp_path):
    cfg = _write_cfg(tmp_path)

    class Broken(FakeAdapter):
        def fetch_ohlcv_page(self, *a, **k):
            from quant_trading.data.exchange_adapter import DataFetchError

            raise DataFetchError("exchange unavailable")

    ad = Broken({}, server_time_ms=T0 + 10 * H)
    out = io.StringIO()
    rc = run_sync(
        cfg, ["BTC/USDT"], ["1h"], adapter_factory=lambda c: ad, out=out, sleep=lambda _: None
    )
    assert rc == 1
    assert "FAILED BTC/USDT 1h" in out.getvalue()


def test_validate_flags_rejected_dataset(tmp_path):
    cfg = _write_cfg(tmp_path)
    ad = _adapter(T0 + 100 * H + 5)
    rows = make_rows(T0, 200)
    del rows[10:40]
    ad.data[("BTC/USDT", "1h")] = rows
    run_sync(cfg, adapter_factory=lambda c: ad, out=io.StringIO(), sleep=lambda _: None)
    out = io.StringIO()
    assert run_validate(cfg, out=out) == 1
    assert "REJECTED BTC/USDT 1h" in out.getvalue()
    assert "missing bar fraction" in out.getvalue()
