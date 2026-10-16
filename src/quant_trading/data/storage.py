"""Local Parquet candle store: one file per exchange/symbol/timeframe.

Only final candles are stored. Rows are deduplicated on the natural key
``(exchange, symbol, timeframe, open_time_utc)``. An already-stored candle is never silently
overwritten: a re-delivered candle with different values is counted as a conflict and the stored
value is kept. Files are written atomically (temp file + rename).
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from quant_trading.data.schema import (
    MARKET_COLUMNS,
    NATURAL_KEY,
    check_schema,
    coerce_schema,
    empty_candles,
)


@dataclass(frozen=True)
class UpsertResult:
    received: int
    added: int
    duplicates_identical: int
    conflicts: int
    rejected_non_final: int

    def as_dict(self) -> dict[str, int]:
        return self.__dict__.copy()


def symbol_slug(symbol: str) -> str:
    return symbol.replace("/", "-")


class CandleStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root) / "candles"

    def path(self, exchange: str, symbol: str, timeframe: str) -> Path:
        return self.root / exchange / symbol_slug(symbol) / f"{timeframe}.parquet"

    def read(self, exchange: str, symbol: str, timeframe: str) -> pd.DataFrame:
        p = self.path(exchange, symbol, timeframe)
        if not p.exists():
            return empty_candles()
        df = coerce_schema(pd.read_parquet(p))
        check_schema(df)
        return df

    def last_open_time(self, exchange: str, symbol: str, timeframe: str) -> pd.Timestamp | None:
        df = self.read(exchange, symbol, timeframe)
        return None if df.empty else df["open_time_utc"].max()

    def upsert(self, new: pd.DataFrame) -> UpsertResult:
        """Merge final candles of one exchange/symbol/timeframe into the store."""
        new = coerce_schema(new)
        received = len(new)
        if received == 0:
            return UpsertResult(0, 0, 0, 0, 0)
        keys = new[["exchange", "symbol", "timeframe"]].drop_duplicates()
        if len(keys) != 1:
            raise ValueError("upsert expects candles of exactly one exchange/symbol/timeframe")
        exchange, symbol, timeframe = (str(v) for v in keys.iloc[0])

        non_final = ~new["is_final"]
        rejected = int(non_final.sum())
        new = new[~non_final]
        # within-batch duplicates: keep first delivery
        new = new.drop_duplicates(subset=NATURAL_KEY, keep="first")

        existing = self.read(exchange, symbol, timeframe)
        merged = new.merge(
            existing[[*NATURAL_KEY, *MARKET_COLUMNS]],
            on=NATURAL_KEY,
            how="left",
            suffixes=("", "_old"),
            indicator=True,
        )
        overlap = merged["_merge"] == "both"
        same = pd.Series(True, index=merged.index)
        for c in MARKET_COLUMNS:
            a, b = merged[c], merged[f"{c}_old"]
            same &= (a == b) | (a.isna() & b.isna())
        duplicates_identical = int((overlap & same).sum())
        conflicts = int((overlap & ~same).sum())
        to_add = new[(merged["_merge"] == "left_only").to_numpy()]

        if len(to_add):
            combined = pd.concat([existing, to_add], ignore_index=True)
            combined = combined.sort_values("open_time_utc", kind="stable").reset_index(drop=True)
            self._atomic_write(self.path(exchange, symbol, timeframe), coerce_schema(combined))
        return UpsertResult(
            received=received,
            added=len(to_add),
            duplicates_identical=duplicates_identical,
            conflicts=conflicts,
            rejected_non_final=rejected,
        )

    @staticmethod
    def _atomic_write(path: Path, df: pd.DataFrame) -> None:
        check_schema(df)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        os.close(fd)
        try:
            df.to_parquet(tmp, index=False)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
