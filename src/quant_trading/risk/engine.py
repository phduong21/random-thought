"""Independent risk engine: position sizing, portfolio limits, circuit breakers.

STRATEGY_SPEC section 7 / requirements section 9. Strategies cannot override anything here.
Every entry (signal-time pre-check and next-open final sizing) goes through ``evaluate_entry``.

Sizing (STRATEGY_SPEC 7.2):

    expected_entry_fill = reference * (1 + slippage)
    planned_stop        = expected_entry_fill - stop_distance
    expected_stop_fill  = planned_stop * (1 - slippage)
    loss_per_unit       = fill - stop_fill + fill * fee + stop_fill * fee
    raw_qty             = equity * risk_per_trade_pct / loss_per_unit
    final_qty           = min(raw, position-notional cap, cash cap, gross-exposure cap,
                              open-risk cap), rounded DOWN to the exchange step.

Open risk of an existing position is measured from its entry fill to its fixed stop with the same
estimated costs. A stop is not a guarantee of maximum loss: gaps and slippage can be worse.
"""

from __future__ import annotations

import math
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

from quant_trading.backtest.costs import CostModel
from quant_trading.config import MarketSpec, RiskConfig
from quant_trading.decision.models import ReasonCode, SizingInfo
from quant_trading.risk.base import EntryContext, OpenPositionRisk, RiskCheck

TOL = 1e-9


def round_down(qty: float, step: Decimal) -> float:
    if qty <= 0 or not math.isfinite(qty):
        return 0.0
    q = (Decimal(repr(qty)) / step).to_integral_value(rounding=ROUND_DOWN) * step
    return float(q)


