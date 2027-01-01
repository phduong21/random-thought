"""Virtual spot portfolio ledger (requirements 7.3, STRATEGY_SPEC 6.4).

Tracks cash, one long position per symbol, fees, slippage, realized PnL and closed trades.
``reconcile`` checks after every event that

    cash + sum(qty * mark) == initial_cash + realized_net_pnl + unrealized_net_pnl

where unrealized net PnL of an open position is ``qty * mark - (buy_notional + entry_fee)``.
Cash can never become negative (no borrowing) and quantities are never negative (no shorting).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from quant_trading.backtest.costs import CostModel

TOLERANCE_USDT = 1e-6


class AccountingError(RuntimeError):
    pass


@dataclass
class Position:
    symbol: str
    quantity: float
    entry_time: datetime
    entry_reference_price: float
    entry_fill_price: float
    buy_notional: float
    entry_fee: float
    entry_slippage: float
    stop_price: float
    signal_time: datetime | None = None
    entry_bar_open_time: datetime | None = None
    entry_reasons: list[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Fill:
    symbol: str
    side: str  # BUY | SELL
    time: datetime
    reference_price: float
    fill_price: float
    quantity: float
    notional: float
    fee: float
    slippage: float  # |fill - reference| * qty, always >= 0


@dataclass(frozen=True)
class Trade:
    symbol: str
    signal_time: datetime | None
    entry_time: datetime
    exit_time: datetime
    quantity: float
    entry_reference_price: float
    entry_fill_price: float
    exit_reference_price: float
    exit_fill_price: float
    entry_fee: float
    exit_fee: float
    entry_slippage: float
    exit_slippage: float
    gross_pnl: float  # quantity * (exit_reference - entry_reference), before any cost
    net_pnl: float  # sell_notional - exit_fee - buy_notional - entry_fee
    holding_seconds: float
    exit_reasons: tuple[str, ...]
    entry_reasons: tuple[str, ...]
    stop_price: float

    @property
    def fees(self) -> float:
        return self.entry_fee + self.exit_fee

    @property
    def slippage(self) -> float:
        return self.entry_slippage + self.exit_slippage


class Portfolio:
    def __init__(self, initial_cash: float, costs: CostModel) -> None:
        if initial_cash <= 0:
            raise AccountingError("initial cash must be positive")
        self.initial_cash = float(initial_cash)
        self.cash = float(initial_cash)
        self.costs = costs
        self.positions: dict[str, Position] = {}
        self.trades: list[Trade] = []
        self.fills: list[Fill] = []
        self.realized_net_pnl = 0.0
        self.total_fees = 0.0
        self.total_slippage = 0.0
        self.marks: dict[str, float] = {}

    # --- valuation ---------------------------------------------------------------------

    def update_mark(self, symbol: str, price: float) -> None:
        if not price > 0:
            raise AccountingError(f"invalid mark price {price} for {symbol}")
        self.marks[symbol] = float(price)

    def mark_of(self, symbol: str) -> float:
        if symbol in self.marks:
            return self.marks[symbol]
        return self.positions[symbol].entry_fill_price

    def positions_value(self) -> float:
        return sum(p.quantity * self.mark_of(s) for s, p in self.positions.items())

    def equity(self) -> float:
        return self.cash + self.positions_value()

    def gross_exposure(self) -> float:
        return self.positions_value()

    def unrealized_net_pnl(self) -> float:
        return sum(
            p.quantity * self.mark_of(s) - (p.buy_notional + p.entry_fee)
            for s, p in self.positions.items()
        )

    # --- transactions ------------------------------------------------------------------

    def buy(
        self,
        symbol: str,
        quantity: float,
        reference_price: float,
        time: datetime,
        stop_price: float,
        *,
        signal_time: datetime | None = None,
        reasons: list[str] | None = None,
    ) -> Fill:
        if symbol in self.positions:
            raise AccountingError(f"position already open for {symbol} (no pyramiding)")
        if not (quantity > 0 and reference_price > 0):
            raise AccountingError("buy requires positive quantity and price")
        fill_price = self.costs.buy_fill_price(reference_price)
        notional = quantity * fill_price
        fee = self.costs.fee(notional)
        if notional + fee > self.cash + TOLERANCE_USDT:
            raise AccountingError(
                f"insufficient cash: need {notional + fee:.6f}, have {self.cash:.6f}"
            )
        slippage = (fill_price - reference_price) * quantity
        self.cash -= notional + fee
        self.positions[symbol] = Position(
            symbol=symbol,
            quantity=quantity,
            entry_time=time,
            entry_reference_price=reference_price,
            entry_fill_price=fill_price,
            buy_notional=notional,
            entry_fee=fee,
            entry_slippage=slippage,
            stop_price=stop_price,
            signal_time=signal_time,
            entry_reasons=list(reasons or []),
        )
        self.marks.setdefault(symbol, reference_price)
        self.total_fees += fee
        self.total_slippage += slippage
        f = Fill(
            symbol, "BUY", time, reference_price, fill_price, quantity, notional, fee, slippage
        )
        self.fills.append(f)
        self.reconcile()
        return f

    def sell_all(
        self, symbol: str, reference_price: float, time: datetime, reasons: list[str]
    ) -> tuple[Fill, Trade]:
        if symbol not in self.positions:
            raise AccountingError(f"no open position for {symbol}")
        if not reference_price > 0:
            raise AccountingError("sell requires a positive reference price")
        pos = self.positions.pop(symbol)
        fill_price = self.costs.sell_fill_price(reference_price)
        notional = pos.quantity * fill_price
        fee = self.costs.fee(notional)
        slippage = (reference_price - fill_price) * pos.quantity
        self.cash += notional - fee
        net = notional - fee - pos.buy_notional - pos.entry_fee
        gross = pos.quantity * (reference_price - pos.entry_reference_price)
        self.realized_net_pnl += net
        self.total_fees += fee
        self.total_slippage += slippage
        fill = Fill(
            symbol, "SELL", time, reference_price, fill_price, pos.quantity, notional, fee, slippage
        )
        trade = Trade(
            symbol=symbol,
            signal_time=pos.signal_time,
            entry_time=pos.entry_time,
            exit_time=time,
            quantity=pos.quantity,
            entry_reference_price=pos.entry_reference_price,
            entry_fill_price=pos.entry_fill_price,
            exit_reference_price=reference_price,
            exit_fill_price=fill_price,
            entry_fee=pos.entry_fee,
            exit_fee=fee,
            entry_slippage=pos.entry_slippage,
            exit_slippage=slippage,
            gross_pnl=gross,
            net_pnl=net,
            holding_seconds=(time - pos.entry_time).total_seconds(),
            exit_reasons=tuple(reasons),
            entry_reasons=tuple(pos.entry_reasons),
            stop_price=pos.stop_price,
        )
        self.fills.append(fill)
        self.trades.append(trade)
        self.marks[symbol] = reference_price
        self.reconcile()
        return fill, trade

    # --- target-weight portfolio (PROGRESS D-12): add to / trim a position -------------

    def buy_add(
        self,
        symbol: str,
        quantity: float,
        reference_price: float,
        time: datetime,
        *,
        slippage_rate: float | None = None,
        reasons: list[str] | None = None,
    ) -> Fill:
        """Buy, opening a position or adding to it at an average cost (no stop: stop = 0)."""
        if not (quantity > 0 and reference_price > 0):
            raise AccountingError("buy requires positive quantity and price")
        rate = self.costs.slippage_rate_per_side if slippage_rate is None else slippage_rate
        fill_price = reference_price * (1.0 + rate)
        notional = quantity * fill_price
        fee = self.costs.fee(notional)
        if notional + fee > self.cash + TOLERANCE_USDT:
            raise AccountingError(
                f"insufficient cash: need {notional + fee:.6f}, have {self.cash:.6f}"
            )
        slippage = (fill_price - reference_price) * quantity
        self.cash -= notional + fee
        pos = self.positions.get(symbol)
        if pos is None:
            self.positions[symbol] = Position(
                symbol=symbol,
                quantity=quantity,
                entry_time=time,
                entry_reference_price=reference_price,
                entry_fill_price=fill_price,
                buy_notional=notional,
                entry_fee=fee,
                entry_slippage=slippage,
                stop_price=0.0,
                entry_reasons=list(reasons or []),
            )
        else:
            q = pos.quantity + quantity
            pos.entry_reference_price = (
                pos.entry_reference_price * pos.quantity + reference_price * quantity
            ) / q
            pos.quantity = q
            pos.buy_notional += notional
            pos.entry_fee += fee
            pos.entry_slippage += slippage
            pos.entry_fill_price = pos.buy_notional / q
        self.marks.setdefault(symbol, reference_price)
        self.total_fees += fee
        self.total_slippage += slippage
        f = Fill(
            symbol, "BUY", time, reference_price, fill_price, quantity, notional, fee, slippage
        )
        self.fills.append(f)
        self.reconcile()
        return f

    def sell_partial(
        self,
        symbol: str,
        quantity: float,
        reference_price: float,
        time: datetime,
        *,
        slippage_rate: float | None = None,
        reasons: list[str] | None = None,
    ) -> tuple[Fill, Trade]:
        """Sell part (or all) of a position; the sold share of the cost basis is realized."""
        pos = self.positions.get(symbol)
        if pos is None:
            raise AccountingError(f"no open position for {symbol}")
        if not (quantity > 0 and reference_price > 0):
            raise AccountingError("sell requires positive quantity and price")
        if quantity > pos.quantity * (1 + 1e-12):
            raise AccountingError(f"cannot sell {quantity} > held {pos.quantity} (no shorting)")
        full = quantity >= pos.quantity * (1 - 1e-12)
        quantity = pos.quantity if full else quantity
        share = 1.0 if full else quantity / pos.quantity
        rate = self.costs.slippage_rate_per_side if slippage_rate is None else slippage_rate
        fill_price = reference_price * (1.0 - rate)
        notional = quantity * fill_price
        fee = self.costs.fee(notional)
        slippage = (reference_price - fill_price) * quantity
        basis_notional, basis_fee = pos.buy_notional * share, pos.entry_fee * share
        entry_slip = pos.entry_slippage * share
        net = notional - fee - basis_notional - basis_fee
        gross = quantity * (reference_price - pos.entry_reference_price)
        self.cash += notional - fee
        self.realized_net_pnl += net
        self.total_fees += fee
        self.total_slippage += slippage
        if full:
            self.positions.pop(symbol)
        else:
            pos.quantity -= quantity
            pos.buy_notional -= basis_notional
            pos.entry_fee -= basis_fee
            pos.entry_slippage -= entry_slip
        fill = Fill(
            symbol, "SELL", time, reference_price, fill_price, quantity, notional, fee, slippage
        )
        trade = Trade(
            symbol=symbol,
            signal_time=None,
            entry_time=pos.entry_time,
            exit_time=time,
            quantity=quantity,
            entry_reference_price=pos.entry_reference_price,
            entry_fill_price=basis_notional / quantity,
            exit_reference_price=reference_price,
            exit_fill_price=fill_price,
            entry_fee=basis_fee,
            exit_fee=fee,
            entry_slippage=entry_slip,
            exit_slippage=slippage,
            gross_pnl=gross,
            net_pnl=net,
            holding_seconds=(time - pos.entry_time).total_seconds(),
            exit_reasons=tuple(reasons or []),
            entry_reasons=tuple(pos.entry_reasons),
            stop_price=0.0,
        )
        self.fills.append(fill)
        self.trades.append(trade)
        self.marks[symbol] = reference_price
        self.reconcile()
        return fill, trade

    # --- checks ------------------------------------------------------------------------

    def reconcile(self) -> None:
        if self.cash < -TOLERANCE_USDT:
            raise AccountingError(f"negative cash {self.cash}")
        for p in self.positions.values():
            if p.quantity <= 0:
                raise AccountingError(f"non-positive quantity for {p.symbol}")
        lhs = self.cash + self.positions_value()
        rhs = self.initial_cash + self.realized_net_pnl + self.unrealized_net_pnl()
        if abs(lhs - rhs) > TOLERANCE_USDT:
            raise AccountingError(f"equity {lhs} != ledger {rhs}")
        realized_from_trades = sum(t.net_pnl for t in self.trades)
        if abs(realized_from_trades - self.realized_net_pnl) > TOLERANCE_USDT:
            raise AccountingError("trade ledger does not match realized PnL")
        fees_from_fills = sum(f.fee for f in self.fills)
        if abs(fees_from_fills - self.total_fees) > TOLERANCE_USDT:
            raise AccountingError("fills do not match total fees")
