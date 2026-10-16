"""Candle data-quality validation and the gap/exclusion policy.

``validate_candles`` measures defects without modifying data. ``assess_dataset`` applies the
configured policy (requirements 5.3/5.4, STRATEGY_SPEC 3.1):

- structural defects (duplicates, out-of-order rows, misaligned timestamps, wrong close time,
  non-final rows, non-finite/non-positive prices, negative volume, OHLC violations) reject the
  dataset;
- missing bars are never filled; each gap becomes an explicit excluded range; too many missing
  bars reject the dataset; gaps longer than ``segment_split_gap_hours`` split the series into
  independent segments that each need a fresh indicator warm-up.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from quant_trading.config import QualityConfig
from quant_trading.data.schema import PRICE_COLUMNS, timeframe_delta, timeframe_ms


@dataclass(frozen=True)
class Gap:
    first_missing_open: pd.Timestamp
    last_missing_open: pd.Timestamp
    missing_bars: int

    def as_dict(self) -> dict:
        return {
            "first_missing_open": self.first_missing_open.isoformat(),
            "last_missing_open": self.last_missing_open.isoformat(),
            "missing_bars": self.missing_bars,
        }


@dataclass
class QualityReport:
    exchange: str | None
    symbol: str | None
    timeframe: str
    n_rows: int
    first_open: pd.Timestamp | None
    last_open: pd.Timestamp | None
    expected_bars: int
    missing_bars: int
    gaps: list[Gap]
    duplicate_rows: int
    out_of_order_rows: int
    misaligned_rows: int
    bad_close_time_rows: int
    non_final_rows: int
    nonfinite_rows: int
    nonpositive_price_rows: int
    negative_volume_rows: int
    ohlc_violation_rows: int
    zero_volume_rows: int
    extreme_range_rows: int
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def structurally_valid(self) -> bool:
        return not self.errors

    @property
    def missing_fraction(self) -> float:
        return self.missing_bars / self.expected_bars if self.expected_bars else 0.0

    def as_dict(self) -> dict:
        d = asdict(self)
        d["first_open"] = self.first_open.isoformat() if self.first_open is not None else None
        d["last_open"] = self.last_open.isoformat() if self.last_open is not None else None
        d["gaps"] = [g.as_dict() for g in self.gaps]
        d["missing_fraction"] = self.missing_fraction
        return d


def _single(df: pd.DataFrame, col: str) -> str | None:
    vals = df[col].dropna().unique() if col in df else []
    return str(vals[0]) if len(vals) == 1 else None


def validate_candles(
    df: pd.DataFrame, timeframe: str, *, suspicious_range_fraction: float = 0.25
) -> QualityReport:
    tf_ms = timeframe_ms(timeframe)
    tf = timeframe_delta(timeframe)
    n = len(df)
    errors: list[str] = []
    warnings: list[str] = []

    opens = df["open_time_utc"]
    open_ms = opens.dt.tz_convert("UTC").astype("datetime64[ms, UTC]").astype("int64").to_numpy()

    duplicate_rows = int(opens.duplicated().sum())
    out_of_order_rows = int((np.diff(open_ms) < 0).sum()) if n > 1 else 0
    misaligned_rows = int((open_ms % tf_ms != 0).sum())
    bad_close_time_rows = int((df["close_time_utc"] - opens != tf).sum())
    non_final_rows = int((~df["is_final"].astype(bool)).sum())

    market = df[[*PRICE_COLUMNS, "volume"]].to_numpy(dtype="float64")
    finite = np.isfinite(market).all(axis=1)
    nonfinite_rows = int((~finite).sum())
    o, h, low, c, v = (market[:, i] for i in range(5))
    with np.errstate(invalid="ignore"):
        nonpositive_price_rows = int(
            ((market[:, :4] <= 0) & np.isfinite(market[:, :4])).any(axis=1).sum()
        )
        negative_volume_rows = int((v < 0).sum())
        ohlc_bad = (h < np.maximum(o, c)) | (low > np.minimum(o, c)) | (h < low)
        ohlc_violation_rows = int((ohlc_bad & finite).sum())
        zero_volume_rows = int((v == 0).sum())
        extreme = ((h - low) / low > suspicious_range_fraction) & finite & (low > 0)
        extreme_range_rows = int(extreme.sum())

    uniq = np.unique(open_ms[open_ms % tf_ms == 0])
    gaps: list[Gap] = []
    if len(uniq):
        first_ms, last_ms = int(uniq[0]), int(uniq[-1])
        expected = (last_ms - first_ms) // tf_ms + 1
        missing = expected - len(uniq)
        steps = np.diff(uniq)
        for idx in np.nonzero(steps > tf_ms)[0]:
            start = int(uniq[idx]) + tf_ms
            k = int(steps[idx] // tf_ms) - 1
            gaps.append(
                Gap(
                    first_missing_open=pd.Timestamp(start, unit="ms", tz="UTC"),
                    last_missing_open=pd.Timestamp(start + (k - 1) * tf_ms, unit="ms", tz="UTC"),
                    missing_bars=k,
                )
            )
        first_open = pd.Timestamp(first_ms, unit="ms", tz="UTC")
        last_open = pd.Timestamp(last_ms, unit="ms", tz="UTC")
    else:
        expected = missing = 0
        first_open = last_open = None

    for name, count in [
        ("duplicate timestamps", duplicate_rows),
        ("out-of-order rows", out_of_order_rows),
        ("timestamps not aligned to timeframe", misaligned_rows),
        ("close_time != open_time + timeframe", bad_close_time_rows),
        ("non-final candles", non_final_rows),
        ("non-finite OHLCV values", nonfinite_rows),
        ("non-positive prices", nonpositive_price_rows),
        ("negative volume", negative_volume_rows),
        ("OHLC constraint violations", ohlc_violation_rows),
    ]:
        if count:
            errors.append(f"{count} {name}")
    if n == 0:
        errors.append("dataset is empty")
    if missing:
        warnings.append(f"{missing} missing bars in {len(gaps)} gaps (not filled)")
    if zero_volume_rows:
        warnings.append(f"{zero_volume_rows} zero-volume candles")
    if extreme_range_rows:
        warnings.append(
            f"{extreme_range_rows} candles with (high-low)/low > {suspicious_range_fraction}"
        )

    return QualityReport(
        exchange=_single(df, "exchange"),
        symbol=_single(df, "symbol"),
        timeframe=timeframe,
        n_rows=n,
        first_open=first_open,
        last_open=last_open,
        expected_bars=int(expected),
        missing_bars=int(missing),
        gaps=gaps,
        duplicate_rows=duplicate_rows,
        out_of_order_rows=out_of_order_rows,
        misaligned_rows=misaligned_rows,
        bad_close_time_rows=bad_close_time_rows,
        non_final_rows=non_final_rows,
        nonfinite_rows=nonfinite_rows,
        nonpositive_price_rows=nonpositive_price_rows,
        negative_volume_rows=negative_volume_rows,
        ohlc_violation_rows=ohlc_violation_rows,
        zero_volume_rows=zero_volume_rows,
        extreme_range_rows=extreme_range_rows,
        errors=errors,
        warnings=warnings,
    )


@dataclass(frozen=True)
class Segment:
    first_open: pd.Timestamp
    last_open: pd.Timestamp
    span_bars: int  # bar slots spanned, including any short (non-splitting) gaps inside

    def as_dict(self) -> dict:
        return {
            "first_open": self.first_open.isoformat(),
            "last_open": self.last_open.isoformat(),
            "span_bars": self.span_bars,
        }


@dataclass(frozen=True)
class DatasetAssessment:
    accepted: bool
    status: str  # ACCEPTED | REJECTED
    reasons: list[str]
    excluded_ranges: list[Gap]
    segments: list[Segment]

    def as_dict(self) -> dict:
        return {
            "accepted": self.accepted,
            "status": self.status,
            "reasons": list(self.reasons),
            "excluded_ranges": [g.as_dict() for g in self.excluded_ranges],
            "segments": [s.as_dict() for s in self.segments],
        }


def assess_dataset(report: QualityReport, policy: QualityConfig) -> DatasetAssessment:
    reasons = list(report.errors)
    if report.missing_fraction > policy.max_missing_bar_fraction:
        reasons.append(
            f"missing bar fraction {report.missing_fraction:.5f} exceeds "
            f"tolerance {policy.max_missing_bar_fraction}"
        )
    segments: list[Segment] = []
    if report.first_open is not None:
        tf = timeframe_delta(report.timeframe)
        split_after = pd.Timedelta(hours=policy.segment_split_gap_hours)
        seg_start = report.first_open
        for g in report.gaps:
            if g.missing_bars * tf > split_after:
                seg_end = g.first_missing_open - tf
                segments.append(Segment(seg_start, seg_end, int((seg_end - seg_start) / tf) + 1))
                seg_start = g.last_missing_open + tf
        seg_end = report.last_open
        segments.append(Segment(seg_start, seg_end, int((seg_end - seg_start) / tf) + 1))
    accepted = not reasons
    return DatasetAssessment(
        accepted=accepted,
        status="ACCEPTED" if accepted else "REJECTED",
        reasons=reasons,
        excluded_ranges=list(report.gaps),
        segments=segments,
    )
