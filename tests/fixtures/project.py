"""Build a self-contained temporary project (configs + synthetic candle store) for runner tests."""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from quant_trading.data.schema import candles_from_ohlcv
from quant_trading.data.storage import CandleStore

ROOT = Path(__file__).resolve().parents[2]
H_MS = 3_600_000
START_MS = 1_577_836_800_000  # 2020-01-01T00:00:00Z

SMALL_TREND = {
    "name": "trend_breakout",
    "version": "0.1.0",
    "timeframe": "4h",
    "symbols": ["BTC/USDT", "ETH/USDT"],
    "parameters": {
        "ema_fast_period": 5,
        "ema_slow_period": 20,
        "breakout_lookback": 10,
        "exit_channel_lookback": 5,
        "atr_period": 14,
        "initial_stop_atr_multiple": 2.0,
        "max_entry_gap_atr": 0.5,
        "cooldown_after_stop_bars": 3,
    },
}


def hourly_rows(n_hours: int, seed: int, drift: float = 0.0002, vol: float = 0.006):
    rng = np.random.default_rng(seed)
    # regime-switching drift so that trends and pullbacks both occur
    regime = np.repeat(rng.choice([-1.0, 1.0, 1.5], size=n_hours // 300 + 1), 300)[:n_hours]
    close = 100.0 * np.exp(np.cumsum(rng.normal(drift * regime, vol)))
    open_ = np.concatenate([[100.0], close[:-1]])
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.004, n_hours))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.004, n_hours))
    vol_ = rng.uniform(1, 10, n_hours)
    return [
        [START_MS + i * H_MS, open_[i], high[i], low[i], close[i], vol_[i]] for i in range(n_hours)
    ]


def to_4h(rows_1h):
    out = []
    for i in range(0, len(rows_1h) - len(rows_1h) % 4, 4):
        b = rows_1h[i : i + 4]
        out.append(
            [
                b[0][0],
                b[0][1],
                max(r[2] for r in b),
                min(r[3] for r in b),
                b[-1][4],
                sum(r[5] for r in b),
            ]
        )
    return out


def build_project(tmp: Path, n_hours: int = 24 * 400, extra_symbols: tuple[str, ...] = ()) -> Path:
    cfg_dir = tmp / "configs"
    shutil.copytree(ROOT / "configs", cfg_dir)
    # synthetic data covers a different period: derive splits from the data instead
    (cfg_dir / "splits.yaml").unlink(missing_ok=True)
    data = yaml.safe_load((cfg_dir / "data.yaml").read_text())
    data["data_dir"] = str(tmp / "data")
    data["history_start_utc"] = "2020-01-01T00:00:00Z"
    data["timeframes"] = ["1h", "4h"]
    data["symbols"] = ["BTC/USDT", "ETH/USDT", *extra_symbols]  # what the store holds
    (cfg_dir / "data.yaml").write_text(yaml.safe_dump(data))
    bt = yaml.safe_load((cfg_dir / "backtest.yaml").read_text())
    bt["reports_dir"] = str(tmp / "reports")
    (cfg_dir / "backtest.yaml").write_text(yaml.safe_dump(bt))
    (cfg_dir / "strategies" / "small_trend_4h.yaml").write_text(yaml.safe_dump(SMALL_TREND))
    store = CandleStore(tmp / "data")
    for seed, sym in enumerate(("BTC/USDT", "ETH/USDT", *extra_symbols), start=1):
        r1 = hourly_rows(n_hours, seed)
        for tf, rows in (("1h", r1), ("4h", to_4h(r1))):
            df = candles_from_ohlcv(
                rows,
                exchange="binance",
                symbol=sym,
                timeframe=tf,
                server_time_ms=START_MS + (n_hours + 10) * H_MS,
                source_id="synthetic-test",
                ingested_at=pd.Timestamp("2026-01-01", tz="UTC").to_pydatetime(),
            )
            store.upsert(df)
    return cfg_dir
