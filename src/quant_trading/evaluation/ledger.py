"""Experiment ledger (SQLite) and reproducibility metadata (requirements 6.5, STRATEGY_SPEC 10.1).

Every attempted run is recorded — including failed and invalid ones — and never deleted.
Holdout accesses and configuration freezes are recorded in their own append-only tables.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiments (
    experiment_id TEXT PRIMARY KEY,
    created_at_utc TEXT NOT NULL,
    status TEXT NOT NULL,              -- COMPLETED | INVALID | FAILED
    strategy TEXT, strategy_version TEXT, timeframe TEXT, symbols TEXT,
    period TEXT, window_start TEXT, window_end TEXT,
    config_hash TEXT, manifest_id TEXT,
    git_commit TEXT, git_dirty INTEGER, source_hash TEXT, lock_hash TEXT,
    record_json TEXT NOT NULL,
    metrics_json TEXT,
    report_path TEXT,
    error TEXT,
    notes TEXT
);
CREATE TABLE IF NOT EXISTS holdout_access (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    accessed_at_utc TEXT NOT NULL,
    experiment_id TEXT NOT NULL,
    strategy TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    symbols TEXT NOT NULL,
    config_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evaluations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    evaluated_at_utc TEXT NOT NULL,
    stage TEXT NOT NULL,               -- VALIDATION | FINAL_HOLDOUT
    strategy TEXT NOT NULL, timeframe TEXT NOT NULL, symbols TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    base_experiment_id TEXT NOT NULL,
    label TEXT NOT NULL,
    gate_json TEXT NOT NULL,
    report_path TEXT
);
CREATE TABLE IF NOT EXISTS freezes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    frozen_at_utc TEXT NOT NULL,
    kind TEXT NOT NULL,                -- e.g. ROBUSTNESS_MATRIX | CANDIDATE_CONFIG
    name TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    content_json TEXT NOT NULL
);
"""


def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10, check=True
        )
        return out.stdout.strip()
    except (subprocess.SubprocessError, FileNotFoundError):
        return None


