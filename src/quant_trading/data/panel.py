"""Daily candles with USDT quote volume for the systematic portfolio (PROGRESS D-12, P15.2).

Kept in its own store (``<data_dir>/panel/``) instead of extending the candle schema, so the
manifests and hashes of every earlier run and of the running paper accounts stay unchanged.
Only final candles are stored; a re-delivered candle with different values is a conflict and
the stored value is kept. Missing days are never filled. Public endpoints only (no API key).
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import pandas as pd

from quant_trading.config import QualityConfig
from quant_trading.data.exchange_adapter import (
    DataFetchError,
    RetryPolicy,
    TransientDataError,
    use_public_host,
    with_retry,
)
from quant_trading.data.storage import symbol_slug
from quant_trading.data.validation import assess_dataset, validate_candles

DAY_MS = 86_400_000
PANEL_DTYPES: dict[str, str] = {
    "open_time_utc": "datetime64[ms, UTC]",
    "close_time_utc": "datetime64[ms, UTC]",
    "open": "float64",
    "high": "float64",
    "low": "float64",
    "close": "float64",
    "volume": "float64",
    "quote_volume": "float64",
}
PANEL_COLUMNS = list(PANEL_DTYPES)
VALUE_COLUMNS = ["open", "high", "low", "close", "volume", "quote_volume"]


class PanelSource(Protocol):
    source_id: str

    def active_usdt_spot(self) -> list[tuple[str, str]]: ...

    def daily_klines(self, symbol: str, start_ms: int, limit: int) -> list[list[Any]]: ...

    def server_time_ms(self) -> int: ...


def frame_from_klines(rows: list[list[Any]], server_ms: int) -> pd.DataFrame:
    """Raw Binance klines -> panel rows; the forming candle (close > server time) is dropped."""
    if not rows:
        return empty_panel()
    opens = np.array([int(r[0]) for r in rows], dtype="int64")
    final = opens + DAY_MS <= server_ms
    num = np.array([[float(r[i]) for i in (1, 2, 3, 4, 5, 7)] for r in rows], dtype="float64")
    df = pd.DataFrame(num, columns=VALUE_COLUMNS)
    df.insert(0, "close_time_utc", pd.to_datetime(opens + DAY_MS, unit="ms", utc=True))
    df.insert(0, "open_time_utc", pd.to_datetime(opens, unit="ms", utc=True))
    return coerce_panel(df[final])


def empty_panel() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=t) for c, t in PANEL_DTYPES.items()})


def coerce_panel(df: pd.DataFrame) -> pd.DataFrame:
    missing = [c for c in PANEL_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"missing panel columns: {missing}")
    out = df[PANEL_COLUMNS].copy()
    for c, t in PANEL_DTYPES.items():
        if t.startswith("datetime"):
            out[c] = out[c].dt.tz_convert("UTC").astype(t)
        else:
            out[c] = out[c].astype(t)
    return out.reset_index(drop=True)


@dataclass(frozen=True)
class PanelUpsert:
    added: int
    identical: int
    conflicts: int


class PanelStore:
    def __init__(self, data_dir: str | Path, exchange: str = "binance") -> None:
        self.root = Path(data_dir) / "panel"
        self.exchange = exchange

    def path(self, symbol: str) -> Path:
        return self.root / self.exchange / f"{symbol_slug(symbol)}.parquet"

    def symbols(self) -> list[str]:
        d = self.root / self.exchange
        if not d.exists():
            return []
        return sorted(p.stem.replace("-", "/") for p in d.glob("*.parquet"))

    def read(self, symbol: str) -> pd.DataFrame:
        p = self.path(symbol)
        return coerce_panel(pd.read_parquet(p)) if p.exists() else empty_panel()

    def last_open(self, symbol: str) -> pd.Timestamp | None:
        df = self.read(symbol)
        return None if df.empty else df["open_time_utc"].max()

    def upsert(self, symbol: str, new: pd.DataFrame) -> PanelUpsert:
        new = coerce_panel(new).drop_duplicates("open_time_utc", keep="first")
        if new.empty:
            return PanelUpsert(0, 0, 0)
        old = self.read(symbol)
        m = new.merge(old, on="open_time_utc", how="left", suffixes=("", "_old"), indicator=True)
        both = (m["_merge"] == "both").to_numpy()
        same = np.ones(len(m), dtype=bool)
        for c in VALUE_COLUMNS:
            a, b = m[c].to_numpy(), m[f"{c}_old"].to_numpy()
            same &= (a == b) | (np.isnan(a) & np.isnan(b))
        add = new[(m["_merge"] == "left_only").to_numpy()]
        if len(add):
            out = pd.concat([old, add], ignore_index=True).sort_values("open_time_utc")
            _atomic_parquet(self.path(symbol), coerce_panel(out))
        return PanelUpsert(len(add), int((both & same).sum()), int((both & ~same).sum()))

    def load(self, symbols: list[str]) -> dict[str, pd.DataFrame]:
        return {s: self.read(s) for s in symbols}


def _atomic_parquet(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    os.close(fd)
    try:
        df.to_parquet(tmp, index=False)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def sync_symbol(
    source: PanelSource,
    store: PanelStore,
    symbol: str,
    history_start: datetime,
    *,
    page_limit: int = 1000,
    server_ms: int | None = None,
) -> dict[str, Any]:
    """Fetch every daily candle after the last stored one (or from ``history_start``)."""
    last = store.last_open(symbol)
    start = (
        int(pd.Timestamp(history_start).value // 1_000_000)
        if last is None
        else int(last.value // 1_000_000) + DAY_MS
    )
    start -= start % DAY_MS
    server_ms = source.server_time_ms() if server_ms is None else server_ms
    rows: list[list[Any]] = []
    since = start
    while since + DAY_MS <= server_ms:
        page = source.daily_klines(symbol, since, page_limit)
        if not page:
            break
        rows.extend(page)
        nxt = max(int(r[0]) for r in page) + DAY_MS
        if nxt <= since:
            raise DataFetchError(f"pagination did not advance for {symbol} at {since}")
        since = nxt
        if len(page) < page_limit:
            break
    up = store.upsert(symbol, frame_from_klines(rows, server_ms))
    return {"symbol": symbol, "rows": len(rows), **asdict(up)}


def needs_sync(store: PanelStore, symbol: str, now: datetime) -> bool:
    """True when the latest fully closed day is not stored yet."""
    last = store.last_open(symbol)
    if last is None:
        return True
    today = pd.Timestamp(now).tz_convert("UTC").floor("D")
    return last + pd.Timedelta(days=1) < today


def panel_quality(df: pd.DataFrame, symbol: str, policy: QualityConfig) -> dict[str, Any]:
    """Reuse the candle validator (gaps, OHLC, alignment); missing days are never filled."""
    v = df.assign(exchange="binance", symbol=symbol, timeframe="1d", is_final=True)[
        [
            "exchange",
            "symbol",
            "timeframe",
            "open_time_utc",
            "close_time_utc",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "is_final",
        ]
    ]
    report = validate_candles(v, "1d", suspicious_range_fraction=policy.suspicious_range_fraction)
    a = assess_dataset(report, policy)
    bad_qv = int((~np.isfinite(df["quote_volume"]) | (df["quote_volume"] < 0)).sum())
    reasons = list(a.reasons) + ([f"{bad_qv} invalid quote_volume values"] if bad_qv else [])
    return {
        "symbol": symbol,
        "rows": int(len(df)),
        "first_open_utc": report.first_open.isoformat() if report.first_open is not None else None,
        "last_open_utc": report.last_open.isoformat() if report.last_open is not None else None,
        "missing_days": report.missing_bars,
        "missing_fraction": report.missing_fraction,
        "accepted": not reasons,
        "reasons": reasons,
        "warnings": report.warnings,
        "content_sha256": hashlib.sha256(
            pd.util.hash_pandas_object(df, index=False).to_numpy().tobytes()
        ).hexdigest(),
    }


def write_manifest(store: PanelStore, symbols: list[str], policy: QualityConfig) -> dict:
    entries = [panel_quality(store.read(s), s, policy) for s in symbols]
    body = {"kind": "daily_panel", "policy": policy.model_dump(mode="json"), "entries": entries}
    mid = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
    out = {
        "manifest_id": mid,
        "created_at_utc": datetime.now(UTC).isoformat(),
        "accepted_symbols": [e["symbol"] for e in entries if e["accepted"]],
        "rejected_symbols": {e["symbol"]: e["reasons"] for e in entries if not e["accepted"]},
        **body,
    }
    path = store.root / "manifests" / f"{mid}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1))
    return out


class BinancePanelSource:
    """Binance spot public klines via ccxt (raw rows carry the exact quote volume, field 7)."""

    def __init__(self, policy: RetryPolicy, timeout_ms: int = 30_000) -> None:
        import ccxt

        self._ccxt = ccxt
        self._ex = ccxt.binance({"enableRateLimit": True, "timeout": timeout_ms})
        use_public_host(self._ex)
        if self._ex.apiKey or self._ex.secret:
            raise DataFetchError("panel source must not be configured with credentials")
        self.policy = policy
        self.source_id = f"ccxt-{ccxt.__version__}:binance:publicGetKlines:1d"
        self._ids: dict[str, str] = {}

    def _call(self, fn: Callable[[], Any]) -> Any:
        def wrapped():
            try:
                return fn()
            except (self._ccxt.NetworkError, self._ccxt.RateLimitExceeded) as exc:
                raise TransientDataError(str(exc)) from exc
            except self._ccxt.BaseError as exc:
                raise DataFetchError(str(exc)) from exc

        return with_retry(wrapped, self.policy)

    def _markets(self) -> dict:
        if not self._ids:
            for m in self._call(self._ex.load_markets).values():
                if m.get("spot"):
                    self._ids[m["symbol"]] = m["id"]
        return self._ex.markets

    def active_usdt_spot(self) -> list[tuple[str, str]]:
        return sorted(
            (m["symbol"], m["base"])
            for m in self._markets().values()
            if m.get("spot") and m.get("active") and m.get("quote") == "USDT"
        )

    def daily_klines(self, symbol: str, start_ms: int, limit: int) -> list[list[Any]]:
        self._markets()
        mid = self._ids.get(symbol) or symbol.replace("/", "")
        params = {"symbol": mid, "interval": "1d", "startTime": start_ms, "limit": limit}
        return self._call(lambda: self._ex.publicGetKlines(params))

    def server_time_ms(self) -> int:
        return int(self._call(self._ex.fetch_time))


def sync_panel(
    source: PanelSource,
    store: PanelStore,
    symbols: list[str],
    history_start: datetime,
    *,
    log: Callable[[str], None] = print,
    only_if_due: bool = False,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    pause: float = 0.0,
) -> dict[str, Any]:
    server_ms = source.server_time_ms()
    done, failed = [], {}
    for s in symbols:
        if only_if_due and not needs_sync(store, s, now()):
            continue
        try:
            r = sync_symbol(source, store, s, history_start, server_ms=server_ms)
        except DataFetchError as exc:
            failed[s] = str(exc)
            log(f"FAILED {s}: {exc}")
            continue
        done.append(r)
        if r["conflicts"]:
            log(f"{s}: {r['conflicts']} re-delivered candles differ from the stored ones (kept)")
        if pause:
            time.sleep(pause)
    return {"synced": done, "failed": failed}
