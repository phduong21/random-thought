"""Strategy feature frames (STRATEGY_SPEC 3.3).

- Indicators are computed independently inside each data segment (segments are separated by long
  outages, see ``data.validation``), so no indicator spans a long gap.
- ``features_ready`` is true only after the warm-up (at least 5 x the longest EMA period, and at
  least every indicator's own lookback) and when every required feature is finite.
- ``after_gap`` marks a bar whose immediately preceding bar is missing (short gap inside a
  segment). Entries are not allowed on such bars; the strategy layer enforces that.
- Each row is self-contained: values a rule needs from bar ``t-1`` are carried as ``*_prev``
  columns so the decision can be audited from one stored row.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from quant_trading.config import (
    MeanReversionParams,
    StrategyConfig,
    TrendBreakoutChandelierParams,
    TrendBreakoutMarketParams,
    TrendBreakoutMtfParams,
    TrendBreakoutParams,
    TrendPullbackParams,
)
from quant_trading.data.schema import timeframe_delta
from quant_trading.features import indicators as ind

WARMUP_EMA_MULTIPLE = 5
BASE_COLUMNS = ["open_time_utc", "close_time_utc", "open", "high", "low", "close", "volume"]


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    bars: int
    description: str


HTF_COLUMNS = ["htf_close", "htf_ema_fast", "htf_ema_slow"]
MARKET_COLUMNS = ["market_close", "market_ema_fast", "market_ema_slow"]


def _htf_ratio(strategy: StrategyConfig) -> int:
    p = strategy.parameters
    return int(timeframe_delta(p.htf_timeframe) / timeframe_delta(strategy.timeframe))


def _base_trend_specs(strategy: StrategyConfig) -> list[FeatureSpec]:
    p = strategy.parameters
    base = TrendBreakoutParams(
        **{k: v for k, v in p.model_dump().items() if k in TrendBreakoutParams.model_fields}
    )
    return feature_specs(strategy.model_copy(update={"parameters": base}))


def _htf_specs(strategy: StrategyConfig) -> list[FeatureSpec]:
    p = strategy.parameters
    r = _htf_ratio(strategy)
    return [
        FeatureSpec("htf_close", r, f"close of the latest completed {p.htf_timeframe} bar"),
        FeatureSpec(
            "htf_ema_fast",
            p.htf_ema_fast_period * r,
            f"{p.htf_timeframe} EMA({p.htf_ema_fast_period}) as-of decision time",
        ),
        FeatureSpec(
            "htf_ema_slow",
            p.htf_ema_slow_period * r,
            f"{p.htf_timeframe} EMA({p.htf_ema_slow_period}) as-of decision time",
        ),
    ]


def feature_specs(strategy: StrategyConfig) -> list[FeatureSpec]:
    p = strategy.parameters
    if isinstance(p, TrendPullbackParams):
        return [
            FeatureSpec("atr", p.atr_period, "Wilder ATR"),
            FeatureSpec("rsi", p.rsi_period, "Wilder RSI"),
            FeatureSpec(
                "rsi_min_setup",
                p.rsi_period + p.setup_window,
                f"min RSI over the {p.setup_window} bars before t (t excluded)",
            ),
            FeatureSpec("high_prev", 1, "high at t-1"),
            FeatureSpec(
                "exit_channel_low", p.exit_channel_lookback, "min(low) of prior bars, excl. t"
            ),
            *_htf_specs(strategy),
        ]
    if isinstance(p, TrendBreakoutMarketParams):
        m = p.market_symbol
        return _base_trend_specs(strategy) + [
            FeatureSpec("market_close", 1, f"{m} close at the same bar close time"),
            FeatureSpec("market_ema_fast", p.market_ema_fast_period, f"{m} EMA fast"),
            FeatureSpec("market_ema_slow", p.market_ema_slow_period, f"{m} EMA slow"),
        ]
    if isinstance(p, TrendBreakoutChandelierParams):
        return _base_trend_specs(strategy) + [
            FeatureSpec(
                "chandelier_level",
                max(p.chandelier_lookback, p.atr_period),
                f"max(high, {p.chandelier_lookback} bars incl. t) - "
                f"{p.chandelier_atr_multiple} x ATR",
            )
        ]
    if isinstance(p, TrendBreakoutMtfParams):
        base = feature_specs(
            strategy.model_copy(
                update={
                    "parameters": TrendBreakoutParams(
                        **{k: v for k, v in p.model_dump().items() if not k.startswith("htf_")}
                    )
                }
            )
        )
        return base + _htf_specs(strategy)
    if isinstance(p, TrendBreakoutParams):
        return [
            FeatureSpec("ema_fast", p.ema_fast_period, "EMA(close) fast trend"),
            FeatureSpec("ema_slow", p.ema_slow_period, "EMA(close) slow regime"),
            FeatureSpec("atr", p.atr_period, "Wilder ATR"),
            FeatureSpec("breakout_level", p.breakout_lookback, "max(high) of prior bars, excl. t"),
            FeatureSpec(
                "exit_channel_low", p.exit_channel_lookback, "min(low) of prior bars, excl. t"
            ),
        ]
    if isinstance(p, MeanReversionParams):
        return [
            FeatureSpec("ema_slow", p.ema_slow_period, "EMA(close) slow regime"),
            FeatureSpec(
                "ema_slow_lag",
                p.ema_slow_period + p.ema_slope_lookback,
                f"EMA_slow at t-{p.ema_slope_lookback}",
            ),
            FeatureSpec("bb_middle", p.bb_period, "Bollinger middle (rolling mean)"),
            FeatureSpec("bb_lower", p.bb_period, f"Bollinger lower ({p.bb_stddev} std, ddof=0)"),
            FeatureSpec("bb_upper", p.bb_period, f"Bollinger upper ({p.bb_stddev} std, ddof=0)"),
            FeatureSpec("rsi", p.rsi_period, "Wilder RSI"),
            FeatureSpec("atr", p.atr_period, "Wilder ATR"),
            FeatureSpec("rsi_prev", p.rsi_period + 1, "RSI at t-1"),
            FeatureSpec("close_prev", 1, "close at t-1"),
            FeatureSpec("bb_lower_prev", p.bb_period + 1, "Bollinger lower at t-1"),
        ]
    raise TypeError(f"unsupported parameters {type(p).__name__}")


def warmup_bars(strategy: StrategyConfig) -> int:
    p = strategy.parameters
    longest_ema = max(getattr(p, "ema_fast_period", 0), getattr(p, "ema_slow_period", 0))
    if getattr(p, "htf_timeframe", None) is not None:
        # 5 x the higher-timeframe slow EMA, expressed in decision-timeframe bars
        longest_ema = max(longest_ema, p.htf_ema_slow_period * _htf_ratio(strategy))
    if isinstance(p, TrendBreakoutMarketParams):
        longest_ema = max(longest_ema, p.market_ema_slow_period)
    longest_lookback = max(s.bars for s in feature_specs(strategy))
    return max(WARMUP_EMA_MULTIPLE * longest_ema, longest_lookback + 1)


def feature_metadata(strategy: StrategyConfig) -> dict:
    hours = timeframe_delta(strategy.timeframe) / pd.Timedelta(hours=1)
    wb = warmup_bars(strategy)
    return {
        "strategy": strategy.name,
        "version": strategy.version,
        "timeframe": strategy.timeframe,
        "warmup_bars": wb,
        "warmup_hours": wb * hours,
        "features": [
            {**asdict(f), "approx_hours": f.bars * hours} for f in feature_specs(strategy)
        ],
    }


def _segment_ids(opens: pd.Series, segments: Sequence[tuple[pd.Timestamp, pd.Timestamp]]):
    seg = np.full(len(opens), -1, dtype="int64")
    for i, (first, last) in enumerate(segments):
        seg[((opens >= first) & (opens <= last)).to_numpy()] = i
    return seg


def _compute_segment(df: pd.DataFrame, strategy: StrategyConfig) -> pd.DataFrame:
    p = strategy.parameters
    out = pd.DataFrame(index=df.index)
    if isinstance(p, TrendPullbackParams):
        out["atr"] = ind.atr(df["high"], df["low"], df["close"], p.atr_period)
        out["rsi"] = ind.rsi(df["close"], p.rsi_period)
        # the setup window ends at t-1: bar t is the reversal bar, not part of the dip
        out["rsi_min_setup"] = (
            out["rsi"].shift(1).rolling(p.setup_window, min_periods=p.setup_window).min()
        )
        out["high_prev"] = df["high"].shift(1)
        out["exit_channel_low"] = ind.prior_low(df["low"], p.exit_channel_lookback)
    elif isinstance(p, TrendBreakoutParams):
        out["ema_fast"] = ind.ema(df["close"], p.ema_fast_period)
        out["ema_slow"] = ind.ema(df["close"], p.ema_slow_period)
        out["atr"] = ind.atr(df["high"], df["low"], df["close"], p.atr_period)
        out["breakout_level"] = ind.prior_high(df["high"], p.breakout_lookback)
        out["exit_channel_low"] = ind.prior_low(df["low"], p.exit_channel_lookback)
        if isinstance(p, TrendBreakoutChandelierParams):
            # the highest high includes bar t: it is known at t's close, so no look-ahead
            highest = df["high"].rolling(p.chandelier_lookback, min_periods=p.chandelier_lookback)
            out["chandelier_level"] = highest.max() - p.chandelier_atr_multiple * out["atr"]
    else:
        out["ema_slow"] = ind.ema(df["close"], p.ema_slow_period)
        out["ema_slow_lag"] = out["ema_slow"].shift(p.ema_slope_lookback)
        bb = ind.bollinger(df["close"], p.bb_period, p.bb_stddev)
        out[["bb_middle", "bb_upper", "bb_lower"]] = bb[["bb_middle", "bb_upper", "bb_lower"]]
        out["rsi"] = ind.rsi(df["close"], p.rsi_period)
        out["atr"] = ind.atr(df["high"], df["low"], df["close"], p.atr_period)
        out["rsi_prev"] = out["rsi"].shift(1)
        out["close_prev"] = df["close"].shift(1)
        out["bb_lower_prev"] = out["bb_lower"].shift(1)
    out["bar_in_segment"] = np.arange(len(df), dtype="int64")
    return out


def htf_asof(
    decision: pd.DataFrame,
    htf_candles: pd.DataFrame,
    htf_timeframe: str,
    ema_fast: int,
    ema_slow: int,
    htf_segments: Sequence[tuple[pd.Timestamp, pd.Timestamp]],
) -> pd.DataFrame:
    """As-of join of completed higher-timeframe values onto decision bars (STRATEGY_SPEC 9.1-9.2).

    At decision close ``T`` only the latest higher-timeframe candle with ``close_time <= T`` is
    visible. If that candle is not the most recent one that should have closed by ``T``
    (missing/stale higher-timeframe data), the values are null so no entry can use them.
    """
    h = htf_candles.sort_values("open_time_utc").reset_index(drop=True)
    seg = _segment_ids(h["open_time_utc"], htf_segments)
    vals = []
    for seg_id, chunk in h.groupby(seg, sort=True):
        out = pd.DataFrame(index=chunk.index)
        valid = seg_id >= 0
        out["htf_ema_fast"] = ind.ema(chunk["close"], ema_fast) if valid else np.nan
        out["htf_ema_slow"] = ind.ema(chunk["close"], ema_slow) if valid else np.nan
        vals.append(out)
    h = h.join(pd.concat(vals).sort_index())
    right = h[["close_time_utc", "close", "htf_ema_fast", "htf_ema_slow"]].rename(
        columns={"close_time_utc": "htf_close_time_utc", "close": "htf_close"}
    )
    left = decision[["close_time_utc"]].reset_index()
    merged = (
        pd.merge_asof(
            left.sort_values("close_time_utc"),
            right.sort_values("htf_close_time_utc"),
            left_on="close_time_utc",
            right_on="htf_close_time_utc",
            direction="backward",
            allow_exact_matches=True,
        )
        .set_index("index")
        .sort_index()
    )
    stale = (merged["close_time_utc"] - merged["htf_close_time_utc"]) >= timeframe_delta(
        htf_timeframe
    )
    stale |= merged["htf_close_time_utc"].isna()
    merged.loc[stale, HTF_COLUMNS] = np.nan
    return merged[[*HTF_COLUMNS, "htf_close_time_utc"]]


def market_context(
    decision: pd.DataFrame,
    market_candles: pd.DataFrame,
    ema_fast: int,
    ema_slow: int,
    market_segments: Sequence[tuple[pd.Timestamp, pd.Timestamp]],
) -> pd.DataFrame:
    """Another symbol's close and EMAs at exactly the same bar close time (same timeframe).

    Only the market bar that closes at the decision bar's close is used (never a later one); if
    it is missing the values are null, so no entry can rely on them."""
    m = market_candles.sort_values("open_time_utc").reset_index(drop=True)
    seg = _segment_ids(m["open_time_utc"], market_segments)
    vals = []
    for seg_id, chunk in m.groupby(seg, sort=True):
        out = pd.DataFrame(index=chunk.index)
        valid = seg_id >= 0
        out["market_ema_fast"] = ind.ema(chunk["close"], ema_fast) if valid else np.nan
        out["market_ema_slow"] = ind.ema(chunk["close"], ema_slow) if valid else np.nan
        vals.append(out)
    m = m.join(pd.concat(vals).sort_index())
    right = m[["close_time_utc", "close", "market_ema_fast", "market_ema_slow"]].rename(
        columns={"close": "market_close"}
    )
    left = decision[["close_time_utc"]].reset_index()
    merged = left.merge(right, on="close_time_utc", how="left").set_index("index").sort_index()
    return merged[MARKET_COLUMNS]


def compute_features(
    candles: pd.DataFrame,
    strategy: StrategyConfig,
    segments: Sequence[tuple[pd.Timestamp, pd.Timestamp]],
    *,
    htf_candles: pd.DataFrame | None = None,
    htf_segments: Sequence[tuple[pd.Timestamp, pd.Timestamp]] | None = None,
    market_candles: pd.DataFrame | None = None,
    market_segments: Sequence[tuple[pd.Timestamp, pd.Timestamp]] | None = None,
) -> pd.DataFrame:
    """Return one row per candle with base OHLCV, features and readiness flags."""
    df = candles.sort_values("open_time_utc").reset_index(drop=True)[BASE_COLUMNS].copy()
    tf = timeframe_delta(strategy.timeframe)
    df["segment_id"] = _segment_ids(df["open_time_utc"], segments)
    names = [f.name for f in feature_specs(strategy)]
    parts = []
    for seg_id, chunk in df.groupby("segment_id", sort=True):
        if seg_id < 0:
            empty = pd.DataFrame(np.nan, index=chunk.index, columns=names)
            empty["bar_in_segment"] = -1
            parts.append(empty)
        else:
            parts.append(_compute_segment(chunk, strategy))
    feats = pd.concat(parts).sort_index() if parts else pd.DataFrame(columns=[*names])
    df = df.join(feats.drop(columns=[*HTF_COLUMNS, *MARKET_COLUMNS], errors="ignore"))
    p = strategy.parameters
    if isinstance(p, TrendBreakoutMarketParams):
        if market_candles is None:
            raise ValueError(f"strategy requires {p.market_symbol} candles as market context")
        df = df.join(
            market_context(
                df,
                market_candles,
                p.market_ema_fast_period,
                p.market_ema_slow_period,
                market_segments
                or [(market_candles["open_time_utc"].min(), market_candles["open_time_utc"].max())],
            )
        )
    if getattr(p, "htf_timeframe", None) is not None:
        if htf_candles is None:
            raise ValueError("multi-timeframe strategy requires higher-timeframe candles")
        htf = htf_asof(
            df,
            htf_candles,
            p.htf_timeframe,
            p.htf_ema_fast_period,
            p.htf_ema_slow_period,
            htf_segments
            or [(htf_candles["open_time_utc"].min(), htf_candles["open_time_utc"].max())],
        )
        df = df.join(htf)
    gap_before = df["open_time_utc"].diff() > tf
    same_segment = df["segment_id"].eq(df["segment_id"].shift(1))
    df["after_gap"] = (gap_before & same_segment).astype(bool)
    finite = np.isfinite(df[names].to_numpy(dtype="float64")).all(axis=1)
    df["features_ready"] = (
        (df["segment_id"] >= 0) & (df["bar_in_segment"] >= warmup_bars(strategy) - 1) & finite
    )
    return df


def export_features(df: pd.DataFrame, strategy: StrategyConfig, path: str | Path) -> Path:
    """Write the feature frame as Parquet plus a ``.meta.json`` sidecar (bars <-> hours)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(p, index=False)
    meta = p.with_suffix(".meta.json")
    meta.write_text(json.dumps(feature_metadata(strategy), indent=2, sort_keys=True))
    return p
