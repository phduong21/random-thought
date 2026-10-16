"""Immutable, content-addressed dataset manifests (requirements 5.2.8, STRATEGY_SPEC 10.1).

A manifest freezes the exact candles a run used:

- each symbol/timeframe is copied to ``<data_dir>/snapshots/<content_hash[:16]>/...``;
- ``content_sha256`` hashes only market fields (open time + OHLCV + key), so it is independent of
  the Parquet writer version and of ingestion timestamps;
- ``manifest_id`` derives from the entry hashes and the quality policy, so identical data and
  policy give the same id;
- manifest files are never overwritten; loading a snapshot re-verifies its hash.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from quant_trading.config import QualityConfig
from quant_trading.data.schema import DATA_VERSION, MARKET_COLUMNS, check_schema, coerce_schema
from quant_trading.data.storage import CandleStore, symbol_slug
from quant_trading.data.validation import assess_dataset, validate_candles


class ManifestError(RuntimeError):
    pass


def content_hash(df: pd.DataFrame) -> str:
    df = df.sort_values("open_time_utc", kind="stable")
    h = hashlib.sha256()
    keys = df[["exchange", "symbol", "timeframe"]].drop_duplicates()
    h.update(json.dumps(keys.astype(str).values.tolist()).encode())
    open_ms = (
        df["open_time_utc"].astype("datetime64[ms, UTC]").astype("int64").to_numpy(dtype="<i8")
    )
    h.update(np.ascontiguousarray(open_ms).tobytes())
    h.update(np.ascontiguousarray(df[MARKET_COLUMNS].to_numpy(dtype="<f8")).tobytes())
    return h.hexdigest()


@dataclass(frozen=True)
class ManifestPaths:
    root: Path

    @property
    def manifests(self) -> Path:
        return self.root / "manifests"

    @property
    def snapshots(self) -> Path:
        return self.root / "snapshots"


def create_manifest(
    store: CandleStore,
    data_dir: str | Path,
    keys: list[tuple[str, str, str]],
    policy: QualityConfig,
    *,
    source_ids: dict[str, str] | None = None,
    created_at: datetime | None = None,
) -> dict:
    paths = ManifestPaths(Path(data_dir))
    entries = []
    for exchange, symbol, timeframe in sorted(keys):
        df = store.read(exchange, symbol, timeframe)
        report = validate_candles(
            df, timeframe, suspicious_range_fraction=policy.suspicious_range_fraction
        )
        assessment = assess_dataset(report, policy)
        chash = content_hash(df)
        rel = Path(chash[:16]) / exchange / symbol_slug(symbol) / f"{timeframe}.parquet"
        snap = paths.snapshots / rel
        if not snap.exists():
            snap.parent.mkdir(parents=True, exist_ok=True)
            tmp = snap.with_suffix(".tmp")
            shutil.copyfile(store.path(exchange, symbol, timeframe), tmp)
            tmp.replace(snap)
        entries.append(
            {
                "exchange": exchange,
                "symbol": symbol,
                "timeframe": timeframe,
                "rows": len(df),
                "first_open_utc": report.first_open.isoformat() if report.first_open else None,
                "last_open_utc": report.last_open.isoformat() if report.last_open else None,
                "content_sha256": chash,
                "snapshot_path": str(Path("snapshots") / rel),
                "source_ids": sorted(df["source_id"].dropna().unique().tolist()),
                "quality": report.as_dict(),
                "assessment": assessment.as_dict(),
            }
        )
    # The quality policy decides exclusions/segments, so it is part of the dataset identity.
    id_material = json.dumps(
        {
            "entries": [
                [e["exchange"], e["symbol"], e["timeframe"], e["content_sha256"]] for e in entries
            ],
            "quality_policy": policy.model_dump(mode="json"),
            "data_version": DATA_VERSION,
        },
        sort_keys=True,
    )
    manifest_id = hashlib.sha256(id_material.encode()).hexdigest()[:16]
    manifest = {
        "manifest_id": manifest_id,
        "data_version": DATA_VERSION,
        "created_at_utc": (created_at or datetime.now(UTC)).isoformat(),
        "quality_policy": policy.model_dump(mode="json"),
        "source_ids": source_ids or {},
        "accepted": all(e["assessment"]["accepted"] for e in entries),
        "entries": entries,
    }
    out = paths.manifests / f"{manifest_id}.json"
    if out.exists():
        existing = json.loads(out.read_text())
        if [e["content_sha256"] for e in existing["entries"]] != [
            e["content_sha256"] for e in entries
        ]:
            raise ManifestError(f"manifest {manifest_id} exists with different content")
        return existing
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    tmp.replace(out)
    return manifest


def load_manifest(data_dir: str | Path, manifest_id: str) -> dict:
    p = ManifestPaths(Path(data_dir)).manifests / f"{manifest_id}.json"
    if not p.exists():
        raise ManifestError(f"manifest not found: {p}")
    return json.loads(p.read_text())


def load_snapshot(
    data_dir: str | Path, manifest: dict, symbol: str, timeframe: str
) -> pd.DataFrame:
    matches = [
        e for e in manifest["entries"] if e["symbol"] == symbol and e["timeframe"] == timeframe
    ]
    if len(matches) != 1:
        raise ManifestError(f"{symbol} {timeframe} not in manifest {manifest['manifest_id']}")
    entry = matches[0]
    df = coerce_schema(pd.read_parquet(Path(data_dir) / entry["snapshot_path"]))
    check_schema(df)
    if content_hash(df) != entry["content_sha256"]:
        raise ManifestError(f"snapshot hash mismatch for {symbol} {timeframe}")
    return df
