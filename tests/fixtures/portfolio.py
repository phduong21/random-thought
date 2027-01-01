"""Synthetic daily panels for the portfolio tests (test data only, never research results)."""

from __future__ import annotations

import numpy as np
import pandas as pd

DAY_MS = 86_400_000


def daily_frame(
    closes: np.ndarray, start: str = "2018-01-01", qv: float | np.ndarray = 1e8
) -> pd.DataFrame:
    n = len(closes)
    opens_t = pd.date_range(start, periods=n, freq="D", tz="UTC")
    close = np.asarray(closes, dtype="float64")
    op = np.r_[close[0], close[:-1]]
    return pd.DataFrame(
        {
            "open_time_utc": opens_t.astype("datetime64[ms, UTC]"),
            "close_time_utc": (opens_t + pd.Timedelta(days=1)).astype("datetime64[ms, UTC]"),
            "open": op,
            "high": np.maximum(op, close) * 1.01,
            "low": np.minimum(op, close) * 0.99,
            "close": close,
            "volume": 1000.0,
            "quote_volume": np.broadcast_to(np.asarray(qv, dtype="float64"), (n,)).copy(),
        }
    )


def gbm(n: int, seed: int, drift: float = 0.0, vol: float = 0.03, p0: float = 100.0):
    rng = np.random.default_rng(seed)
    return p0 * np.exp(np.cumsum(rng.normal(drift, vol, n)))


def panel(n_coins: int = 6, days: int = 900, seed: int = 0) -> dict[str, pd.DataFrame]:
    names = ["BTC", "ETH", "AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH", "III", "JJJ"]
    out = {}
    for i in range(n_coins):
        drift = 0.002 if i % 2 == 0 else -0.001
        out[f"{names[i]}/USDT"] = daily_frame(
            gbm(days, seed + i, drift=drift), qv=1e8 * (n_coins - i)
        )
    return out


def raw_klines(df: pd.DataFrame) -> list[list]:
    """Binance-style kline rows for a panel frame."""
    rows = []
    for r in df.itertuples():
        o = int(r.open_time_utc.value // 1_000_000)
        rows.append(
            [o, str(r.open), str(r.high), str(r.low), str(r.close), str(r.volume),
             o + DAY_MS - 1, str(r.quote_volume), 10, "0", "0", "0"]
        )  # fmt: skip
    return rows
