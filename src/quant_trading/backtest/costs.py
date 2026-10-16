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
