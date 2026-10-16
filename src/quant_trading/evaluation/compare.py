"""Compare strategy return series (requirements 6.2: measure A/B correlation, never merge)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd


def load_equity(report_dir: str | Path) -> pd.Series:
    df = pd.read_csv(Path(report_dir) / "equity_curve.csv", parse_dates=["close_time_utc"])
    return pd.Series(df["equity"].to_numpy(), index=pd.DatetimeIndex(df["close_time_utc"]))


def daily_returns(equity: pd.Series) -> pd.Series:
    daily = equity.resample("1D").last().dropna()
    return daily.pct_change().dropna()


def return_correlation(a: pd.Series, b: pd.Series) -> dict:
    """Pearson correlation of daily MTM returns over the common days.

    ``active_days_*`` counts days with a non-zero return; a strategy that is mostly in cash has
    few active days and its correlation estimate is correspondingly weak.
    """
    ra, rb = daily_returns(a), daily_returns(b)
    joined = pd.concat([ra.rename("a"), rb.rename("b")], axis=1, join="inner")
    n = len(joined)
    active_a = int((joined["a"] != 0).sum())
    active_b = int((joined["b"] != 0).sum())
    both = int(((joined["a"] != 0) & (joined["b"] != 0)).sum())
    corr = None
    if n > 2 and joined["a"].std() > 0 and joined["b"].std() > 0:
        corr = float(np.corrcoef(joined["a"], joined["b"])[0, 1])
    return {
        "common_days": n,
        "active_days_a": active_a,
        "active_days_b": active_b,
        "days_both_active": both,
        "daily_return_correlation": corr,
    }


def compare_reports(pairs: list[tuple[str, Path, Path]], out_dir: Path) -> pd.DataFrame:
    rows = []
    for label, a_dir, b_dir in pairs:
        res = return_correlation(load_equity(a_dir), load_equity(b_dir))
        rows.append({"pair": label, "a": a_dir.name, "b": b_dir.name, **res})
    df = pd.DataFrame(rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_dir / "correlation.csv", index=False)
    (out_dir / "correlation.json").write_text(json.dumps(rows, indent=2, default=str))
    return df
