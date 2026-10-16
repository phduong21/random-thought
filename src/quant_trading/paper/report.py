"""Paper operations report (requirements 12.2) and ``signals --latest``."""

from __future__ import annotations

import json
from typing import Any

import pandas as pd

LABEL = "PAPER / SIMULATED — no real orders were placed"


def latest_signals(db: Any) -> list[dict[str, Any]]:
    rows = db.query(
        """SELECT d.* FROM decisions d JOIN (
               SELECT account, symbol, MAX(signal_close_utc) AS m FROM decisions
               GROUP BY account, symbol) x
           ON d.account = x.account AND d.symbol = x.symbol AND d.signal_close_utc = x.m
           ORDER BY d.account, d.symbol"""
    )
    out = []
    for r in rows:
        rec = json.loads(r["record_json"])
        out.append(
            {
                "account": r["account"],
                "symbol": r["symbol"],
                "timeframe": r["timeframe"],
                "candle_close_utc": r["signal_close_utc"],
                "action": rec["display_action"],
                "reason_codes": rec["reason_codes"],
                "execution_status": rec["execution_status"],
                "stop_loss_price": rec["stop_loss_price"],
                "risk": rec["risk"]["status"],
            }
        )
    return out


def format_signals(signals: list[dict[str, Any]]) -> str:
    if not signals:
        return f"{LABEL}\nno decisions persisted yet\n"
    lines = [LABEL]
    for s in signals:
        lines.append(
            f"{s['candle_close_utc']} {s['symbol']} {s['timeframe']} {s['action']} "
            f"[{', '.join(s['reason_codes'])}] status={s['execution_status']} "
            f"risk={s['risk']} stop={s['stop_loss_price']}  ({s['account']})"
        )
    return "\n".join(lines) + "\n"


def operations_report(trader: Any, reconciliation: dict[str, dict] | None = None) -> str:
    db = trader.db
    lines = ["# Paper operations report", "", f"> **{LABEL}.** Virtual account only.", ""]
    cyc = db.query("SELECT * FROM cycles ORDER BY id DESC LIMIT 1")
    lines += ["## Process and data health"]
    if cyc:
        c = cyc[0]
        lines.append(
            f"- Last cycle: {c['started_at_utc']} → {c['finished_at_utc']} status **{c['status']}**"
        )
        detail = json.loads(c["detail_json"] or "{}")
        lines.append(
            f"- Stale data: {detail.get('stale')}; rejected: {detail.get('rejected')}; "
            f"fetch failures: {detail.get('fetch_failures')}"
        )
    for symbol, tf in trader._pairs():
        df = trader.store.read(trader.data_cfg.exchange, symbol, tf)
        last = df["close_time_utc"].max() if not df.empty else None
        lines.append(
            f"- {symbol} {tf}: latest closed candle closes at "
            f"{last.isoformat() if last is not None else 'n/a'}"
        )
    for acct in db.query("SELECT * FROM accounts"):
        a = acct["account"]
        eq = pd.DataFrame(
            db.query("SELECT * FROM equity WHERE account=? ORDER BY close_time_utc", (a,))
        )
        lines += [
            "",
            f"## Account `{a}`",
            f"- Strategy {acct['strategy_path']} on {acct['symbols']}; paper start "
            f"{acct['paper_start_utc']}; initial virtual equity "
            f"{acct['initial_equity']:,.2f} USDT",
        ]
        if not eq.empty:
            last = eq.iloc[-1]
            peak = max(eq["equity"].max(), acct["initial_equity"])
            lines.append(
                f"- Equity {last['equity']:,.2f} USDT; cash {last['cash']:,.2f}; gross exposure "
                f"{last['gross_exposure']:,.2f}; open positions {int(last['open_positions'])}; "
                f"drawdown from peak {last['equity'] / peak - 1:.2%}; entries paused: "
                f"{bool(last['entries_paused'])}"
            )
        else:
            lines.append("- No closed paper bars yet.")
        sigs = [s for s in latest_signals(db) if s["account"] == a]
        lines.append("- Latest signals:")
        lines += [
            f"  - {s['candle_close_utc']} {s['symbol']} **{s['action']}** {s['reason_codes']}"
            for s in sigs
        ] or ["  - none"]
        orders = db.query(
            "SELECT record_json FROM orders WHERE account=? ORDER BY event_time_utc", (a,)
        )
        recs = [json.loads(o["record_json"]) for o in orders]
        filled = [r for r in recs if r["status"] == "FILLED"]
        cancelled = [r for r in recs if r["status"] == "CANCELLED"]
        fees = sum(r["fee_usdt"] or 0 for r in filled)
        slip = sum(r["slippage_usdt"] or 0 for r in filled)
        lines.append(
            f"- Simulated fills: {len(filled)} (fees {fees:,.2f}, est. slippage "
            f"{slip:,.2f} USDT); cancelled entries: {len(cancelled)}"
        )
        blocked = db.query(
            "SELECT record_json FROM decisions WHERE account=? AND action='NO_TRADE'", (a,)
        )
        risk_rej = [json.loads(b["record_json"]) for b in blocked]
        risk_rej = [
            r
            for r in risk_rej
            if r["risk"]["status"] == "REJECTED"
            or "COOLDOWN_ACTIVE" in r["reason_codes"]
            or "DRAWDOWN_CIRCUIT_BREAKER" in r["reason_codes"]
        ]
        lines.append(f"- Entries blocked by risk/cooldown/breaker: {len(risk_rej)}")
        for r in filled[-10:]:
            lines.append(
                f"  - {r['event_time_utc']} {r['symbol']} {r['side']} qty "
                f"{r['quantity']:.6f} @ {r['fill_price']:,.4f} fee {r['fee_usdt']:.4f} "
                f"{r['reason_codes']}"
            )
        if reconciliation and a in reconciliation:
            rc = reconciliation[a]
            lines.append(
                f"- Paper vs backtest (same candles, frozen config): "
                f"{rc['decisions_compared']} decisions compared, "
                f"{len(rc['decision_mismatches'])} decision mismatches, "
                f"{len(rc['order_mismatches'])} order mismatches"
            )
    alerts = db.alerts(20)
    lines += ["", "## Warnings, outages, reconciliation errors (latest 20)"]
    lines += [f"- {x['time_utc']} {x['severity']} {x['code']}: {x['message']}" for x in alerts] or [
        "- none"
    ]
    return "\n".join(lines) + "\n"
