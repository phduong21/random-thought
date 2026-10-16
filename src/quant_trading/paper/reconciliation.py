"""Paper vs. backtest reconciliation (requirements 11.3, STRATEGY_SPEC 11.2).

Replays the frozen configuration as an ordinary BACKTEST over the paper period and compares it,
candle by candle, with what paper mode persisted. Any difference must be explained (data
revision, missed/late bars, manual breaker reset, or a bug).
"""

from __future__ import annotations

import json
from typing import Any

import pandas as pd

from quant_trading.backtest.costs import CostModel
from quant_trading.backtest.engine import BacktestEngine, EngineConfig
from quant_trading.config import StrategyConfig, load_config
from quant_trading.features.feature_pipeline import compute_features
from quant_trading.paper.store import iso
from quant_trading.risk.engine import RiskEngine
from quant_trading.strategies import build_strategy


def reconcile_account(trader: Any, account: str) -> dict[str, Any]:
    acct = trader.db.query("SELECT * FROM accounts WHERE account=?", (account,))[0]
    sc = load_config(acct["strategy_path"], StrategyConfig)
    symbols = acct["symbols"].split(",")
    start = pd.Timestamp(acct["paper_start_utc"])
    from quant_trading.data.validation import assess_dataset, validate_candles

    def load(symbol: str, tf: str):
        df = trader.store.read(trader.data_cfg.exchange, symbol, tf)
        a = assess_dataset(validate_candles(df, tf), trader.data_cfg.quality)
        return df, [(g.first_open, g.last_open) for g in a.segments]

    htf = getattr(sc.parameters, "htf_timeframe", None)
    frames = {}
    for s in symbols:
        df, segs = load(s, sc.timeframe)
        hdf, hsegs = load(s, htf) if htf else (None, None)
        frames[s] = compute_features(df, sc, segs, htf_candles=hdf, htf_segments=hsegs)
    costs = CostModel.from_config(trader.costs_cfg)
    risk = RiskEngine(
        trader.risk_cfg,
        costs,
        {s: trader.markets.markets[s] for s in symbols},
        acct["initial_equity"],
    )
    bt = BacktestEngine(
        build_strategy(sc),
        risk,
        costs,
        EngineConfig("RECONCILE", acct["initial_equity"], start=start, close_out_at_end=False),
    ).run(frames)
    paper_dec = {
        (r["symbol"], r["signal_close_utc"]): json.loads(r["record_json"])
        for r in trader.db.query("SELECT * FROM decisions WHERE account=?", (account,))
    }
    bt_dec = {
        (d.symbol, d.signal_candle_close_utc.isoformat()): d.to_record() for d in bt.decisions
    }
    mismatches = []
    for key in sorted(set(paper_dec) | set(bt_dec)):
        p, b = paper_dec.get(key), bt_dec.get(key)
        if p is None or b is None:
            mismatches.append(
                {"candle": key, "issue": "missing in " + ("paper" if p is None else "backtest")}
            )
            continue
        for f in ("action", "reason_codes", "execution_status", "stop_loss_price"):
            if p[f] != b[f]:
                mismatches.append({"candle": key, "field": f, "paper": p[f], "backtest": b[f]})
    paper_fills = sorted(
        (
            r["symbol"],
            r["event_time_utc"],
            r["side"],
            r["status"],
            round(json.loads(r["record_json"])["fill_price"] or 0, 8),
        )
        for r in trader.db.query("SELECT * FROM orders WHERE account=?", (account,))
    )
    bt_fills = sorted(
        (o.symbol, iso(o.event_time_utc), o.side, o.status, round(o.fill_price or 0, 8))
        for o in bt.orders
    )
    # Only decisions that are inside the persisted range can be compared.
    return {
        "account": account,
        "decisions_compared": len(set(paper_dec) & set(bt_dec)),
        "decision_mismatches": mismatches,
        "orders_paper": len(paper_fills),
        "orders_backtest": len(bt_fills),
        "order_mismatches": [x for x in paper_fills if x not in bt_fills]
        + [x for x in bt_fills if x not in paper_fills],
        "explanation_required": bool(mismatches) or paper_fills != bt_fills,
    }