class RiskEngine:
    def __init__(
        self,
        config: RiskConfig,
        costs: CostModel,
        markets: dict[str, MarketSpec],
        initial_equity: float,
    ) -> None:
        if config is None or costs is None or not markets:
            raise ValueError(ReasonCode.INVALID_RISK_CONFIG.value)
        self.cfg = config
        self.costs = costs
        self.markets = markets
        self.cooldown_after_stop_bars = config.cooldown_after_stop_bars
        self.high_water_mark = float(initial_equity)
        self.current_drawdown = 0.0
        self._paused_drawdown = False
        self.breaker_events: list[dict] = []
        self._day_start_equity: float | None = float(initial_equity)
        self._week_start_equity: float | None = float(initial_equity)
        self._loss_limit_hit = False

    # ------------------------------------------------------------------------------------
    # circuit breakers
    # ------------------------------------------------------------------------------------

    @property
    def entries_paused(self) -> bool:
        return self._paused_drawdown or self._loss_limit_hit

    def on_bar_close(self, time: datetime, equity: float) -> None:
        if self.high_water_mark > 0:
            self.current_drawdown = (equity - self.high_water_mark) / self.high_water_mark
        if not self._paused_drawdown and self.current_drawdown <= -self.cfg.max_drawdown_pct:
            self._paused_drawdown = True
            self.breaker_events.append(
                {
                    "time": time.isoformat(),
                    "type": "ENTRY_PAUSED_DRAWDOWN",
                    "equity": equity,
                    "high_water_mark": self.high_water_mark,
                    "drawdown": self.current_drawdown,
                }
            )
        self._check_loss_limits(time, equity)
        if time.hour == 0 and time.minute == 0:  # end of a UTC day
            self.high_water_mark = max(self.high_water_mark, equity)
            self._day_start_equity = equity
            self._loss_limit_hit = False
            if time.weekday() == 0:  # Monday 00:00 UTC
                self._week_start_equity = equity

    def _check_loss_limits(self, time: datetime, equity: float) -> None:
        for limit, start, name in (
            (self.cfg.max_daily_loss_pct, self._day_start_equity, "DAILY_LOSS_LIMIT"),
            (self.cfg.max_weekly_loss_pct, self._week_start_equity, "WEEKLY_LOSS_LIMIT"),
        ):
            if limit is None or not start:
                continue
            if (equity - start) / start <= -limit and not self._loss_limit_hit:
                self._loss_limit_hit = True
                self.breaker_events.append(
                    {"time": time.isoformat(), "type": name, "equity": equity}
                )

    def manual_reset(self, time: datetime, equity: float) -> None:
        """Paper mode only, after the incident was reviewed. Re-bases the high-water mark."""
        self._paused_drawdown = False
        self.high_water_mark = equity
        self.current_drawdown = 0.0
        self.breaker_events.append({"time": time.isoformat(), "type": "MANUAL_RESET"})

    # ------------------------------------------------------------------------------------
    # sizing
    # ------------------------------------------------------------------------------------

    def _loss_per_unit(self, entry_fill: float, stop: float) -> tuple[float, float]:
        stop_fill = self.costs.sell_fill_price(stop)
        fee = self.costs.fee_rate_per_side
        return entry_fill - stop_fill + entry_fill * fee + stop_fill * fee, stop_fill

    def open_risk(self, positions: tuple[OpenPositionRisk, ...]) -> float:
        total = 0.0
        for p in positions:
            lpu, _ = self._loss_per_unit(p.entry_fill_price, p.stop_price)
            total += max(0.0, p.quantity * lpu)
        return total

    def evaluate_entry(self, ctx: EntryContext) -> RiskCheck:
        passed: list[str] = []
        failed: list[ReasonCode] = []
        sizing = SizingInfo(equity_usdt=ctx.equity if math.isfinite(ctx.equity) else None)

        def reject(code: ReasonCode, s: SizingInfo = sizing) -> RiskCheck:
            return RiskCheck(False, None, s, passed, [*failed, code])

        market = self.markets.get(ctx.symbol)
        if market is None:
            return reject(ReasonCode.INVALID_RISK_CONFIG)
        passed.append("risk_config_valid")
        if not ctx.data_valid:
            return reject(ReasonCode.STALE_MARKET_DATA)
        if not (math.isfinite(ctx.reference_price) and ctx.reference_price > 0):
            return reject(ReasonCode.DATA_NOT_READY)
        passed.append("data_valid")
        if self.entries_paused:
            return reject(ReasonCode.DRAWDOWN_CIRCUIT_BREAKER)
        passed.append("circuit_breaker_clear")
        if any(p.symbol == ctx.symbol for p in ctx.open_positions):
            return reject(ReasonCode.POSITION_ALREADY_OPEN)
        if len(ctx.open_positions) + ctx.pending_entries >= self.cfg.max_open_positions:
            return reject(ReasonCode.MAX_OPEN_POSITIONS)
        passed.append("max_open_positions")
        if not (ctx.equity > 0 and math.isfinite(ctx.equity)):
            return reject(ReasonCode.INSUFFICIENT_CASH)

        fill = self.costs.buy_fill_price(ctx.reference_price)
        stop = fill - ctx.stop_distance
        if not (math.isfinite(ctx.stop_distance) and ctx.stop_distance > 0 and 0 < stop < fill):
            return reject(ReasonCode.INVALID_STOP)
        lpu, stop_fill = self._loss_per_unit(fill, stop)
        if not lpu > 0:
            return reject(ReasonCode.INVALID_STOP)
        passed.append("valid_stop")

        fee = self.costs.fee_rate_per_side
        budget = ctx.equity * self.cfg.risk_per_trade_pct
        gross_now = sum(p.quantity * p.mark_price for p in ctx.open_positions)
        open_risk_now = self.open_risk(ctx.open_positions)
        caps = {
            "risk_per_trade": budget / lpu,
            ReasonCode.POSITION_NOTIONAL_LIMIT.value: ctx.equity
            * self.cfg.max_position_notional_pct
            / fill,
            ReasonCode.INSUFFICIENT_CASH.value: max(0.0, ctx.cash) / (fill * (1 + fee)),
            ReasonCode.GROSS_EXPOSURE_LIMIT.value: max(
                0.0, ctx.equity * self.cfg.max_gross_exposure_pct - gross_now
            )
            / fill,
            ReasonCode.OPEN_RISK_LIMIT.value: max(
                0.0, ctx.equity * self.cfg.max_portfolio_open_risk_pct - open_risk_now
            )
            / lpu,
        }
        binding = min(caps, key=lambda k: caps[k])
        raw_final = caps[binding]
        qty = round_down(raw_final, market.qty_step)
        if qty > float(market.max_qty):
            qty = round_down(float(market.max_qty), market.qty_step)
        notional = qty * fill
        sizing = SizingInfo(
            equity_usdt=ctx.equity,
            risk_budget_usdt=budget,
            estimated_loss_per_unit_usdt=lpu,
            quantity=qty,
            notional_usdt=notional,
            estimated_entry_fee_usdt=notional * fee,
            estimated_stop_loss_usdt=qty * lpu,
            binding_constraint=binding,
        )
        if qty <= 0 or qty < float(market.min_qty) or notional < float(market.min_notional):
            code = (
                ReasonCode.BELOW_MIN_NOTIONAL
                if binding == "risk_per_trade"
                else ReasonCode(binding)
            )
            return reject(code, sizing)
        passed.append("min_notional")

        # Step 8: verify all limits after rounding (never round up past a limit).
        checks = [
            (qty * lpu <= budget + TOL, ReasonCode.OPEN_RISK_LIMIT, "risk_per_trade"),
            (
                open_risk_now + qty * lpu
                <= ctx.equity * self.cfg.max_portfolio_open_risk_pct + TOL,
                ReasonCode.OPEN_RISK_LIMIT,
                "portfolio_open_risk",
            ),
            (
                notional <= ctx.equity * self.cfg.max_position_notional_pct + TOL,
                ReasonCode.POSITION_NOTIONAL_LIMIT,
                "position_notional",
            ),
            (
                gross_now + notional <= ctx.equity * self.cfg.max_gross_exposure_pct + TOL,
                ReasonCode.GROSS_EXPOSURE_LIMIT,
                "gross_exposure",
            ),
            (notional * (1 + fee) <= ctx.cash + TOL, ReasonCode.INSUFFICIENT_CASH, "cash"),
        ]
        for ok, code, name in checks:
            if not ok:
                return reject(code, sizing)
            passed.append(name)
        return RiskCheck(True, qty, sizing, passed, [])
