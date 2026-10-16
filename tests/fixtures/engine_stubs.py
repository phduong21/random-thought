"""Scripted strategy / risk stubs for engine tests (no real trading rules)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pandas as pd

from quant_trading.decision.models import ReasonCode, SizingInfo
from quant_trading.risk.base import EntryContext, RiskCheck
from quant_trading.strategies.base import EntryEvaluation, ExitEvaluation, OpenCheck

T0 = datetime(2024, 1, 1, tzinfo=UTC)
H = timedelta(hours=1)


def frame(ohlc, start=T0, step=H, segment=None, skip=()):
    """ohlc: list of (open, high, low, close). ``skip`` = indices to drop (missing bars)."""
    rows = []
    for i, (o, h, lo, c) in enumerate(ohlc):
        if i in skip:
            continue
        ot = pd.Timestamp(start + i * step)
        rows.append(
            {
                "open_time_utc": ot,
                "close_time_utc": ot + pd.Timedelta(step),
                "open": float(o),
                "high": float(h),
                "low": float(lo),
                "close": float(c),
                "volume": 1.0,
                "segment_id": 0 if segment is None else segment[i],
                "bar_in_segment": i,
                "features_ready": True,
                "after_gap": False,
            }
        )
    df = pd.DataFrame(rows)
    gap = df["open_time_utc"].diff() > pd.Timedelta(step)
    df["after_gap"] = gap.fillna(False).astype(bool)
    return df


def flat(n, price=100.0):
    return [(price, price + 1, price - 1, price)] * n


class ScriptedStrategy:
    """Entry candidate at the listed bar indices (by open time), exit intents likewise."""

    name = "scripted"
    version = "0.0.1"
    timeframe = "1h"
    config_hash = "stub"

    def __init__(self, entries=(), exits=(), stop_distance=5.0, open_check=None, start=T0):
        self.entries = {pd.Timestamp(start + i * H) for i in entries}
        self.exits = {pd.Timestamp(start + i * H) for i in exits}
        self._stop = stop_distance
        self.open_check = open_check

    @property
    def feature_names(self):
        return []

    def evaluate_entry(self, row):
        hit = row["open_time_utc"] in self.entries
        return EntryEvaluation(
            hit, {"scripted": hit}, [ReasonCode.CLOSE_BREAKOUT_CONFIRMED] if hit else []
        )

    def check_entry_at_open(self, signal_row, next_open):
        if self.open_check is not None:
            return self.open_check(signal_row, next_open)
        return OpenCheck(True)

    def stop_distance(self, row):
        return self._stop

    def evaluate_exit(self, row, holding_bars):
        hit = row["open_time_utc"] in self.exits
        return ExitEvaluation(hit, [ReasonCode.DONCHIAN_EXIT] if hit else [], {"scripted": hit})


class FixedRisk:
    """Approves every entry with a fixed quantity; records contexts it saw."""

    def __init__(self, qty=1.0, cooldown=3, paused=False, reject=None):
        self.qty = qty
        self.cooldown_after_stop_bars = cooldown
        self._paused = paused
        self.reject = reject
        self.contexts: list[EntryContext] = []
        self.closes = []

    def evaluate_entry(self, ctx):
        self.contexts.append(ctx)
        if self.reject is not None:
            return RiskCheck(False, None, SizingInfo(), [], [self.reject])
        return RiskCheck(True, self.qty, SizingInfo(quantity=self.qty), ["stub"], [])

    def on_bar_close(self, time, equity):
        self.closes.append((time, equity))

    @property
    def entries_paused(self):
        return self._paused
