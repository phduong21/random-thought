"""Event-driven bar simulator (STRATEGY_SPEC 6.1).

For every bar open time ``ts`` in chronological order, across all symbols sharing one account,
the engine runs these phases explicitly, in this order:

1. OPEN  - fill exit intents created at the previous close (sell at open, adverse slippage).
2. OPEN  - process entry intents created at the previous close: next-bar validity, strategy
           next-open checks, risk sizing with current equity, then buy at open.
3. BAR   - protective stops for every open position, including one entered at this open.
4. CLOSE - mark to market at the close; the risk engine updates drawdown state.
5. CLOSE - close-based exit rules for open positions -> at most one exit intent.
6. CLOSE - entry rules for flat symbols -> at most one entry intent (after risk pre-check).
7.       - persist decisions, order events and the equity row.

Exactly one decision is recorded per symbol per bar inside the evaluation window, keyed by an
idempotency key; a duplicate key is a bug and raises.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.execution import check_stop, is_expected_next_bar
from quant_trading.backtest.portfolio import Fill, Portfolio, Trade
from quant_trading.data.schema import timeframe_delta
from quant_trading.decision.models import (
    Action,
    DataInfo,
    Decision,
    EntryInfo,
    OrderEvent,
    PositionState,
    ReasonCode,
    RiskInfo,
    SizingInfo,
    StrategyRef,
    clean_float,
    idempotency_key,
    transition,
)
from quant_trading.risk.base import EntryContext, OpenPositionRisk, RiskCheck, RiskManager
from quant_trading.strategies.base import Strategy


class DuplicateDecisionError(RuntimeError):
    pass


@dataclass(frozen=True)
class EngineConfig:
    account: str
    initial_equity: float
    mode: str = "BACKTEST"
    # Decisions/trading happen only for bars whose close time is in (start, end].
    start: pd.Timestamp | None = None
    end: pd.Timestamp | None = None
    # Backtests close open positions at the end of the window; paper mode keeps them open.
    close_out_at_end: bool = True


@dataclass
class _PendingEntry:
    expected_open: pd.Timestamp
    segment_id: int
    signal_row: dict[str, Any]
    decision_id: str
    stop_distance: float


@dataclass
class _PendingExit:
    expected_open: pd.Timestamp
    decision_id: str
    reasons: list[ReasonCode]


@dataclass
class _Book:
    state: PositionState = PositionState.FLAT
    pending_entry: _PendingEntry | None = None
    pending_exit: _PendingExit | None = None
    cooldown_until_close: pd.Timestamp | None = None
    holding_bars: int = 0


@dataclass
class BacktestResult:
    decisions: list[Decision]
    orders: list[OrderEvent]
    trades: list[Trade]
    fills: list[Fill]
    equity_curve: pd.DataFrame
    events: list[tuple[str, pd.Timestamp, str]]
    invalidations: list[dict]
    block_counts: Counter
    initial_equity: float
    final_equity: float
    warnings: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.invalidations


class BacktestEngine:
    def __init__(
        self,
        strategy: Strategy,
        risk: RiskManager,
        costs: CostModel,
        config: EngineConfig,
    ) -> None:
        self.strategy = strategy
        self.risk = risk
        self.costs = costs
        self.cfg = config
        self.tf = timeframe_delta(strategy.timeframe)
        self.portfolio = Portfolio(config.initial_equity, costs)
        self.decisions: list[Decision] = []
        self.orders: list[OrderEvent] = []
        self.events: list[tuple[str, pd.Timestamp, str]] = []
        self.invalidations: list[dict] = []
        self.block_counts: Counter = Counter()
        self._keys: set[str] = set()
        self._order_seq = 0
        self._ref = StrategyRef(
            name=strategy.name, version=strategy.version, config_hash=strategy.config_hash
        )

    # ------------------------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------------------------

    def _in_window(self, close_time: pd.Timestamp) -> bool:
        if self.cfg.start is not None and close_time <= self.cfg.start:
            return False
        return not (self.cfg.end is not None and close_time > self.cfg.end)

    def _features(self, row: dict[str, Any]) -> dict[str, float | None]:
        out = {"open": row["open"], "high": row["high"], "low": row["low"], "close": row["close"]}
        out.update({k: row.get(k) for k in self.strategy.feature_names})
        return {k: clean_float(v) for k, v in out.items()}

    def _order(
        self,
        *,
        symbol: str,
        side: str,
        status: str,
        time: pd.Timestamp,
        reasons: list[ReasonCode],
        decision_id: str | None,
        fill: Fill | None = None,
    ) -> None:
        self._order_seq += 1
        self.orders.append(
            OrderEvent(
                order_id=f"{self.cfg.account}-{self._order_seq:07d}",
                decision_id=decision_id,
                mode=self.cfg.mode,
                account=self.cfg.account,
                symbol=symbol,
                timeframe=self.strategy.timeframe,
                side=side,
                status=status,
                event_time_utc=time.to_pydatetime(),
                reason_codes=reasons,
                reference_price=fill.reference_price if fill else None,
                fill_price=fill.fill_price if fill else None,
                quantity=fill.quantity if fill else None,
                notional_usdt=fill.notional if fill else None,
                fee_usdt=fill.fee if fill else None,
                slippage_usdt=fill.slippage if fill else None,
            )
        )

    def _open_risk(self) -> tuple[OpenPositionRisk, ...]:
        return tuple(
            OpenPositionRisk(
                symbol=s,
                quantity=p.quantity,
                mark_price=self.portfolio.mark_of(s),
                entry_fill_price=p.entry_fill_price,
                stop_price=p.stop_price,
            )
            for s, p in self.portfolio.positions.items()
        )

    def _record(
        self,
        *,
        symbol: str,
        row: dict[str, Any],
        action: Action,
        state_before: PositionState,
        reasons: list[ReasonCode],
        execution_status: str = "NOT_APPLICABLE",
        rule_results: dict[str, bool | None] | None = None,
        risk: RiskInfo | None = None,
        entry: EntryInfo | None = None,
        stop: float | None = None,
        sizing: SizingInfo | None = None,
        data_status: str = "VALID",
        warnings: list[str] | None = None,
    ) -> Decision:
        close_time: pd.Timestamp = row["close_time_utc"]
        key = idempotency_key(
            mode=self.cfg.mode,
            account=self.cfg.account,
            symbol=symbol,
            timeframe=self.strategy.timeframe,
            candle_close_utc=close_time.to_pydatetime(),
            strategy_name=self.strategy.name,
            strategy_version=self.strategy.version,
            config_hash=self.strategy.config_hash,
        )
        if key in self._keys:
            raise DuplicateDecisionError(
                f"{ReasonCode.DUPLICATE_IDEMPOTENCY_KEY}: {symbol} {close_time}"
            )
        self._keys.add(key)
        d = Decision(
            decision_id=key[:24],
            idempotency_key=key,
            mode=self.cfg.mode,
            account=self.cfg.account,
            generated_at_utc=close_time.to_pydatetime(),
            signal_candle_close_utc=close_time.to_pydatetime(),
            symbol=symbol,
            timeframe=self.strategy.timeframe,
            strategy=self._ref,
            action=action,
            execution_status=execution_status,
            position_state_before=state_before,
            reason_codes=reasons,
            rule_results=rule_results or {},
            features=self._features(row),
            entry=entry,
            stop_loss_price=clean_float(stop),
            position_sizing=sizing,
            risk=risk or RiskInfo(status="NOT_EVALUATED"),
            data=DataInfo(quality_status=data_status, last_candle_final=True),
            warnings=warnings or [],
        )
        self.decisions.append(d)
        return d

    def _set_state(self, book: _Book, new: PositionState) -> None:
        book.state = transition(book.state, new)

    def _flat_after_exit(self, book: _Book) -> None:
        if self.risk.entries_paused:
            self._set_state(book, PositionState.ENTRY_PAUSED)

    # ------------------------------------------------------------------------------------
    # main loop
    # ------------------------------------------------------------------------------------

    def run(self, frames: dict[str, pd.DataFrame]) -> BacktestResult:
        symbols = sorted(frames)
        rows: dict[str, dict[pd.Timestamp, dict[str, Any]]] = {}
        for s in symbols:
            f = frames[s].sort_values("open_time_utc")
            rows[s] = {r["open_time_utc"]: r for r in f.to_dict("records")}
        timeline = sorted(set().union(*[set(r) for r in rows.values()]))
        books = {s: _Book() for s in symbols}
        equity_rows: list[dict[str, Any]] = []
        last_rows: dict[str, dict[str, Any]] = {}

        for ts in timeline:
            close_ts = ts + self.tf
            if self.cfg.end is not None and close_ts > self.cfg.end:
                break  # nothing after the evaluation window may influence the run
            if self.cfg.start is not None and close_ts <= self.cfg.start:
                continue  # before the window: no positions, orders or decisions can exist
            bars = {s: rows[s][ts] for s in symbols if ts in rows[s]}
            active = self._in_window(close_ts)

            # Phase 1: exit intents at open -------------------------------------------
            for s in symbols:
                b = books[s]
                if b.pending_exit is None or s not in bars:
                    continue
                row = bars[s]
                reasons = list(b.pending_exit.reasons)
                if row["open_time_utc"] != b.pending_exit.expected_open:
                    reasons.append(ReasonCode.EXIT_DELAYED_DATA_GAP)
                    self.invalidations.append(
                        {
                            "symbol": s,
                            "expected_open": b.pending_exit.expected_open.isoformat(),
                            "filled_open": ts.isoformat(),
                            "reason": "pending exit met a data gap (backtest segment invalid)",
                        }
                    )
                fill, _ = self.portfolio.sell_all(s, row["open"], ts.to_pydatetime(), reasons)
                self._order(
                    symbol=s,
                    side="SELL",
                    status="FILLED",
                    time=ts,
                    reasons=reasons,
                    decision_id=b.pending_exit.decision_id,
                    fill=fill,
                )
                self.events.append(("EXIT_FILL_AT_OPEN", ts, s))
                b.pending_exit = None
                self._set_state(b, PositionState.FLAT)
                self._flat_after_exit(b)

            # Phase 2: entry intents at open ------------------------------------------
            for s in symbols:
                b = books[s]
                pe = b.pending_entry
                if pe is None or ts < pe.expected_open:
                    continue
                b.pending_entry = None
                row = bars.get(s)
                reason: ReasonCode | None = None
                if row is None or not is_expected_next_bar(
                    row["open_time_utc"], pe.expected_open, row["segment_id"], pe.segment_id
                ):
                    reason = ReasonCode.ENTRY_CANCELLED_DATA_GAP
                else:
                    oc = self.strategy.check_entry_at_open(pe.signal_row, row["open"])
                    if not oc.ok:
                        reason = oc.reason
                if reason is not None:
                    self._cancel_entry(s, b, ts, [reason], pe.decision_id)
                    continue
                for hs in self.portfolio.positions:
                    if hs in bars:
                        self.portfolio.update_mark(hs, bars[hs]["open"])
                check = self.risk.evaluate_entry(
                    EntryContext(
                        symbol=s,
                        time=ts.to_pydatetime(),
                        phase="NEXT_OPEN",
                        reference_price=row["open"],
                        stop_distance=pe.stop_distance,
                        equity=self.portfolio.equity(),
                        cash=self.portfolio.cash,
                        open_positions=self._open_risk(),
                        pending_entries=sum(
                            1 for o in symbols if o != s and books[o].pending_entry is not None
                        ),
                    )
                )
                if not check.approved or not check.quantity:
                    self.block_counts.update(c.value for c in check.checks_failed)
                    self._cancel_entry(s, b, ts, list(check.checks_failed), pe.decision_id)
                    continue
                fill_px = self.costs.buy_fill_price(row["open"])
                stop = fill_px - pe.stop_distance
                if not (0 < stop < fill_px):
                    self.block_counts.update([ReasonCode.INVALID_STOP.value])
                    self._cancel_entry(s, b, ts, [ReasonCode.INVALID_STOP], pe.decision_id)
                    continue
                fill = self.portfolio.buy(
                    s,
                    check.quantity,
                    row["open"],
                    ts.to_pydatetime(),
                    stop,
                    signal_time=pe.signal_row["close_time_utc"].to_pydatetime(),
                    reasons=[ReasonCode.ENTRY_PENDING.value],
                )
                self._order(
                    symbol=s,
                    side="BUY",
                    status="FILLED",
                    time=ts,
                    reasons=[ReasonCode.ENTRY_PENDING],
                    decision_id=pe.decision_id,
                    fill=fill,
                )
                self.events.append(("ENTRY_FILL_AT_OPEN", ts, s))
                self._set_state(b, PositionState.OPEN)
                b.holding_bars = 0

            # Phase 3: protective stops during the bar --------------------------------
            stopped: dict[str, ReasonCode] = {}
            for s in symbols:
                if s not in bars or s not in self.portfolio.positions:
                    continue
                row = bars[s]
                pos = self.portfolio.positions[s]
                res = check_stop(row["open"], row["low"], pos.stop_price)
                if not res.triggered:
                    continue
                fill, _ = self.portfolio.sell_all(
                    s, res.reference_price, ts.to_pydatetime(), [res.reason.value]
                )
                self._order(
                    symbol=s,
                    side="SELL",
                    status="FILLED",
                    time=ts,
                    reasons=[res.reason],
                    decision_id=None,
                    fill=fill,
                )
                self.events.append(("STOP_FILL", ts, s))
                b = books[s]
                self._set_state(b, PositionState.COOLDOWN)
                b.cooldown_until_close = row["close_time_utc"] + (
                    self.risk.cooldown_after_stop_bars * self.tf
                )
                stopped[s] = res.reason

            # Phase 4: mark to market at close; risk state --------------------------------
            for s, row in bars.items():
                self.portfolio.update_mark(s, row["close"])
                last_rows[s] = row
            self.portfolio.reconcile()
            self.risk.on_bar_close(close_ts.to_pydatetime(), self.portfolio.equity())
            self.events.append(("MARK_AT_CLOSE", ts, "*"))

            # Phase 5: close-based exits / stop decisions --------------------------------
            for s in symbols:
                if s not in bars:
                    continue
                row = bars[s]
                b = books[s]
                if s in stopped:
                    if active:
                        self._record(
                            symbol=s,
                            row=row,
                            action=Action.EXIT_LONG,
                            state_before=PositionState.OPEN,
                            reasons=[stopped[s]],
                            execution_status="STOP_TRIGGERED",
                        )
                    continue
                if b.state != PositionState.OPEN:
                    continue
                b.holding_bars += 1
                ev = self.strategy.evaluate_exit(row, b.holding_bars)
                if ev.exit and active:
                    d = self._record(
                        symbol=s,
                        row=row,
                        action=Action.EXIT_LONG,
                        state_before=PositionState.OPEN,
                        reasons=ev.reasons,
                        execution_status="PENDING_NEXT_OPEN",
                        rule_results=ev.rule_results,
                        stop=self.portfolio.positions[s].stop_price,
                    )
                    b.pending_exit = _PendingExit(ts + self.tf, d.decision_id, ev.reasons)
                    self._set_state(b, PositionState.EXIT_PENDING)
                    self.events.append(("EXIT_INTENT_AT_CLOSE", ts, s))
                elif active:
                    self._record(
                        symbol=s,
                        row=row,
                        action=Action.HOLD,
                        state_before=PositionState.OPEN,
                        reasons=[ReasonCode.POSITION_HELD],
                        rule_results=ev.rule_results,
                        stop=self.portfolio.positions[s].stop_price,
                    )

            # Phase 6: entry evaluation for flat symbols -----------------------------------
            for s in symbols:
                if s not in bars or s in stopped:
                    continue
                b = books[s]
                row = bars[s]
                if b.state in (PositionState.OPEN, PositionState.EXIT_PENDING):
                    continue
                if (
                    b.state == PositionState.COOLDOWN
                    and row["close_time_utc"] > b.cooldown_until_close
                ):
                    self._set_state(b, PositionState.FLAT)
                if b.state == PositionState.FLAT and self.risk.entries_paused:
                    self._set_state(b, PositionState.ENTRY_PAUSED)
                if not active:
                    continue
                self._evaluate_entry(s, b, row, books, symbols)

            # Phase 7: equity row --------------------------------------------------------
            if active:
                equity_rows.append(
                    {
                        "close_time_utc": close_ts,
                        "equity": self.portfolio.equity(),
                        "cash": self.portfolio.cash,
                        "gross_exposure": self.portfolio.gross_exposure(),
                        "open_positions": len(self.portfolio.positions),
                        "entries_paused": self.risk.entries_paused,
                    }
                )

        if self.cfg.close_out_at_end:
            self._close_out(books, last_rows)
        self.books = books
        curve = pd.DataFrame(equity_rows)
        return BacktestResult(
            decisions=self.decisions,
            orders=self.orders,
            trades=list(self.portfolio.trades),
            fills=list(self.portfolio.fills),
            equity_curve=curve,
            events=self.events,
            invalidations=self.invalidations,
            block_counts=self.block_counts,
            initial_equity=self.cfg.initial_equity,
            final_equity=self.portfolio.equity(),
        )

    # ------------------------------------------------------------------------------------

    def _cancel_entry(
        self,
        s: str,
        b: _Book,
        ts: pd.Timestamp,
        reasons: list[ReasonCode],
        decision_id: str,
    ) -> None:
        self._order(
            symbol=s,
            side="BUY",
            status="CANCELLED",
            time=ts,
            reasons=reasons or [ReasonCode.DATA_NOT_READY],
            decision_id=decision_id,
        )
        self.events.append(("ENTRY_CANCELLED", ts, s))
        self._set_state(b, PositionState.FLAT)
        self._flat_after_exit(b)

    def _evaluate_entry(
        self,
        s: str,
        b: _Book,
        row: dict[str, Any],
        books: dict[str, _Book],
        symbols: list[str],
    ) -> None:
        state = b.state
        blocker: ReasonCode | None = None
        data_status = "VALID"
        if state == PositionState.COOLDOWN:
            blocker = ReasonCode.COOLDOWN_ACTIVE
        elif state == PositionState.ENTRY_PAUSED:
            blocker = ReasonCode.DRAWDOWN_CIRCUIT_BREAKER
        elif not row["features_ready"]:
            self._record(
                symbol=s,
                row=row,
                action=Action.NO_TRADE,
                state_before=state,
                reasons=[ReasonCode.INDICATOR_WARMUP],
                data_status="WARMUP",
            )
            return
        elif row["after_gap"]:
            blocker = ReasonCode.DATA_GAP
            data_status = "GAP_BEFORE_BAR"
        if blocker is not None:
            # Rules are evaluated for diagnostics only (never acted on), so that blocked
            # *candidate* entries can be counted per gate (requirements 8.3).
            diag = self.strategy.evaluate_entry(row) if row["features_ready"] else None
            is_candidate = diag is not None and diag.candidate
            if is_candidate:
                self.block_counts.update([blocker.value])
            self._record(
                symbol=s,
                row=row,
                action=Action.NO_TRADE,
                state_before=state,
                reasons=[*diag.reasons, blocker] if is_candidate else [blocker],
                rule_results=diag.rule_results if diag is not None else None,
                data_status=data_status if row["features_ready"] else "WARMUP",
            )
            return
        ev = self.strategy.evaluate_entry(row)
        if not ev.candidate:
            self._record(
                symbol=s,
                row=row,
                action=Action.NO_TRADE,
                state_before=state,
                reasons=[ReasonCode.NO_ENTRY_SETUP],
                rule_results=ev.rule_results,
            )
            return
        if self.cfg.end is not None and row["close_time_utc"] >= self.cfg.end:
            # No executable next bar inside the evaluation window.
            self._record(
                symbol=s,
                row=row,
                action=Action.NO_TRADE,
                state_before=state,
                reasons=[*ev.reasons, ReasonCode.DATA_NOT_READY],
                rule_results=ev.rule_results,
                warnings=["entry setup on the last bar of the evaluation window"],
            )
            return
        stop_distance = self.strategy.stop_distance(row)
        check: RiskCheck = self.risk.evaluate_entry(
            EntryContext(
                symbol=s,
                time=row["close_time_utc"].to_pydatetime(),
                phase="SIGNAL_CLOSE",
                reference_price=row["close"],
                stop_distance=stop_distance,
                equity=self.portfolio.equity(),
                cash=self.portfolio.cash,
                open_positions=self._open_risk(),
                pending_entries=sum(1 for o in symbols if books[o].pending_entry is not None),
            )
        )
        risk_info = RiskInfo(
            status="APPROVED" if check.approved else "REJECTED",
            checks_passed=check.checks_passed,
            checks_failed=[c.value for c in check.checks_failed],
        )
        if not check.approved:
            self.block_counts.update(c.value for c in check.checks_failed)
            self._record(
                symbol=s,
                row=row,
                action=Action.NO_TRADE,
                state_before=state,
                reasons=[*ev.reasons, *check.checks_failed],
                rule_results=ev.rule_results,
                risk=risk_info,
                sizing=check.sizing,
            )
            return
        est_fill = self.costs.buy_fill_price(row["close"])
        d = self._record(
            symbol=s,
            row=row,
            action=Action.ENTER_LONG,
            state_before=state,
            reasons=ev.reasons,
            execution_status="PENDING_NEXT_OPEN",
            rule_results=ev.rule_results,
            risk=risk_info,
            entry=EntryInfo(reference_price=row["close"], estimated_fill_price=est_fill),
            stop=est_fill - stop_distance,
            sizing=check.sizing,
        )
        b.pending_entry = _PendingEntry(
            expected_open=row["open_time_utc"] + self.tf,
            segment_id=int(row["segment_id"]),
            signal_row=dict(row),
            decision_id=d.decision_id,
            stop_distance=stop_distance,
        )
        self._set_state(b, PositionState.ENTRY_PENDING)
        self.events.append(("ENTRY_INTENT_AT_CLOSE", row["open_time_utc"], s))

    def _close_out(self, books: dict[str, _Book], last_rows: dict[str, dict[str, Any]]) -> None:
        """End of window: cancel pending entries; close open positions at the last close."""
        for s, b in books.items():
            if b.pending_entry is not None:
                ts = b.pending_entry.expected_open
                self._order(
                    symbol=s,
                    side="BUY",
                    status="CANCELLED",
                    time=ts,
                    reasons=[ReasonCode.END_OF_DATA],
                    decision_id=b.pending_entry.decision_id,
                )
                b.pending_entry = None
            if s in self.portfolio.positions:
                row = last_rows[s]
                reasons = [ReasonCode.END_OF_DATA.value]
                close_time = row["close_time_utc"]
                fill, _ = self.portfolio.sell_all(
                    s, row["close"], close_time.to_pydatetime(), reasons
                )
                self._order(
                    symbol=s,
                    side="SELL",
                    status="FILLED",
                    time=close_time,
                    reasons=[ReasonCode.END_OF_DATA],
                    decision_id=None,
                    fill=fill,
                )
                b.pending_exit = None


def to_frame(records: list[Any]) -> pd.DataFrame:
    """Convert decisions/orders/trades to a DataFrame for export."""
    if not records:
        return pd.DataFrame()
    first = records[0]
    if hasattr(first, "to_record"):
        return pd.DataFrame([r.to_record() for r in records])
    if hasattr(first, "model_dump"):
        return pd.DataFrame([r.model_dump(mode="json") for r in records])
    return pd.DataFrame([r.__dict__ for r in records])


__all__ = ["BacktestEngine", "BacktestResult", "DuplicateDecisionError", "EngineConfig", "to_frame"]
