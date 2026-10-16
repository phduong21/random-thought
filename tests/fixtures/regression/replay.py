"""Replay Strategy A + risk engine over the frozen regression dataset."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pandas as pd

from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.engine import BacktestEngine, EngineConfig
from quant_trading.config import MarketSpec, RiskConfig, StrategyConfig, load_config
from quant_trading.data.schema import candles_from_ohlcv
from quant_trading.features.feature_pipeline import compute_features
from quant_trading.reporting.report import trades_frame
from quant_trading.risk.engine import RiskEngine
from quant_trading.strategies import build_strategy

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
MARKET = MarketSpec(
    tick_size=Decimal("0.01"),
    qty_step=Decimal("0.00001"),
    min_qty=Decimal("0.00001"),
    max_qty=Decimal("9000"),
    min_notional=Decimal("5"),
)


def load_frozen() -> pd.DataFrame:
    raw = pd.read_csv(HERE / "btc_4h_frozen.csv")
    rows = raw[["open_ms", "open", "high", "low", "close", "volume"]].values.tolist()
    return candles_from_ohlcv(
        rows,
        exchange="binance",
        symbol="BTC/USDT",
        timeframe="4h",
        server_time_ms=int(raw["open_ms"].iloc[-1]) + 10 * 14_400_000,
        source_id="frozen-fixture",
        ingested_at=pd.Timestamp("2026-01-01", tz="UTC").to_pydatetime(),
    )


def replay(candles: pd.DataFrame | None = None):
    candles = load_frozen() if candles is None else candles
    strat_cfg = load_config(HERE / "strategy.yaml", StrategyConfig)
    risk_cfg = load_config(ROOT / "configs" / "risk.yaml", RiskConfig)
    costs = CostModel(0.001, 0.0005)
    seg = [(candles["open_time_utc"].min(), candles["open_time_utc"].max())]
    feats = compute_features(candles, strat_cfg, seg)
    engine = BacktestEngine(
        build_strategy(strat_cfg),
        RiskEngine(risk_cfg, costs, {"BTC/USDT": MARKET}, 10_000.0),
        costs,
        EngineConfig("regression", 10_000.0),
    )
    return engine.run({"BTC/USDT": feats})


if __name__ == "__main__":
    res = replay()
    trades_frame(res).to_csv(HERE / "expected_trades.csv", index=False, float_format="%.8f")
    print(len(res.trades), res.final_equity)
