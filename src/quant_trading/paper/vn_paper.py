"""Forward paper run of the HOSE three-factor portfolio (PROGRESS D-15). Observation only.

The strategy failed its final test (it chose stocks better than chance but lost to VNINDEX), so
only new data can say more. Every weekly choice is stored the day it is made and replayed from
that record afterwards: later data revisions can change prices, never past decisions.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import numpy as np
import pandas as pd
import yaml

from quant_trading.strategies.vn_leaders import BlendSignals
from quant_trading.strategies.vn_momentum import VnPanel, build_panel, simulate, week_starts

START = pd.Timestamp("2026-12-31")  # the first decision is the first session after this day
HISTORY_START = "2025-06-01"  # at least 260 sessions before the start
# A risk limit, not a source of profit: on 2014-2026 it cost about 0.5% a year and cut the worst
# month from -20% to -16%. Chosen for real-money use (PROGRESS D-16), before the first decision.
STOP_LOSS = 0.15
RISK = {"stop_loss": STOP_LOSS, "stop_cooldown_days": 20}
EVENTS = 12
RESULT = {
    "label": "REJECTED",
    "text": (
        "Kiểm trên 7/2023–12/2026: lãi 18,9%, hơn 99% danh mục chọn mã ngẫu nhiên, nhưng thua "
        "VNINDEX (51% kể cả cổ tức). Nghĩa là mua quỹ theo chỉ số đã có lợi hơn trong giai đoạn đó."
    ),
}


class Frames:
    """The part of ``VnStore`` that ``build_panel`` needs, over data already in memory."""

    def __init__(self, frames: dict[str, pd.DataFrame]) -> None:
        self.frames = frames

    def read(self, code: str) -> pd.DataFrame | None:
        return self.frames.get(code)


def report_quarters(day: pd.Timestamp) -> list[str]:
    """Quarter ends whose reports any decision since the start can need."""
    first = pd.Timestamp(HISTORY_START) - pd.DateOffset(months=18)
    return [str(q.date()) for q in pd.date_range(first, day, freq="QE")]


def next_review(day: pd.Timestamp) -> str:
    return str((day + timedelta(days=7 - day.dayofweek)).date())


def run(
    frames: dict[str, pd.DataFrame],
    names: dict[str, str],
    index: pd.Series,
    fundamentals: pd.DataFrame,
    log: dict[str, list[str]],
    config: str = "configs/vn_blend.yaml",
) -> dict[str, Any]:
    """Replay the account; new decisions are added to ``log`` (date -> chosen codes)."""
    with open(config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    ex, rules = {**cfg["execution"], **RISK}, cfg["signals"]
    p: VnPanel = build_panel(Frames(frames), sorted(frames), index[index.index >= HISTORY_START])
    sig = BlendSignals(p, cfg["universe"], rules, fundamentals)
    where = {c: i for i, c in enumerate(p.codes)}
    weeks = week_starts(p.dates)
    last = len(p.dates) - 1

    def target(t: int) -> dict[int, float]:
        day = str(p.dates[t].date())
        if day not in log:
            earlier = [d for d in sorted(log) if d < day]
            before = [where[c] for c in (log[earlier[-1]] if earlier else []) if c in where]
            log[day] = [p.codes[i] for i in sig.select(t, before)]
        chosen = [where[c] for c in log[day] if c in where]
        return dict.fromkeys(chosen, sig.exposure(t) / rules["holdings"])

    initial = float(ex["initial_vnd"])
    res = simulate(sig, target, START, p.dates[last], ex, decide_on=weeks, decide_last=True)
    started = len(res.equity) > 0
    equity = float(res.equity[-1]) if started else initial
    base = float(index[index.index <= START].iloc[-1])
    weights = {
        i: q * sig.last[last][i] * 1000 / equity for i, q in res.holdings.items() if equity > 0
    }

    def label(i: int) -> dict[str, str]:
        return {"code": p.codes[i], "name": names.get(p.codes[i], p.codes[i])}

    def move(t: int, i: int, old: float, new: float) -> dict[str, Any]:
        close = float(p.close[t][i])
        return {**label(i), "before": old, "target": new, "close": close}

    def moves_of(d: dict[str, Any]) -> list[dict[str, Any]]:
        moves = []
        for i in sorted(set(d["target"]) | set(d["before"])):
            new, old = d["target"].get(i, 0.0), d["before"].get(i, 0.0)
            if (new == 0 and old > 0) or abs(new - old) >= ex["rebalance_buffer"]:
                moves.append(move(d["t"], i, old, new))
        return sorted(moves, key=lambda m: m["target"] - m["before"])

    stopped = {(t, i) for t, i in res.stopped}
    events = [
        {"date": str(p.dates[t].date()), "kind": "STOP", "moves": [move(t, i, 1.0, 0.0)]}
        for t, i in res.stopped
    ]
    for d in res.decisions:
        rest = [m for m in moves_of(d) if (d["t"], where[m["code"]]) not in stopped]
        if rest:
            events.append({"date": str(d["date"].date()), "kind": "REVIEW", "moves": rest})
    events = sorted(events, key=lambda e: e["date"])[-EVENTS:]

    review = None
    if res.decisions:
        d = res.decisions[-1]
        review = {
            "date": str(d["date"].date()),
            "filled": bool(d["t"] < last),
            "moves": moves_of(d),
        }
    idx = sig.eligible(last)
    parts = sig.parts(last, idx)
    at = {int(i): k for k, i in enumerate(idx)}
    ranking = [
        {
            **label(i),
            "score": s,
            "close": float(p.close[last][i]),
            **{k: float(v[at[i]]) for k, v in parts.items()},
        }
        for i, s in sig.ranking(last)[: rules["keep_rank"]]
    ]
    orders = [
        {
            **label(o["i"]),
            "date": str(o["date"].date()),
            "side": o["side"],
            "price": float(o["price"]),
            "vnd": float(o["vnd"]),
        }
        for o in res.orders[-20:][::-1]
    ]
    return {
        "result": RESULT,
        "stop_loss": STOP_LOSS,
        "events": events,
        "closes": {c: float(p.close[last][i]) for c, i in where.items() if p.value[last][i] > 0},
        "start": str(START.date()),
        "initial": initial,
        "equity": equity,
        "return": equity / initial - 1,
        "index_return": float(index.iloc[-1] / base - 1),
        "cash_share": float(res.cash[-1] / equity) if started else 1.0,
        "weak_market": not sig.risk_on(last),
        "next_review": next_review(p.dates[last]),
        "review": review,
        "holdings": [
            {**label(i), "weight": float(w)}
            for i, w in sorted(weights.items(), key=lambda x: -x[1])
        ],
        "orders": orders,
        "ranking": ranking,
        "universe": len(idx),
        "curve": [
            {"t": str(t.date()), "equity": float(e)}
            for t, e in zip(res.dates, res.equity, strict=True)
        ],
    }


def finite(x: Any) -> Any:
    """NaN is not valid JSON."""
    if isinstance(x, dict):
        return {k: finite(v) for k, v in x.items()}
    if isinstance(x, list):
        return [finite(v) for v in x]
    return None if isinstance(x, float) and not np.isfinite(x) else x
