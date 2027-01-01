"""Fees and slippage (STRATEGY_SPEC 6.3-6.4).

Slippage is applied exactly once, to the execution reference price, adversely for each side.
The fee is charged once per executed transaction on the post-slippage notional.

Precision policy (PROGRESS N-19): prices, cash and PnL use float64; quantities are rounded down
to the exchange step with ``Decimal`` in the risk engine. Accounting identities are checked after
every event with an absolute tolerance of 1e-6 USDT.
"""

from __future__ import annotations

from dataclasses import dataclass

from quant_trading.config import CostsConfig


@dataclass(frozen=True)
class CostModel:
    fee_rate_per_side: float
    slippage_rate_per_side: float

    def __post_init__(self) -> None:
        if not (0 <= self.fee_rate_per_side < 0.05 and 0 <= self.slippage_rate_per_side < 0.05):
            raise ValueError("fee/slippage rates must be in [0, 0.05)")

    @classmethod
    def from_config(cls, cfg: CostsConfig, slippage_override: float | None = None) -> CostModel:
        return cls(
            fee_rate_per_side=cfg.fee_rate_per_side,
            slippage_rate_per_side=(
                cfg.slippage_rate_per_side if slippage_override is None else slippage_override
            ),
        )

    def buy_fill_price(self, reference_price: float) -> float:
        return reference_price * (1.0 + self.slippage_rate_per_side)

    def sell_fill_price(self, reference_price: float) -> float:
        return reference_price * (1.0 - self.slippage_rate_per_side)

    def fee(self, notional: float) -> float:
        return notional * self.fee_rate_per_side


@dataclass(frozen=True)
class LiquidityCostModel:
    """Size-dependent costs for the daily portfolio (PROGRESS D-12, P16.2).

    slippage rate = min(base + coefficient * sqrt(order / ADV30), cap) * multiplier, per side;
    fee = fee_rate * post-slippage notional. ADV30 is the 30-day mean USDT quote volume known
    at the decision close. An unknown or non-positive ADV costs the cap.
    """

    fee_rate: float
    base_slippage: float
    impact_coefficient: float
    max_slippage: float
    multiplier: float = 1.0

    def __post_init__(self) -> None:
        if not (0 <= self.fee_rate < 0.05 and 0 <= self.base_slippage <= self.max_slippage):
            raise ValueError("invalid liquidity cost parameters")
        if self.impact_coefficient < 0 or self.multiplier < 1.0:
            raise ValueError("impact coefficient must be >= 0 and multiplier >= 1")

    @classmethod
    def from_config(cls, cfg, *, stress: bool = False) -> LiquidityCostModel:
        return cls(
            cfg.fee_rate,
            cfg.base_slippage,
            cfg.impact_coefficient,
            cfg.max_slippage,
            cfg.stress_multiplier if stress else 1.0,
        )

    def slippage_rate(self, order_notional: float, adv_usdt: float | None) -> float:
        import math

        if adv_usdt is None or not math.isfinite(adv_usdt) or adv_usdt <= 0:
            rate = self.max_slippage
        else:
            impact = self.impact_coefficient * math.sqrt(max(order_notional, 0.0) / adv_usdt)
            rate = min(self.base_slippage + impact, self.max_slippage)
        return rate * self.multiplier

    def fee(self, notional: float) -> float:
        return notional * self.fee_rate
