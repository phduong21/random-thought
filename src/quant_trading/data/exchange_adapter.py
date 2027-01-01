"""Public market-data adapters.

Exchange specifics stay behind ``MarketDataAdapter``; strategies never see an exchange client.
Adapters translate library errors into ``TransientDataError`` (retryable) or ``DataFetchError``
(permanent). Failures are always raised, never turned into empty or zero data.
"""

from __future__ import annotations

import os
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, TypeVar

from quant_trading.data.schema import timeframe_ms

OhlcvRow = list[float]
T = TypeVar("T")


class DataFetchError(RuntimeError):
    """Market data could not be fetched; never treat as empty data."""


class TransientDataError(DataFetchError):
    """Network/rate-limit style failure that may succeed on retry."""


class MarketDataAdapter(Protocol):
    exchange_id: str
    source_id: str

    def fetch_ohlcv_page(
        self, symbol: str, timeframe: str, since_ms: int, limit: int
    ) -> list[OhlcvRow]: ...

    def server_time_ms(self) -> int: ...


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 5
    backoff_base_seconds: float = 1.0
    backoff_max_seconds: float = 30.0

    def delay(self, attempt: int) -> float:
        """Bounded exponential backoff for retry number ``attempt`` (0-based)."""
        return min(self.backoff_base_seconds * (2**attempt), self.backoff_max_seconds)


def with_retry(
    fn: Callable[[], T],
    policy: RetryPolicy,
    *,
    sleep: Callable[[float], None] = time.sleep,
    on_retry: Callable[[int, float, Exception], None] | None = None,
) -> T:
    """Call ``fn``; retry only ``TransientDataError`` up to ``policy.max_retries`` times."""
    attempt = 0
    while True:
        try:
            return fn()
        except TransientDataError as exc:
            if attempt >= policy.max_retries:
                raise DataFetchError(f"giving up after {attempt + 1} attempts: {exc}") from exc
            delay = policy.delay(attempt)
            if on_retry is not None:
                on_retry(attempt + 1, delay, exc)
            sleep(delay)
            attempt += 1


def fetch_range(
    adapter: MarketDataAdapter,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
    *,
    page_limit: int,
    policy: RetryPolicy,
    sleep: Callable[[float], None] = time.sleep,
    on_retry: Callable[[int, float, Exception], None] | None = None,
) -> list[OhlcvRow]:
    """Fetch all candles with ``start_ms <= open_time < end_ms`` using paginated requests.

    Rows are returned as delivered (order/duplicates are judged by the validator). Pagination
    advances from the latest open time seen; a page that does not advance raises.
    """
    if end_ms <= start_ms:
        return []
    tf_ms = timeframe_ms(timeframe)
    out: list[OhlcvRow] = []
    since = start_ms
    while since < end_ms:
        page = with_retry(
            lambda s=since: adapter.fetch_ohlcv_page(symbol, timeframe, s, page_limit),
            policy,
            sleep=sleep,
            on_retry=on_retry,
        )
        if not page:
            break
        in_range = [r for r in page if start_ms <= int(r[0]) < end_ms]
        out.extend(in_range)
        last_open = max(int(r[0]) for r in page)
        next_since = last_open + tf_ms
        if next_since <= since:
            raise DataFetchError(
                f"pagination did not advance for {symbol} {timeframe} at since={since}"
            )
        since = next_since
    return out


def use_public_host(exchange) -> None:
    """Point a ccxt Binance client at ``$BINANCE_PUBLIC_API`` (market-data mirror) if it is set.

    The mirror serves the same public spot endpoints but not futures, so only spot markets load."""
    host = os.environ.get("BINANCE_PUBLIC_API")
    if host and exchange.id == "binance":
        exchange.urls["api"]["public"] = host.rstrip("/")
        exchange.options["fetchMarkets"] = {"types": ["spot"]}


class CcxtAdapter:
    """Public (unauthenticated) OHLCV via ccxt. Refuses to hold any credentials."""

    def __init__(self, exchange_id: str = "binance", *, timeout_ms: int = 30_000) -> None:
        import ccxt

        self._ccxt = ccxt
        klass = getattr(ccxt, exchange_id)
        self._ex = klass({"enableRateLimit": True, "timeout": timeout_ms})
        use_public_host(self._ex)
        if self._ex.apiKey or self._ex.secret:
            raise DataFetchError("market-data adapter must not be configured with credentials")
        self.exchange_id = exchange_id
        self.source_id = f"ccxt-{ccxt.__version__}:{exchange_id}:fetch_ohlcv"

    def _call(self, fn: Callable[[], T]) -> T:
        ccxt = self._ccxt
        try:
            return fn()
        except (ccxt.NetworkError, ccxt.RateLimitExceeded) as exc:
            raise TransientDataError(f"{type(exc).__name__}: {exc}") from exc
        except ccxt.BaseError as exc:
            raise DataFetchError(f"{type(exc).__name__}: {exc}") from exc

    def fetch_ohlcv_page(
        self, symbol: str, timeframe: str, since_ms: int, limit: int
    ) -> list[OhlcvRow]:
        return self._call(
            lambda: self._ex.fetch_ohlcv(symbol, timeframe=timeframe, since=since_ms, limit=limit)
        )

    def server_time_ms(self) -> int:
        return int(self._call(self._ex.fetch_time))

    def market_info(self, symbol: str) -> dict:
        markets = self._call(self._ex.load_markets)
        if symbol not in markets:
            raise DataFetchError(f"unknown market {symbol} on {self.exchange_id}")
        return markets[symbol]


def jittered(sleep: Callable[[float], None] = time.sleep) -> Callable[[float], None]:
    """Wrap ``sleep`` with small random jitter (used for live fetching, not tests)."""
    return lambda d: sleep(d * (1.0 + 0.1 * random.random()))
