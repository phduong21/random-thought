"""Daily HOSE data for the app: a market description and the paper portfolio (PROGRESS D-15).

The description says what happened: the index against its 200-day average, how many liquid stocks
are in an uptrend, the strongest and weakest of the 50 most traded. The paper portfolio is an
observation: its strategy failed the final test (see ``vn_paper``).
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
from quant_trading.data.vn import Fetch, fetch_fundamentals, fetch_prices, http_fetch
from quant_trading.evaluation.vn_eval import fetch_index
from quant_trading.logging_utils import get_logger, log_event
from quant_trading.paper import vn_paper

log = get_logger("paper.vn_market")
VERSION = 2
MIN_VALUE_TODAY = 1e9  # a stock averaging 10 bn VND a day practically never trades below this
TOP_N = 50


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
    board = fetch(f"/stock_prices?q={q}&sort=nmValue:desc&size=1500&fields=code,nmValue")["data"]
    tracked = set((previous or {}).get("tracked", []))
    codes = [r["code"] for r in board if r["nmValue"] >= MIN_VALUE_TODAY or r["code"] in tracked]
    codes += sorted(tracked - set(codes))  # moved board, halted or delisted: still followed
    if len(codes) < TOP_N:
        raise DataFetchError(f"only {len(codes)} HOSE stocks for {asof}")
    names = {
        r["code"]: r.get("companyName") or r["code"]
        for r in fetch("/stocks?q=type:STOCK~status:LISTED&fields=code,companyName&size=3000")[
            "data"
        ]
    }

    def one(code: str) -> pd.DataFrame:
        df = fetch_prices(code, vn_paper.HISTORY_START, fetch)
        return df[df["date"] <= day]

    # one missing stock could change a decision, so any failure postpones the whole update
    with ThreadPoolExecutor(4) as pool:
        frames = dict(zip(codes, pool.map(one, codes), strict=True))
    now_trading = {c: f for c, f in frames.items() if len(f) and f["date"].iloc[-1] == day}
    rows = [describe_stock(c, names.get(c, c), f.tail(260)) for c, f in now_trading.items()]
    rows = [r for r in rows if r]
    fundamentals = fetch_fundamentals(vn_paper.report_quarters(day), fetch)
    decisions = dict((previous or {}).get("decisions", {}))
    paper = vn_paper.run(
        {c: f for c, f in frames.items() if len(f)}, names, index, fundamentals, decisions
    )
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
        "paper": vn_paper.finite(paper),
        "research": vn_paper.RESULT,  # read by the first TestFlight builds
        "tracked": sorted(codes),
        "decisions": decisions,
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
