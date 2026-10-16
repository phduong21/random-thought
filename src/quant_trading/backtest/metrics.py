"""Performance and risk metrics (requirements 8.3, STRATEGY_SPEC 10.3).

Definitions (all "net" figures include fees and slippage):
- Bar returns: r_t = E_t / E_{t-1} - 1 on the mark-to-market equity curve at bar closes,
  with E_0 = initial equity. Crypto trades 24/7: bars per year = 8760 (1h) or 2190 (4h).
- Annualized return (CAGR) only when the window is >= 180 days; otherwise null.
- Annualized volatility = std(r, ddof=1) * sqrt(bars_per_year).
- Sharpe = mean(r) / std(r) * sqrt(bars_per_year), risk-free rate = 0.
- Sortino = mean(r) / sqrt(mean(min(r, 0)^2)) * sqrt(bars_per_year), target = 0.
- Max drawdown: largest peak-to-trough decline of the equity curve; duration = longest time
  spent below a previous peak.
- Trade stats use closed round trips and net PnL per trade. Profit factor = sum of net wins /
  |sum of net losses|. Expectancy = mean net PnL per trade. Payoff = avg win / |avg loss|.
- Gross PnL per trade uses reference prices before slippage and fees.
- Exposure = share of bars with at least one open position at the close; turnover = traded
  notional (buys + sells) / initial equity.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
import pandas as pd

from quant_trading.backtest.portfolio import Trade

BARS_PER_YEAR = {"1h": 24 * 365, "4h": 6 * 365, "1d": 365}
MIN_DAYS_FOR_ANNUALIZED = 180


def _f(x: float | None) -> float | None:
    if x is None:
        return None
    x = float(x)
    return x if math.isfinite(x) else None


def bar_returns(equity: pd.Series, initial_equity: float) -> pd.Series:
    prev = equity.shift(1)
    prev.iloc[0] = initial_equity
    return equity / prev - 1.0


def drawdown_series(equity: pd.Series, initial_equity: float) -> pd.Series:
    peak = np.maximum.accumulate(np.maximum(equity.to_numpy(), initial_equity))
    return pd.Series(equity.to_numpy() / peak - 1.0, index=equity.index, name="drawdown")


def max_drawdown_duration(equity: pd.Series, initial_equity: float) -> pd.Timedelta:
    dd = drawdown_series(equity, initial_equity)
    longest = pd.Timedelta(0)
    start = None
    for t, v in dd.items():
        if v < 0 and start is None:
            start = t
        elif v >= 0 and start is not None:
            longest = max(longest, t - start)
            start = None
    if start is not None:
        longest = max(longest, dd.index[-1] - start)
    return longest


def equity_metrics(equity: pd.Series, initial_equity: float, timeframe: str) -> dict:
    if equity.empty:
        return {"bars": 0}
    bpy = BARS_PER_YEAR[timeframe]
    r = bar_returns(equity, initial_equity)
    final = float(equity.iloc[-1])
    # span from the first bar open to the last bar close, in days
    days = (equity.index[-1] - equity.index[0]).total_seconds() / 86400 + 365 / bpy
    net_return = final / initial_equity - 1
    cagr = (final / initial_equity) ** (365 / days) - 1 if days >= MIN_DAYS_FOR_ANNUALIZED else None
    std = r.std(ddof=1)
    downside = math.sqrt(float((np.minimum(r, 0) ** 2).mean()))
    dd = drawdown_series(equity, initial_equity)
    return {
        "bars": int(len(equity)),
        "window_days": _f(days),
        "initial_equity": initial_equity,
        "final_equity": final,
        "net_return": _f(net_return),
        "annualized_return": _f(cagr),
        "annualized_volatility": _f(std * math.sqrt(bpy)),
        "sharpe": _f(r.mean() / std * math.sqrt(bpy)) if std > 0 else None,
        "sortino": _f(r.mean() / downside * math.sqrt(bpy)) if downside > 0 else None,
        "max_drawdown": _f(dd.min()),
        "max_drawdown_duration_days": _f(
            max_drawdown_duration(equity, initial_equity).total_seconds() / 86400
        ),
        "sharpe_assumptions": f"risk-free 0; {bpy} bars/year; bar returns of MTM equity",
    }


def _max_consecutive_losses(pnls: Sequence[float]) -> int:
    best = cur = 0
    for p in pnls:
        cur = cur + 1 if p <= 0 else 0
        best = max(best, cur)
    return best


def trade_metrics(trades: Sequence[Trade], initial_equity: float) -> dict:
    n = len(trades)
    if n == 0:
        return {
            "closed_trades": 0,
            "round_trips": 0,
            "win_rate": None,
            "expectancy_net_usdt": None,
            "profit_factor": None,
            "total_net_pnl": 0.0,
            "total_gross_pnl": 0.0,
            "total_fees": 0.0,
            "total_slippage": 0.0,
        }
    net = np.array([t.net_pnl for t in trades])
    gross = np.array([t.gross_pnl for t in trades])
    fees = sum(t.fees for t in trades)
    slip = sum(t.slippage for t in trades)
    wins, losses = net[net > 0], net[net <= 0]
    hold_h = np.array([t.holding_seconds for t in trades]) / 3600
    gross_profit, gross_loss = float(wins.sum()), float(losses.sum())
    total_net = float(net.sum())
    gross_abs = float(np.abs(gross).sum())
    traded_notional = sum(t.quantity * (t.entry_fill_price + t.exit_fill_price) for t in trades)
    largest = float(net.max())
    return {
        "closed_trades": n,
        "round_trips": n,
        "win_rate": _f(len(wins) / n),
        "avg_win_usdt": _f(wins.mean()) if len(wins) else None,
        "avg_loss_usdt": _f(losses.mean()) if len(losses) else None,
        "median_trade_net_usdt": _f(np.median(net)),
        "payoff_ratio": _f(wins.mean() / abs(losses.mean()))
        if len(wins) and len(losses) and losses.mean() != 0
        else None,
        "gross_profit_net_usdt": gross_profit,
        "gross_loss_net_usdt": gross_loss,
        "profit_factor": _f(gross_profit / abs(gross_loss)) if gross_loss != 0 else None,
        "expectancy_net_usdt": _f(net.mean()),
        "expectancy_net_pct_of_initial": _f(net.mean() / initial_equity),
        "total_net_pnl": total_net,
        "total_gross_pnl": float(gross.sum()),
        "total_fees": float(fees),
        "total_slippage": float(slip),
        "fees_share_of_abs_gross_pnl": _f(fees / gross_abs) if gross_abs else None,
        "slippage_share_of_abs_gross_pnl": _f(slip / gross_abs) if gross_abs else None,
        "avg_holding_hours": _f(hold_h.mean()),
        "median_holding_hours": _f(np.median(hold_h)),
        "max_consecutive_losses": _max_consecutive_losses(net.tolist()),
        "best_trade_net_usdt": largest,
        "worst_trade_net_usdt": float(net.min()),
        "largest_winner_share_of_net_profit": _f(largest / total_net)
        if total_net > 0 and largest > 0
        else None,
        "net_pnl_without_largest_winner": float(total_net - max(largest, 0.0)),
        "turnover_x_initial_equity": _f(traded_notional / initial_equity),
    }


def per_symbol(trades: Sequence[Trade]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for s in sorted({t.symbol for t in trades}):
        ts = [t for t in trades if t.symbol == s]
        out[s] = {
            "closed_trades": len(ts),
            "net_pnl": float(sum(t.net_pnl for t in ts)),
            "win_rate": _f(sum(1 for t in ts if t.net_pnl > 0) / len(ts)),
            "fees": float(sum(t.fees for t in ts)),
        }
    return out


def monthly_returns(equity: pd.Series, initial_equity: float) -> pd.DataFrame:
    if equity.empty:
        return pd.DataFrame(columns=["month", "start_equity", "end_equity", "return"])
    month_end = equity.groupby(equity.index.tz_convert("UTC").strftime("%Y-%m")).last()
    starts = month_end.shift(1)
    starts.iloc[0] = initial_equity
    return pd.DataFrame(
        {
            "month": month_end.index,
            "start_equity": starts.to_numpy(),
            "end_equity": month_end.to_numpy(),
            "return": (month_end / starts - 1).to_numpy(),
        }
    )


def exposure_metrics(curve: pd.DataFrame) -> dict:
    if curve.empty:
        return {"exposure_time_share": None, "avg_gross_exposure_share": None}
    invested = curve["open_positions"] > 0
    return {
        "exposure_time_share": _f(invested.mean()),
        "avg_gross_exposure_share": _f((curve["gross_exposure"] / curve["equity"]).mean()),
    }


def compare_to_benchmarks(
    strategy_equity: pd.Series,
    benchmarks: dict[str, pd.Series],
    initial_equity: float,
    timeframe: str,
) -> dict[str, dict]:
    out = {}
    s = equity_metrics(strategy_equity, initial_equity, timeframe)
    for name, curve in benchmarks.items():
        b = equity_metrics(curve, initial_equity, timeframe)
        out[name] = {
            "net_return": b.get("net_return"),
            "max_drawdown": b.get("max_drawdown"),
            "sharpe": b.get("sharpe"),
            "annualized_volatility": b.get("annualized_volatility"),
            "strategy_minus_benchmark_return": _f(
                (s.get("net_return") or 0) - (b.get("net_return") or 0)
            ),
        }
    return out
