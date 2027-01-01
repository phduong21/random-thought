"""USDT-M perpetual funding-rate history for the funding overlay (PROGRESS D-12, P15.3).

Public endpoint ``GET /fapi/v1/fundingRate`` only (no key). Funding is a signal, never traded.
A spot coin maps to the perpetual ``BASEUSDT``, else ``1000BASEUSDT``; without one the overlay
does not apply to that coin. Rows are stored once per funding time and never overwritten.
"""

from __future__ import annotations

import os
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import pandas as pd

from quant_trading.data.exchange_adapter import (
    DataFetchError,
    RetryPolicy,
    TransientDataError,
    with_retry,
)

# Binance USDT-M funding history starts in September 2019.
FUNDING_HISTORY_START = datetime(2019, 9, 1, tzinfo=UTC)
# fundingRate shares a 500 requests / 5 minutes / IP limit: stay well below it.
REQUEST_PAUSE_SECONDS = 0.7


class FundingSource(Protocol):
    source_id: str

    def perpetuals(self) -> dict[str, str]: ...  # perp symbol -> base asset

    def funding_page(self, perp: str, start_ms: int, limit: int) -> list[dict[str, Any]]: ...


def perp_for(base: str, perps: dict[str, str]) -> str | None:
    for cand in (f"{base}USDT", f"1000{base}USDT"):
        if cand in perps:
            return cand
    return None


def frame_from_rows(rows: list[dict[str, Any]]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(
            {
                "funding_time_utc": pd.Series(dtype="datetime64[ms, UTC]"),
                "funding_rate": pd.Series(dtype="float64"),
            }
        )
    df = pd.DataFrame(
        {
            "funding_time_utc": pd.to_datetime(
                [int(r["fundingTime"]) for r in rows], unit="ms", utc=True
            ).astype("datetime64[ms, UTC]"),
            "funding_rate": [float(r["fundingRate"]) for r in rows],
        }
    )
    return df.drop_duplicates("funding_time_utc").sort_values("funding_time_utc")


class FundingStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.root = Path(data_dir) / "panel" / "funding"

    def path(self, perp: str) -> Path:
        return self.root / f"{perp}.parquet"

    def read(self, perp: str) -> pd.DataFrame:
        p = self.path(perp)
        return pd.read_parquet(p) if p.exists() else frame_from_rows([])

    def append(self, perp: str, new: pd.DataFrame) -> int:
        old = self.read(perp)
        add = new[~new["funding_time_utc"].isin(old["funding_time_utc"])]
        if add.empty:
            return 0
        out = pd.concat([old, add], ignore_index=True).sort_values("funding_time_utc")
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, suffix=".tmp")
        os.close(fd)
        try:
            out.reset_index(drop=True).to_parquet(tmp, index=False)
            os.replace(tmp, self.path(perp))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return len(add)


def sync_funding(
    source: FundingSource,
    store: FundingStore,
    perp: str,
    *,
    start: datetime = FUNDING_HISTORY_START,
    now_ms: int | None = None,
    limit: int = 1000,
    pause: float = REQUEST_PAUSE_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Fetch funding rows after the last stored one, paging forward by funding time."""
    old = store.read(perp)
    since = (
        int(old["funding_time_utc"].max().value // 1_000_000) + 1
        if len(old)
        else int(pd.Timestamp(start).value // 1_000_000)
    )
    now_ms = now_ms or int(time.time() * 1000)
    rows: list[dict[str, Any]] = []
    while since < now_ms:
        page = source.funding_page(perp, since, limit)
        if pause:
            sleep(pause)
        if not page:
            break
        rows.extend(page)
        nxt = max(int(r["fundingTime"]) for r in page) + 1
        if nxt <= since:
            raise DataFetchError(f"funding pagination did not advance for {perp}")
        since = nxt
        if len(page) < limit:
            break
    return store.append(perp, frame_from_rows(rows))


class BinanceFundingSource:
    def __init__(self, policy: RetryPolicy, timeout_ms: int = 30_000) -> None:
        import ccxt

        self._ccxt = ccxt
        self._ex = ccxt.binance({"enableRateLimit": True, "timeout": timeout_ms})
        if self._ex.apiKey or self._ex.secret:
            raise DataFetchError("funding source must not be configured with credentials")
        self.policy = policy
        self.source_id = f"ccxt-{ccxt.__version__}:binance:fapiPublicGetFundingRate"

    def _call(self, fn: Callable[[], Any]) -> Any:
        def wrapped():
            try:
                return fn()
            except (self._ccxt.NetworkError, self._ccxt.RateLimitExceeded) as exc:
                raise TransientDataError(str(exc)) from exc
            except self._ccxt.BaseError as exc:
                raise DataFetchError(str(exc)) from exc

        return with_retry(wrapped, self.policy)

    def perpetuals(self) -> dict[str, str]:
        info = self._call(self._ex.fapiPublicGetExchangeInfo)
        return {
            s["symbol"]: s["baseAsset"]
            for s in info["symbols"]
            if s.get("contractType") == "PERPETUAL" and s.get("quoteAsset") == "USDT"
        }

    def funding_page(self, perp: str, start_ms: int, limit: int) -> list[dict[str, Any]]:
        params = {"symbol": perp, "startTime": start_ms, "limit": limit}
        return self._call(lambda: self._ex.fapiPublicGetFundingRate(params))
