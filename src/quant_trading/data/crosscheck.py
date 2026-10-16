"""Cross-check a native higher-timeframe series against one resampled from a lower timeframe.

Only higher-timeframe buckets whose lower-timeframe bars are all present are compared; incomplete
buckets are counted, never filled.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from quant_trading.data.schema import timeframe_delta


@dataclass
class CrossCheckResult:
    compared: int
    incomplete_buckets: int
    native_without_source: int
    price_mismatches: int
    volume_mismatches: int
    examples: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.price_mismatches == 0 and self.volume_mismatches == 0


def resample_ohlcv(low_tf: pd.DataFrame, low: str, high: str) -> pd.DataFrame:
    step = timeframe_delta(high)
    per_bucket = int(step / timeframe_delta(low))
    df = low_tf.sort_values("open_time_utc")
    bucket = df["open_time_utc"].dt.floor(step)
    g = df.groupby(bucket)
    out = pd.DataFrame(
        {
            "open": g["open"].first(),
            "high": g["high"].max(),
            "low": g["low"].min(),
            "close": g["close"].last(),
            "volume": g["volume"].sum(),
            "n_bars": g.size(),
        }
    )
    out["complete"] = out["n_bars"] == per_bucket
    out.index.name = "open_time_utc"
    return out


def cross_check(
    low_tf: pd.DataFrame,
    native_high: pd.DataFrame,
    low: str,
    high: str,
    *,
    volume_rel_tol: float = 1e-6,
    max_examples: int = 5,
) -> CrossCheckResult:
    res = resample_ohlcv(low_tf, low, high)
    native = native_high.set_index("open_time_utc")[["open", "high", "low", "close", "volume"]]
    joined = native.join(res, how="left", rsuffix="_rs")
    has_src = joined["n_bars"].notna()
    complete = has_src & joined["complete"].fillna(False).astype(bool)
    cmp = joined[complete]
    price_bad = np.zeros(len(cmp), dtype=bool)
    for c in ("open", "high", "low", "close"):
        price_bad |= ~np.isclose(cmp[c], cmp[f"{c}_rs"], rtol=0, atol=1e-9)
    vol_bad = ~np.isclose(cmp["volume"], cmp["volume_rs"], rtol=volume_rel_tol, atol=1e-9)
    bad = cmp[price_bad | vol_bad]
    examples = [
        {"open_time_utc": ts.isoformat(), **{k: float(v) for k, v in row.items()}}
        for ts, row in bad.head(max_examples).iterrows()
    ]
    return CrossCheckResult(
        compared=int(complete.sum()),
        incomplete_buckets=int((has_src & ~complete).sum()),
        native_without_source=int((~has_src).sum()),
        price_mismatches=int(price_bad.sum()),
        volume_mismatches=int(vol_bad.sum()),
        examples=examples,
    )
