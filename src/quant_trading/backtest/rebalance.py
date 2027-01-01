"""Target-weight portfolio backtester on daily candles (PROGRESS D-12, P16.1).

Timeline of one day whose candle opens at ``t - 1d`` and closes at ``t``:

1. at the open: execute the orders decided at the previous close (sells first, then buys,
   buys scaled down together when cash is short), at the open price with size-dependent
   slippage and the fee;
2. at the close: mark every position at its close (a missing close keeps the last mark), record
   equity, update the drawdown breaker;
3. at a scheduled rebalance close: ask ``weight_fn(t)`` for target weights (it may only read data
   closed at or before ``t``), enforce the per-coin and gross caps, skip changes smaller than the
   buffer, and queue the orders for the next open.

No leverage (cash never goes negative), no shorting. Each window starts in cash; nothing is
closed out at the end (equity is mark-to-market). The breaker sends the portfolio to cash at the
next open and pauses it until the next scheduled rebalance, where it resumes with its peak reset
to the equity at that close (not latched: GĐ 13 showed a latched breaker distorts baskets).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from quant_trading.backtest.costs import CostModel, LiquidityCostModel
from quant_trading.backtest.portfolio import Portfolio
from quant_trading.data.universe_pit import Matrices

DAY = pd.Timedelta(days=1)


@dataclass(frozen=True)
class Target:
    weights: dict[str, float]
    diagnostics: dict[str, Any] = field(default_factory=dict)


WeightFn = Callable[[pd.Timestamp], Target]


@dataclass(frozen=True)
class RebalanceSettings:
    initial_equity: float
    max_weight: float
    max_gross: float
    buffer: float
    min_order_usdt: float
    breaker_drawdown: float | None


@dataclass
class RebalanceResult:
    equity_curve: pd.DataFrame
    weights: pd.DataFrame  # one row per (rebalance close, symbol)
    orders: pd.DataFrame  # executed fills
    rebalances: int
    breaker_events: list[dict[str, Any]]
    portfolio: Portfolio

    @property
    def costs(self) -> float:
        return float(self.portfolio.total_fees + self.portfolio.total_slippage)

    def traded_notional(self) -> float:
        return float(self.orders["notional"].abs().sum()) if len(self.orders) else 0.0


def enforce_caps(
    weights: dict[str, float], max_weight: float, max_gross: float
) -> dict[str, float]:
    w = {s: min(max(float(v), 0.0), max_weight) for s, v in weights.items() if v and v > 0}
    total = sum(w.values())
    if total > max_gross:
        w = {s: v * max_gross / total for s, v in w.items()}
    return w


def run_rebalance(
    m: Matrices,
    adv: pd.DataFrame,
    weight_fn: WeightFn,
    rebalance_closes: pd.DatetimeIndex,
    start: pd.Timestamp,
    end: pd.Timestamp,
    settings: RebalanceSettings,
    costs: LiquidityCostModel,
) -> RebalanceResult:
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    days = m.index[(m.index > start) & (m.index <= end)]
    rebal = set(rebalance_closes)
    pf = Portfolio(settings.initial_equity, CostModel(costs.fee_rate, 0.0))
    opens, closes = m.open, m.close
    pending: dict[str, float] | None = None
    pending_adv: dict[str, float] = {}
    pending_reason = ""
    paused = False
    peak = settings.initial_equity
    curve, wrows, orows, breaker = [], [], [], []
    n_rebal = 0
    for t in days:
        open_time = t - DAY
        if pending is not None:
            orows += _execute(
                pf, pending, pending_adv, opens.loc[t], open_time, settings, costs, pending_reason
            )
            pending = None
        row = closes.loc[t]
        for s in list(pf.positions):
            px = row.get(s)
            if px is not None and math.isfinite(px) and px > 0:
                pf.update_mark(s, float(px))
        eq = pf.equity()
        tripped = False
        if not paused:
            peak = max(peak, eq)
            limit = settings.breaker_drawdown
            if limit is not None and eq <= peak * (1 - limit) and pf.positions:
                paused = tripped = True
                pending, pending_reason = {}, "DRAWDOWN_BREAKER"
                pending_adv = {s: _adv(adv, t, s) for s in pf.positions}
                breaker.append({"time": t.isoformat(), "equity": eq, "peak": peak})
        if t in rebal and t < end and not tripped:
            if paused:
                paused, peak = False, eq
                breaker.append({"time": t.isoformat(), "resumed": True, "equity": eq})
            target = weight_fn(t)
            w = enforce_caps(target.weights, settings.max_weight, settings.max_gross)
            current = {s: p.quantity * pf.mark_of(s) / eq for s, p in pf.positions.items()}
            orders = {}
            for s in sorted(set(w) | set(current)):
                tw, cw = w.get(s, 0.0), current.get(s, 0.0)
                if (tw == 0.0 and cw > 0) or abs(tw - cw) >= settings.buffer:
                    orders[s] = tw
                diag = target.diagnostics.get(s, {})
                wrows.append(
                    {
                        "rebalance_close_utc": t,
                        "symbol": s,
                        "target_weight": tw,
                        "weight_before": cw,
                        "trade": s in orders,
                        **diag,
                    }
                )
            n_rebal += 1
            pending = orders
            pending_adv = {s: _adv(adv, t, s) for s in orders}
            pending_reason = "REBALANCE"
        curve.append(
            {
                "close_time_utc": t,
                "equity": eq,
                "cash": pf.cash,
                "gross_exposure": pf.positions_value(),
                "open_positions": len(pf.positions),
                "entries_paused": paused,
            }
        )
    return RebalanceResult(
        equity_curve=pd.DataFrame(curve),
        weights=pd.DataFrame(wrows),
        orders=pd.DataFrame(orows),
        rebalances=n_rebal,
        breaker_events=breaker,
        portfolio=pf,
    )


def _adv(adv: pd.DataFrame, t: pd.Timestamp, s: str) -> float:
    return float(adv.at[t, s]) if s in adv.columns and t in adv.index else math.nan


def _execute(
    pf: Portfolio,
    targets: dict[str, float],
    adv: dict[str, float],
    open_row: pd.Series,
    time: pd.Timestamp,
    settings: RebalanceSettings,
    costs: LiquidityCostModel,
    reason: str,
) -> list[dict[str, Any]]:
    """Move to ``targets`` (weights of equity at this open); {} means everything to cash."""
    prices = {}
    for s in set(targets) | set(pf.positions):
        px = open_row.get(s)
        if px is not None and math.isfinite(px) and px > 0:
            prices[s] = float(px)
    for s, px in prices.items():
        if s in pf.positions:
            pf.update_mark(s, px)
    eq = pf.equity()
    goal = dict(targets)
    if reason == "DRAWDOWN_BREAKER":
        goal = {s: 0.0 for s in pf.positions}
    out = []
    when = time.to_pydatetime()
    # sells first: they free the cash the buys need
    for s in sorted(goal):
        if s not in prices or s not in pf.positions:
            continue
        held = pf.positions[s].quantity
        want = goal[s] * eq / prices[s]
        qty = held if goal[s] == 0.0 else held - want
        if qty <= 0 or qty * prices[s] < settings.min_order_usdt:
            continue
        rate = costs.slippage_rate(qty * prices[s], adv.get(s))
        fill, _ = pf.sell_partial(s, qty, prices[s], when, slippage_rate=rate, reasons=[reason])
        out.append(_order_row(fill, rate, reason))
    buys = {}
    for s in sorted(goal):
        if s not in prices or goal[s] <= 0:
            continue
        held = pf.positions[s].quantity if s in pf.positions else 0.0
        qty = goal[s] * eq / prices[s] - held
        if qty > 0 and qty * prices[s] >= settings.min_order_usdt:
            buys[s] = qty
    need = 0.0
    rates = {}
    for s, qty in buys.items():
        rates[s] = costs.slippage_rate(qty * prices[s], adv.get(s))
        need += qty * prices[s] * (1 + rates[s]) * (1 + costs.fee_rate)
    scale = min(1.0, pf.cash / need) if need > 0 else 1.0
    for s, qty in buys.items():
        q = qty * scale * (1 - 1e-9)
        if q * prices[s] < settings.min_order_usdt:
            continue
        fill = pf.buy_add(s, q, prices[s], when, slippage_rate=rates[s], reasons=[reason])
        out.append(_order_row(fill, rates[s], reason))
    return out


def _order_row(fill, rate: float, reason: str) -> dict[str, Any]:
    return {
        "time_utc": pd.Timestamp(fill.time),
        "symbol": fill.symbol,
        "side": fill.side,
        "quantity": fill.quantity,
        "reference_price": fill.reference_price,
        "fill_price": fill.fill_price,
        "notional": fill.notional,
        "fee": fill.fee,
        "slippage": fill.slippage,
        "slippage_rate": rate,
        "reason": reason,
    }
