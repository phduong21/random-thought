"""Daily description of the HOSE market for the app (PROGRESS D-13). Not a signal.

The predeclared momentum strategy lost money on its development period and was rejected, so this
only describes what happened: the index against its 200-day average, how many liquid stocks are
in an uptrend, and the strongest and weakest of the 50 most traded ones.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from quant_trading.data.exchange_adapter import DataFetchError
from quant_trading.data.vn import Fetch, fetch_prices, http_fetch
from quant_trading.evaluation.vn_eval import fetch_index
from quant_trading.logging_utils import get_logger, log_event

log = get_logger("paper.vn_market")
VERSION = 1
CANDIDATES = 90  # most traded today; enough to contain the 50 most traded over 60 days
TOP_N = 50
RESEARCH = {
    "label": "REJECTED",
    "text": (
        "Đã thử một thuật toán chọn cổ phiếu theo đà tăng 6 tháng trên dữ liệu 2014–2019: lỗ "
        "8,6%, trong khi VNINDEX tăng 66%. Thuật toán bị loại, nên mục này chỉ mô tả thị trường."
    ),
}


def _ret(x: np.ndarray, days: int) -> float | None:
    return float(x[-1] / x[-1 - days] - 1) if len(x) > days else None


def describe_stock(code: str, name: str, df: pd.DataFrame) -> dict[str, Any] | None:
    c = df["adj_close"].to_numpy(dtype="float64")
    if len(c) < 200 or not (c > 0).all():
        return None
    return {
        "code": code,
        "name": name,
        "close": float(df["close"].iloc[-1]),
        "value_bn": float(df["value"].tail(60).mean() / 1e9),
        "r1": _ret(c, 1),
        "r20": _ret(c, 20),
        "r120": _ret(c, 120),
        "above_ma200": bool(c[-1] > c[-200:].mean()),
        "from_high": float(c[-1] / c[-250:].max() - 1),
    }


def final_index(index: pd.Series, now: datetime) -> pd.Series:
    """Drop today's value until an hour after the 15:00 close in Vietnam."""
    local = now.astimezone(UTC) + timedelta(hours=7)
    today = pd.Timestamp(local.date())
    return index[index.index <= (today if local.hour >= 16 else today - pd.Timedelta(days=1))]


def build(
    now: datetime,
    *,
    fetch: Fetch = http_fetch,
    index_source: Callable[[], pd.Series] = fetch_index,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    index = final_index(index_source(), now)
    day = index.index[-1]
    asof = day.date().isoformat()
    if previous and previous.get("asof") == asof and previous.get("version") == VERSION:
        return previous
    q = f"date:{asof}~floor:HOSE~type:STOCK"
    board = fetch(f"/stock_prices?q={q}&sort=nmValue:desc&size={CANDIDATES}&fields=code,nmValue")
    codes = [r["code"] for r in board["data"]]
    if len(codes) < TOP_N:
        raise DataFetchError(f"only {len(codes)} HOSE stocks for {asof}")
    names = {
        r["code"]: r.get("companyName") or r["code"]
        for r in fetch("/stocks?q=type:STOCK~status:LISTED&fields=code,companyName&size=3000")[
            "data"
        ]
    }
    since = (day - pd.Timedelta(days=400)).date().isoformat()

    def one(code: str) -> dict[str, Any] | None:
        try:
            df = fetch_prices(code, since, fetch)
        except DataFetchError:
            return None
        df = df[df["date"] <= day]
        if df.empty or df["date"].iloc[-1] != day:
            return None
        return describe_stock(code, names.get(code, code), df)

    with ThreadPoolExecutor(4) as pool:
        rows = [r for r in pool.map(one, codes) if r]
    rows = sorted(rows, key=lambda r: -r["value_bn"])[:TOP_N]
    if len(rows) < TOP_N * 0.8:
        raise DataFetchError(f"only {len(rows)} usable stocks for {asof}")
    x = index.to_numpy(dtype="float64")
    sma = float(x[-200:].mean())
    ranked = sorted(rows, key=lambda r: -(r["r120"] or 0))
    tail = index.tail(250)
    step = max(1, len(tail) // 80)
    thin = tail.iloc[::-1].iloc[::step].iloc[::-1]
    averages = index.rolling(200).mean()
    return {
        "version": VERSION,
        "asof": asof,
        "index": {
            "close": float(x[-1]),
            "sma200": sma,
            "above_sma200": bool(x[-1] > sma),
            "r1": _ret(x, 1),
            "r20": _ret(x, 20),
            "r120": _ret(x, 120),
            "r250": _ret(x, 250),
            "from_high": float(x[-1] / x[-250:].max() - 1),
            "curve": [
                {
                    "t": t.date().isoformat(),
                    "close": float(v),
                    "sma200": None if pd.isna(averages[t]) else float(averages[t]),
                }
                for t, v in thin.items()
            ],
        },
        "breadth": {
            "stocks": len(rows),
            "above_ma200": sum(r["above_ma200"] for r in rows),
            "up_today": sum((r["r1"] or 0) > 0 for r in rows),
        },
        "strong": ranked[:10],
        "weak": ranked[::-1][:5],
        "research": RESEARCH,
    }


def load_or_build(path: Path, now: datetime, **kw: Any) -> dict[str, Any] | None:
    """Today's description, or the last good one: a data outage never stops the crypto side."""
    previous = json.loads(path.read_text()) if path.exists() else None
    try:
        out = build(now, previous=previous, **kw)
    except Exception as exc:  # unofficial source: anything can come back
        log_event(log, logging.ERROR, "vn market unavailable", error=repr(exc)[:300])
        return previous
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False))
    return out
