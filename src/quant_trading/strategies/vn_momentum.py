"""Monthly momentum on HOSE stocks: signals and a day-by-day simulator (PROGRESS D-13).

Decisions use data up to the close of the first trading day of a month. Sells go at the next
open, buys once the sale money has settled (T+2). A buy cannot fill when the stock opens at its
ceiling, nor a sell when it opens at its floor; such orders are retried for a few sessions.
Positions are counted in adjusted shares so dividends and splits are included in the return,
while lots and price limits use the prices as traded.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from quant_trading.data.vn import VnStore

Weights = dict[int, float]


@dataclass(frozen=True)
class VnPanel:
    """Date x stock arrays. ``value`` is 0 and prices are NaN on days without trading."""

    dates: pd.DatetimeIndex
    codes: list[str]
    open: np.ndarray
    close: np.ndarray
    adj_open: np.ndarray
    adj_close: np.ndarray
    ceiling: np.ndarray
    floor: np.ndarray
    value: np.ndarray
    hose: np.ndarray
    index: np.ndarray  # VNINDEX close


def build_panel(store: VnStore, codes: list[str], index: pd.Series) -> VnPanel:
    dates = pd.DatetimeIndex(index.index)
    cols = ("open", "close", "adj_open", "adj_close", "ceiling", "floor_price", "value")
    got: dict[str, list[np.ndarray]] = {c: [] for c in (*cols, "hose")}
    kept = []
    for code in codes:
        df = store.read(code)
        if df is None or not (df["board"] == "HOSE").any():
            continue
        df = df.set_index("date").reindex(dates)
        traded = (df["volume"] > 0) & (df["close"] > 0) & (df["adj_close"] > 0) & (df["open"] > 0)
        kept.append(code)
        for c in cols:
            got[c].append(df[c].where(traded, 0.0 if c == "value" else np.nan).to_numpy())
        got["hose"].append(((df["board"] == "HOSE") & traded).to_numpy())
    a = {k: np.column_stack(v) for k, v in got.items()}
    return VnPanel(
        dates,
        kept,
        a["open"],
        a["close"],
        a["adj_open"],
        a["adj_close"],
        a["ceiling"],
        a["floor_price"],
        a["value"],
        a["hose"],
        index.to_numpy(dtype="float64"),
    )


class VnSignals:
    """Trailing features only: row ``t`` never depends on later rows."""

    def __init__(self, p: VnPanel, universe: dict[str, Any], signals: dict[str, Any]) -> None:
        self.p, self.u, self.s = p, universe, signals
        adj = pd.DataFrame(p.adj_close)
        self.last = adj.ffill(limit=5).to_numpy()
        ret = adj.ffill(limit=5).pct_change(fill_method=None)
        w = signals["vol_window_days"]
        self.vol = ret.rolling(w, min_periods=w * 3 // 4).std().to_numpy() * np.sqrt(250)
        self.history = np.cumsum(np.isfinite(p.adj_close), axis=0)
        n = universe["value_window_days"]
        self.adv = pd.DataFrame(p.value).rolling(n, min_periods=n).mean().to_numpy()
        k = signals["regime_sma_days"]
        self.sma = pd.Series(p.index).rolling(k, min_periods=k).mean().to_numpy()

    def members(self, t: int) -> np.ndarray:
        p, u = self.p, self.u
        ok = (
            p.hose[t]
            & (self.history[t] >= u["min_history_days"])
            & (self.adv[t] >= u["min_value_vnd"])
            & (np.nan_to_num(p.close[t]) >= u["min_price"])
            & np.isfinite(self.vol[t])
            & (np.nan_to_num(self.vol[t]) > 0)
        )
        idx = np.flatnonzero(ok)
        return idx[np.argsort(-self.adv[t][idx], kind="stable")][: u["top_n"]]

    def risk_on(self, t: int) -> bool:
        return bool(self.p.index[t] > self.sma[t])

    def momentum(self, t: int, idx: np.ndarray) -> np.ndarray:
        end = t - self.s["skip_days"]
        return self.last[end][idx] / self.last[end - self.s["momentum_days"]][idx] - 1

    def sized(self, t: int, chosen: np.ndarray) -> Weights:
        """Inverse volatility over a full book; missing holdings stay in cash."""
        if not len(chosen):
            return {}
        inv = 1 / self.vol[t][chosen]
        share = len(chosen) / self.s["holdings"]
        w = np.minimum(inv / inv.sum() * share, self.s["max_weight"])
        return {int(i): float(x) for i, x in zip(chosen, w, strict=True)}

    def target(self, t: int) -> Weights:
        if not self.risk_on(t):
            return {}
        idx = self.members(t)
        mom = self.momentum(t, idx)
        good = np.flatnonzero(np.isfinite(mom) & (mom > 0))
        best = good[np.argsort(-mom[good], kind="stable")][: self.s["holdings"]]
        return self.sized(t, idx[best])

    def equal_weight(self, t: int) -> Weights:
        idx = self.members(t)
        return {int(i): 1 / len(idx) for i in idx}

    def random(self, t: int, rng: np.random.Generator) -> Weights:
        """Same market timing, number of names and sizing; only the choice of stocks is random."""
        count = len(self.target(t))
        idx = self.members(t)
        return self.sized(t, rng.choice(idx, size=min(count, len(idx)), replace=False))


def month_starts(dates: pd.DatetimeIndex) -> np.ndarray:
    month = dates.year * 12 + dates.month
    return np.flatnonzero(np.r_[True, np.diff(month) > 0])


def week_starts(dates: pd.DatetimeIndex, session: int = 0) -> np.ndarray:
    """The ``session``-th trading day of each week (0 = first), or its last one if shorter."""
    monday = (dates - pd.to_timedelta(dates.dayofweek, unit="D")).to_numpy()
    first = np.flatnonzero(np.r_[True, monday[1:] != monday[:-1]])
    last = np.r_[first[1:] - 1, len(dates) - 1]
    return np.minimum(first + session, last)


@dataclass
class VnResult:
    dates: pd.DatetimeIndex
    equity: np.ndarray
    cash: np.ndarray
    holdings: dict[int, float]  # adjusted shares
    decisions: list[dict[str, Any]] = field(default_factory=list)
    orders: list[dict[str, Any]] = field(default_factory=list)
    costs: float = 0.0
    traded: float = 0.0
    dropped: int = 0
    written_off: int = 0
    stopped: list[tuple[int, int]] = field(default_factory=list)


def simulate(
    sig: VnSignals,
    weight_fn: Callable[[int], Weights],
    start: pd.Timestamp,
    end: pd.Timestamp,
    ex: dict[str, Any],
    *,
    stress: bool = False,
    decide_on: np.ndarray | None = None,
    decide_last: bool = False,
) -> VnResult:
    """``decide_on``: day numbers of the decision closes (default: first session of a month).
    ``decide_last`` also decides on the final day, whose orders stay open (paper)."""
    p = sig.p
    days = np.flatnonzero((p.dates > start) & (p.dates <= end))
    decide = set(month_starts(p.dates) if decide_on is None else decide_on) & set(days)
    alive = np.where(np.isfinite(p.adj_close), np.arange(len(p.dates))[:, None], -1).max(axis=0)
    unit = 1000.0  # prices are in thousand VND
    cash = float(ex["initial_vnd"])
    unsettled: deque[tuple[int, float]] = deque()
    held: dict[int, float] = {}
    mark: dict[int, float] = {}
    sells: dict[int, float] = {}
    buys: dict[int, float] = {}
    paid: dict[int, float] = {}  # average adjusted purchase price, VND
    bought: dict[int, int] = {}  # day number of the last purchase
    best: dict[int, float] = {}  # highest adjusted close since the purchase
    banned: dict[int, int] = {}  # first day a stopped-out stock may be bought again
    decided = -1
    res = VnResult(p.dates[days], np.zeros(len(days)), np.zeros(len(days)), held)

    def slip(vnd: float, i: int, t: int) -> float:
        adv = sig.adv[t][i]
        raw = ex["base_slippage"] + ex["impact_coefficient"] * np.sqrt(vnd / adv if adv > 0 else 1)
        return min(raw, ex["max_slippage"]) * (ex["stress_multiplier"] if stress else 1.0)

    def log(t: int, i: int, side: str, price: float, vnd: float, cost: float) -> None:
        res.costs += cost
        res.traded += vnd
        res.orders.append(
            {"date": p.dates[t], "i": i, "side": side, "price": price, "vnd": vnd, "cost": cost}
        )

    for n, t in enumerate(days):
        while unsettled and unsettled[0][0] <= t:
            cash += unsettled.popleft()[1]
        for i in [i for i in held if t > alive[i] and alive[i] < len(p.dates) - 1]:
            held.pop(i)  # no more data at all: counted as a total loss
            res.written_off += 1
            sells.pop(i, None)
        for i in list(sells):
            o = p.open[t][i]
            if not np.isfinite(o) or o <= p.floor[t][i]:
                continue
            adj = p.adj_open[t][i] * unit
            lot = ex["lot"] * o / p.adj_open[t][i]
            left = held.get(i, 0.0) - sells[i]
            q = held[i] if left < lot else max(0.0, np.floor(sells[i] / lot) * lot)
            vnd = q * adj
            if q > 0:
                rate = slip(vnd, i, t - 1)
                got = vnd * (1 - rate)
                fee = got * (ex["fee_rate"] + ex["sell_tax"])
                unsettled.append((t + ex["settle_days"], got - fee))
                held[i] -= q
                if held[i] <= 1e-9:
                    held.pop(i)
                    paid.pop(i, None)
                    best.pop(i, None)
                log(t, i, "SELL", o * (1 - rate), vnd, vnd * rate + fee)
            sells.pop(i)
        if buys and not unsettled and not sells:
            live = [i for i in buys if np.isfinite(p.open[t][i]) and p.open[t][i] < p.ceiling[t][i]]
            want = sum(buys[i] for i in live)
            scale = min(1.0, cash * 0.99 / want) if want > 0 else 0.0
            for i in live:
                o = p.open[t][i]
                lot_vnd = ex["lot"] * o * unit
                lots = np.floor(buys[i] * scale / lot_vnd)
                vnd = lots * lot_vnd
                rate = slip(vnd, i, t - 1)
                pay = vnd * (1 + rate) * (1 + ex["fee_rate"])
                if lots > 0 and pay <= cash:
                    cash -= pay
                    q = vnd / (p.adj_open[t][i] * unit)
                    cost = paid.get(i, 0.0) * held.get(i, 0.0) + vnd
                    held[i] = held.get(i, 0.0) + q
                    paid[i], bought[i] = cost / held[i], t
                    best[i] = max(best.get(i, 0.0), p.adj_open[t][i] * unit)
                    log(t, i, "BUY", o * (1 + rate), vnd, pay - vnd)
                buys.pop(i)
        if t - decided >= ex["max_retry_days"]:
            res.dropped += len(sells) + len(buys)
            sells, buys = {}, {}
        for i in held:
            if np.isfinite(p.adj_close[t][i]):
                mark[i] = p.adj_close[t][i] * unit
            elif i not in mark:
                mark[i] = sig.last[t][i] * unit
        pending = sum(x for _, x in unsettled)
        equity = cash + pending + sum(q * mark[i] for i, q in held.items())
        res.equity[n], res.cash[n] = equity, cash + pending
        for i in held:
            best[i] = max(best.get(i, 0.0), mark[i])
            # shares bought on day T can be sold from the open of T+3 (they arrive at T+2.5)
            if t + 1 - bought.get(i, t) < 3 or i in sells:
                continue
            stop, lock, trail = ex.get("stop_loss"), ex.get("take_profit"), ex.get("trailing_stop")
            if (
                (stop and mark[i] <= paid[i] * (1 - stop))
                or (lock and mark[i] >= paid[i] * (1 + lock))
                or (trail and mark[i] <= best[i] * (1 - trail))
            ):
                sells[i] = held[i]
                buys.pop(i, None)
                decided = max(decided, t)
                res.stopped.append((t, i))
                banned[i] = t + ex.get("stop_cooldown_days", 0) + 1
        if t in decide and (decide_last or t != days[-1]):
            target = {i: w for i, w in weight_fn(t).items() if banned.get(i, 0) <= t}
            now = {i: q * mark[i] / equity for i, q in held.items()}
            sells, buys, decided = {}, {}, t
            for i in sorted(set(target) | set(now)):
                gap = target.get(i, 0.0) - now.get(i, 0.0)
                if i not in target:
                    sells[i] = held[i]
                elif abs(gap) < ex["rebalance_buffer"]:
                    continue
                elif gap < 0:
                    sells[i] = -gap * equity / mark[i]
                else:
                    buys[i] = gap * equity
            res.decisions.append({"t": t, "date": p.dates[t], "target": target, "before": now})
    return res