def source_hash(root: Path = ROOT) -> str:
    h = hashlib.sha256()
    files = sorted(
        [*(root / "src").rglob("*.py"), *(root / "configs").rglob("*.yaml"), root / "uv.lock"]
    )
    for p in files:
        if p.is_file():
            h.update(str(p.relative_to(root)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def code_version() -> dict[str, Any]:
    commit = _git("rev-parse", "HEAD")
    status = _git("status", "--porcelain")
    lock = ROOT / "uv.lock"
    return {
        "git_commit": commit,
        "git_dirty": bool(status) if status is not None else None,
        "source_hash": source_hash(),
        "lock_hash": hashlib.sha256(lock.read_bytes()).hexdigest() if lock.exists() else None,
    }


class Ledger:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)

    def record_experiment(
        self,
        record: dict[str, Any],
        *,
        status: str,
        metrics: dict | None = None,
        report_path: str | None = None,
        error: str | None = None,
    ) -> None:
        cv = record.get("code_version", {})
        with self._conn() as c:
            c.execute(
                """INSERT INTO experiments (experiment_id, created_at_utc, status, strategy,
                strategy_version, timeframe, symbols, period, window_start, window_end,
                config_hash, manifest_id, git_commit, git_dirty, source_hash, lock_hash,
                record_json, metrics_json, report_path, error, notes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record["experiment_id"],
                    datetime.now(UTC).isoformat(),
                    status,
                    record.get("strategy", {}).get("name"),
                    record.get("strategy", {}).get("version"),
                    record.get("timeframe"),
                    ",".join(record.get("symbols", [])),
                    record.get("period"),
                    record.get("window", {}).get("start"),
                    record.get("window", {}).get("end"),
                    record.get("config_hash"),
                    record.get("manifest_id"),
                    cv.get("git_commit"),
                    None if cv.get("git_dirty") is None else int(cv["git_dirty"]),
                    cv.get("source_hash"),
                    cv.get("lock_hash"),
                    json.dumps(record, sort_keys=True, default=str),
                    json.dumps(metrics, sort_keys=True, default=str) if metrics else None,
                    report_path,
                    error,
                    record.get("notes"),
                ),
            )

    def experiments(self, **filters: Any) -> list[dict[str, Any]]:
        q = "SELECT * FROM experiments"
        if filters:
            q += " WHERE " + " AND ".join(f"{k} = ?" for k in filters)
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            return [
                dict(r) for r in c.execute(q + " ORDER BY created_at_utc", tuple(filters.values()))
            ]

    def get(self, experiment_id: str) -> dict[str, Any] | None:
        rows = self.experiments(experiment_id=experiment_id)
        return rows[0] if rows else None

    # --- holdout -------------------------------------------------------------------------

    def record_holdout_access(
        self, experiment_id: str, strategy: str, timeframe: str, symbols: list[str], cfg_hash: str
    ) -> None:
        with self._conn() as c:
            c.execute(
                """INSERT INTO holdout_access (accessed_at_utc, experiment_id, strategy, timeframe,
                symbols, config_hash) VALUES (?,?,?,?,?,?)""",
                (
                    datetime.now(UTC).isoformat(),
                    experiment_id,
                    strategy,
                    timeframe,
                    ",".join(symbols),
                    cfg_hash,
                ),
            )

    def holdout_status(
        self, strategy: str, timeframe: str, symbols: list[str] | tuple[str, ...] | None = None
    ) -> str:
        """UNTOUCHED (never accessed), EVALUATED_ONCE (one frozen config), or CONTAMINATED
        (accessed with more than one config: the holdout influenced later changes).

        With ``symbols``, only accesses whose symbols overlap them count: the holdout of coins
        that were never evaluated stays untouched when other coins' holdout was used."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT config_hash, symbols FROM holdout_access WHERE strategy=? AND timeframe=?",
                (strategy, timeframe),
            ).fetchall()
        wanted = set(symbols or [])
        hashes = {h for h, syms in rows if not wanted or wanted & set(syms.split(","))}
        if not hashes:
            return "UNTOUCHED"
        return "EVALUATED_ONCE" if len(hashes) == 1 else "CONTAMINATED"

    # --- evaluations ----------------------------------------------------------------------

    def record_evaluation(
        self,
        *,
        stage: str,
        strategy: str,
        timeframe: str,
        symbols: list[str],
        cfg_hash: str,
        base_experiment_id: str,
        label: str,
        gate: dict[str, Any],
        report_path: str | None,
    ) -> None:
        with self._conn() as c:
            c.execute(
                """INSERT INTO evaluations (evaluated_at_utc, stage, strategy, timeframe, symbols,
                config_hash, base_experiment_id, label, gate_json, report_path)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    datetime.now(UTC).isoformat(),
                    stage,
                    strategy,
                    timeframe,
                    ",".join(symbols),
                    cfg_hash,
                    base_experiment_id,
                    label,
                    json.dumps(gate, sort_keys=True, default=str),
                    report_path,
                ),
            )

    def evaluations(self, stage: str | None = None) -> list[dict[str, Any]]:
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            q = "SELECT * FROM evaluations" + (" WHERE stage = ?" if stage else "") + " ORDER BY id"
            return [dict(r) for r in c.execute(q, (stage,) if stage else ())]

    # --- freezes -------------------------------------------------------------------------

    def record_freeze(self, kind: str, name: str, content: dict[str, Any]) -> str:
        blob = json.dumps(content, sort_keys=True, default=str)
        h = hashlib.sha256(blob.encode()).hexdigest()
        with self._conn() as c:
            c.execute(
                """INSERT INTO freezes (frozen_at_utc, kind, name, content_hash, content_json)
                VALUES (?,?,?,?,?)""",
                (datetime.now(UTC).isoformat(), kind, name, h, blob),
            )
        return h

    def freezes(self, kind: str | None = None) -> list[dict[str, Any]]:
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            q = "SELECT * FROM freezes" + (" WHERE kind = ?" if kind else "") + " ORDER BY id"
            return [dict(r) for r in c.execute(q, (kind,) if kind else ())]
