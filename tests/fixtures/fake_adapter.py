"""Deterministic in-memory market-data adapter for tests (no network)."""

from __future__ import annotations

from quant_trading.data.exchange_adapter import DataFetchError, TransientDataError
from quant_trading.data.schema import timeframe_ms


def make_rows(start_ms: int, n: int, timeframe: str = "1h", base: float = 100.0):
    tf = timeframe_ms(timeframe)
    rows = []
    for i in range(n):
        o = base + i
        rows.append([start_ms + i * tf, o, o + 2.0, o - 1.0, o + 1.0, 5.0 + i])
    return rows


class FakeAdapter:
    exchange_id = "binance"
    source_id = "fake-adapter"

    def __init__(self, data, server_time_ms, *, fail_plan=None, max_page=None):
        # data: {(symbol, timeframe): [rows]}
        self.data = {k: sorted(v, key=lambda r: r[0]) for k, v in data.items()}
        self._server_time = server_time_ms
        self.fail_plan = list(fail_plan or [])  # exceptions raised on successive calls
        self.max_page = max_page
        self.calls: list[tuple[str, str, int, int]] = []

    def set_server_time(self, ms: int) -> None:
        self._server_time = ms

    def fetch_ohlcv_page(self, symbol, timeframe, since_ms, limit):
        self.calls.append((symbol, timeframe, since_ms, limit))
        if self.fail_plan:
            exc = self.fail_plan.pop(0)
            if exc is not None:
                raise exc
        if (symbol, timeframe) not in self.data:
            raise DataFetchError(f"unknown market {symbol}")
        lim = min(limit, self.max_page or limit)
        rows = [r for r in self.data[(symbol, timeframe)] if r[0] >= since_ms]
        # like an exchange, never return candles that have not opened yet
        rows = [r for r in rows if r[0] <= self._server_time]
        return [list(r) for r in rows[:lim]]

    def server_time_ms(self):
        return self._server_time


__all__ = ["FakeAdapter", "TransientDataError", "make_rows"]
