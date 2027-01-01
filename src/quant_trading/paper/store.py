"""Persistent, transactional paper-trading state (SQLite).

Everything paper mode emits — decisions, order/fill events, equity rows, alerts, received bars —
is stored keyed by stable ids, written with INSERT OR IGNORE inside one transaction per cycle.
Re-processing the same candles therefore never duplicates anything. If a replay produces a
different record for an existing key, that is a divergence and is raised as an alert.
"""

from __future__ import annotations

import json
import math
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS accounts (
    account TEXT PRIMARY KEY, strategy_path TEXT NOT NULL, symbols TEXT NOT NULL,
    config_hash TEXT NOT NULL, paper_start_utc TEXT NOT NULL, initial_equity REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    idempotency_key TEXT PRIMARY KEY, account TEXT NOT NULL, symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL, signal_close_utc TEXT NOT NULL, action TEXT NOT NULL,
    record_json TEXT NOT NULL, persisted_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY, account TEXT NOT NULL, symbol TEXT NOT NULL,
    event_time_utc TEXT NOT NULL, side TEXT NOT NULL, status TEXT NOT NULL,
    record_json TEXT NOT NULL, persisted_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS equity (
    account TEXT NOT NULL, close_time_utc TEXT NOT NULL, equity REAL NOT NULL, cash REAL NOT NULL,
    gross_exposure REAL NOT NULL, open_positions INTEGER NOT NULL, entries_paused INTEGER NOT NULL,
    PRIMARY KEY (account, close_time_utc)
);
CREATE TABLE IF NOT EXISTS bars_received (
    symbol TEXT NOT NULL, timeframe TEXT NOT NULL, open_time_utc TEXT NOT NULL,
    received_at_utc TEXT NOT NULL, PRIMARY KEY (symbol, timeframe, open_time_utc)
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, time_utc TEXT NOT NULL, severity TEXT NOT NULL,
    account TEXT, code TEXT NOT NULL, message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS manual_resets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, effective_utc TEXT NOT NULL,
    note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cycles (
    id INTEGER PRIMARY KEY AUTOINCREMENT, started_at_utc TEXT NOT NULL, finished_at_utc TEXT,
    status TEXT NOT NULL, detail_json TEXT
);
"""


def iso(ts: Any) -> str:
    """Canonical UTC ISO string (``+00:00``) for keys and comparisons."""
    import pandas as pd

    return pd.Timestamp(ts).tz_convert("UTC").isoformat()


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


class DivergenceError(RuntimeError):
    pass


def difference(old: Any, new: Any, path: str = "") -> str | None:
    """First place where two JSON records differ, or None.

    The replay may run on another processor, whose last float digits can differ, so numbers
    match within one part in a billion. Everything else must be identical.
    """
    if isinstance(old, dict) and isinstance(new, dict):
        if old.keys() != new.keys():
            return f"{path or 'record'} fields {sorted(old.keys() ^ new.keys())}"
        pairs = [(old[k], new[k], f"{path}.{k}".lstrip(".")) for k in old]
    elif isinstance(old, list) and isinstance(new, list):
        if len(old) != len(new):
            return f"{path or 'record'} length {len(old)} -> {len(new)}"
        pairs = [(a, b, f"{path}[{i}]") for i, (a, b) in enumerate(zip(old, new, strict=True))]
    else:
        numbers = all(isinstance(x, int | float) and not isinstance(x, bool) for x in (old, new))
        if numbers and isinstance(old + new, float):
            same = math.isclose(old, new, rel_tol=1e-9, abs_tol=1e-10)
        else:
            same = type(old) is type(new) and old == new
        return None if same else f"{path or 'record'} {old!r} -> {new!r}"
    return next((d for p in pairs if (d := difference(*p)) is not None), None)


class PaperStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.tx() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def tx(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    # --- accounts ------------------------------------------------------------------------

    def ensure_account(
        self,
        account: str,
        strategy_path: str,
        symbols: list[str],
        cfg_hash: str,
        paper_start_utc: str,
        initial_equity: float,
    ) -> dict[str, Any]:
        with self.tx() as c:
            row = c.execute("SELECT * FROM accounts WHERE account=?", (account,)).fetchone()
            if row is None:
                c.execute(
                    "INSERT INTO accounts VALUES (?,?,?,?,?,?)",
                    (
                        account,
                        strategy_path,
                        ",".join(symbols),
                        cfg_hash,
                        paper_start_utc,
                        initial_equity,
                    ),
                )
                row = c.execute("SELECT * FROM accounts WHERE account=?", (account,)).fetchone()
            return dict(row)

    # --- idempotent inserts ----------------------------------------------------------------

    @staticmethod
    def _insert_checked(
        c: sqlite3.Connection, table: str, key_col: str, key: str, cols: dict[str, Any]
    ) -> bool:
        existing = c.execute(
            f"SELECT record_json FROM {table} WHERE {key_col}=?", (key,)
        ).fetchone()
        if existing is not None:
            diff = difference(json.loads(existing[0]), json.loads(cols["record_json"]))
            if diff is not None:
                raise DivergenceError(f"{table} {key} differs from the persisted record: {diff}")
            return False
        names = ",".join([key_col, *cols])
        marks = ",".join("?" * (len(cols) + 1))
        c.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", (key, *cols.values()))
        return True

    def persist_cycle(
        self, account: str, decisions: list[dict], orders: list[dict], equity_rows: list[dict]
    ) -> dict[str, int]:
        """Persist one replay's output atomically; returns counts of NEW records."""
        new = {"decisions": 0, "orders": 0, "equity": 0}
        ts = now_iso()
        with self.tx() as c:
            for d in decisions:
                rec = json.dumps(d, sort_keys=True, default=str)
                new["decisions"] += self._insert_checked(
                    c,
                    "decisions",
                    "idempotency_key",
                    d["idempotency_key"],
                    {
                        "account": account,
                        "symbol": d["symbol"],
                        "timeframe": d["timeframe"],
                        "signal_close_utc": iso(d["signal_candle_close_utc"]),
                        "action": d["action"],
                        "record_json": rec,
                        "persisted_at_utc": ts,
                    },
                )
            for o in orders:
                rec = json.dumps(o, sort_keys=True, default=str)
                new["orders"] += self._insert_checked(
                    c,
                    "orders",
                    "order_id",
                    o["order_id"],
                    {
                        "account": account,
                        "symbol": o["symbol"],
                        "event_time_utc": iso(o["event_time_utc"]),
                        "side": o["side"],
                        "status": o["status"],
                        "record_json": rec,
                        "persisted_at_utc": ts,
                    },
                )
            for e in equity_rows:
                cur = c.execute(
                    "INSERT OR IGNORE INTO equity VALUES (?,?,?,?,?,?,?)",
                    (
                        account,
                        e["close_time_utc"],
                        e["equity"],
                        e["cash"],
                        e["gross_exposure"],
                        e["open_positions"],
                        int(e["entries_paused"]),
                    ),
                )
                new["equity"] += cur.rowcount
        return new

    def record_bars_received(self, symbol: str, timeframe: str, open_times: list[str]) -> int:
        ts = now_iso()
        with self.tx() as c:
            n = 0
            for ot in open_times:
                n += c.execute(
                    "INSERT OR IGNORE INTO bars_received VALUES (?,?,?,?)",
                    (symbol, timeframe, ot, ts),
                ).rowcount
            return n

    # --- alerts / resets / cycles -------------------------------------------------------------

    def alert(self, severity: str, code: str, message: str, account: str | None = None) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO alerts (time_utc, severity, account, code, message) "
                "VALUES (?,?,?,?,?)",
                (now_iso(), severity, account, code, message),
            )

    def alerts(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.tx() as c:
            return [
                dict(r)
                for r in c.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,))
            ]

    def add_manual_reset(self, account: str, effective_utc: str, note: str) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO manual_resets (account, effective_utc, note) VALUES (?,?,?)",
                (account, effective_utc, note),
            )

    def manual_resets(self, account: str) -> list[str]:
        with self.tx() as c:
            return [
                r[0]
                for r in c.execute(
                    "SELECT effective_utc FROM manual_resets WHERE account=? "
                    "ORDER BY effective_utc",
                    (account,),
                )
            ]

    def start_cycle(self) -> int:
        with self.tx() as c:
            return c.execute(
                "INSERT INTO cycles (started_at_utc, status) VALUES (?, 'RUNNING')", (now_iso(),)
            ).lastrowid

    def finish_cycle(self, cycle_id: int, status: str, detail: dict) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE cycles SET finished_at_utc=?, status=?, detail_json=? WHERE id=?",
                (now_iso(), status, json.dumps(detail, default=str), cycle_id),
            )

    # --- queries -------------------------------------------------------------------------------

    def query(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self.tx() as c:
            return [dict(r) for r in c.execute(sql, params)]

    def get_meta(self, key: str) -> str | None:
        with self.tx() as c:
            r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return r[0] if r else None

    def set_meta(self, key: str, value: str) -> None:
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
