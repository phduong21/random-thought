"""Chronological development / validation / holdout boundaries (STRATEGY_SPEC 10.4).

``configs/splits.yaml`` freezes the boundaries actually used (so they never drift as new data
arrives). Without it, boundaries are computed from the common time range of *all* datasets
in a manifest (every symbol and timeframe) and rounded down to 00:00 UTC, so the same market
episode is in the same split for BTC/ETH and 1h/4h. A period is the half-open interval of bar
*close* times ``(start, end]``; earlier history may still be used causally for indicator warm-up.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from quant_trading.config import SplitConfig
from quant_trading.data.schema import timeframe_delta

PERIODS = ("development", "validation", "holdout")


@dataclass(frozen=True)
class SplitBoundaries:
    start: pd.Timestamp
    development_end: pd.Timestamp
    validation_end: pd.Timestamp
    end: pd.Timestamp

    def window(self, period: str) -> tuple[pd.Timestamp, pd.Timestamp]:
        if period == "development":
            return self.start, self.development_end
        if period == "validation":
            return self.development_end, self.validation_end
        if period == "holdout":
            return self.validation_end, self.end
        if period == "development+validation":
            return self.start, self.validation_end
        raise ValueError(f"unknown period {period!r}")

    def as_dict(self) -> dict[str, str]:
        return {
            "start": self.start.isoformat(),
            "development_end": self.development_end.isoformat(),
            "validation_end": self.validation_end.isoformat(),
            "end": self.end.isoformat(),
        }


def compute_boundaries(manifest: dict, splits: SplitConfig) -> SplitBoundaries:
    firsts, lasts = [], []
    for e in manifest["entries"]:
        firsts.append(pd.Timestamp(e["first_open_utc"]))
        lasts.append(pd.Timestamp(e["last_open_utc"]) + timeframe_delta(e["timeframe"]))
    start = max(firsts).floor("D")
    end = min(lasts).floor("D")
    if end <= start:
        raise ValueError("datasets have no common time range")
    total = end - start
    dev_end = (start + total * splits.development).floor("D")
    val_end = (start + total * (splits.development + splits.validation)).floor("D")
    return SplitBoundaries(start, dev_end, val_end, end)


def bars_in_window(frame: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> int:
    ct = frame["close_time_utc"]
    return int(((ct > start) & (ct <= end)).sum())
