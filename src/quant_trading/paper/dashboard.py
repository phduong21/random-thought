"""Local, read-only paper dashboard: what the algorithm says to do now, and how the virtual
account is doing.

The page explains the latest persisted PAPER decision for each symbol in plain language (buy /
hold / sell / stay out, with the levels that matter). It only reads ``state/paper.sqlite`` and the
local candle store. It binds to 127.0.0.1, has no endpoint that changes state, and never talks to
an exchange's trading API. ``serve`` can also run the paper loop in a background thread so the
virtual account follows the suggestions by itself.
"""

from __future__ import annotations

import contextlib
import gzip
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pandas as pd

from quant_trading.data.schema import timeframe_delta
from quant_trading.logging_utils import get_logger, log_event
from quant_trading.paper.mobile import app_state, assets
from quant_trading.paper.report import LABEL
from quant_trading.paper.simulator import account_id
from quant_trading.paper.store import iso, now_iso

log = get_logger("dashboard")

HOST = "127.0.0.1"  # default: only this machine (a container passes --host 0.0.0.0)
HTML_PATH = Path(__file__).with_name("dashboard.html")
# Re-run a cycle at least this often even when no candle is due (detects fetch outages).
RECHECK_AFTER = timedelta(minutes=15)
# A candle is fetched a little after it closes so the exchange has finalised it.
CLOSE_GRACE = timedelta(seconds=20)
# A suggestion is outdated when the next candle should have been processed by now.
OUTDATED_AFTER = timedelta(minutes=10)
# /api/state is rebuilt at most this often (the page polls every 30 s).
STATE_TTL_SECONDS = 10.0
# The loop is unhealthy when its thread died, or no tick completed for this long (a tick is at
# most a few minutes even with exchange retries). Railway only calls the healthcheck at deploy
# time, so the watchdog exits the process instead and the ALWAYS restart policy restarts it;
# the replay is idempotent, so a restart loses nothing.
LOOP_STALE_AFTER_SECONDS = 45 * 60.0
LOOP_STARTUP_GRACE_SECONDS = 20 * 60.0  # first tick may include a full history download
WATCHDOG_INTERVAL_SECONDS = 30.0


class LoopMonitor:
    """Liveness of the background paper loop, from in-process monotonic time."""

    def __init__(
        self,
        *,
        stale_after: float = LOOP_STALE_AFTER_SECONDS,
        startup_grace: float = LOOP_STARTUP_GRACE_SECONDS,
        clock=time.monotonic,
    ) -> None:
        self.stale_after = stale_after
        self.startup_grace = startup_grace
        self.clock = clock
        self.started = clock()
        self.last_beat: float | None = None
        self.thread: threading.Thread | None = None

    def beat(self) -> None:
        self.last_beat = self.clock()

    def health(self) -> tuple[bool, str]:
        if self.thread is None:
            return True, "page only (loop disabled)"
        if not self.thread.is_alive():
            return False, "paper loop thread stopped"
        now = self.clock()
        if self.last_beat is None:
            if now - self.started > self.startup_grace:
                return False, "paper loop has not completed a tick since start"
            return True, "starting"
        age = now - self.last_beat
        if age > self.stale_after:
            return False, f"paper loop last ticked {age:.0f}s ago"
        return True, "ok"


def watchdog(
    monitor: LoopMonitor,
    stop: threading.Event,
    *,
    interval: float = WATCHDOG_INTERVAL_SECONDS,
    exit_process=os._exit,
    trader: Any = None,
) -> None:
    """Exit the process when the loop is unhealthy so the platform restarts the container."""
    while not stop.wait(interval):
        ok, reason = monitor.health()
        if ok:
            continue
        log_event(log, logging.CRITICAL, "paper loop unhealthy; exiting for restart", error=reason)
        if trader is not None:
            # best effort: the exit below matters more than recording the alert
            with contextlib.suppress(Exception):
                trader.db.alert("CRITICAL", "LOOP_UNHEALTHY", f"{reason}; process restarted")
        exit_process(1)
        return


REASON_VI: dict[str, str] = {
    "DATA_NOT_READY": "dữ liệu chưa sẵn sàng",
    "DATA_GAP": "thiếu nến trong dữ liệu",
    "STALE_MARKET_DATA": "dữ liệu thị trường bị cũ",
    "INDICATOR_WARMUP": "chỉ báo chưa đủ dữ liệu khởi động",
    "NO_ENTRY_SETUP": "chưa có tín hiệu mua",
    "POSITION_ALREADY_OPEN": "đang có vị thế",
    "COOLDOWN_ACTIVE": "đang nghỉ sau khi dính stop",
    "ENTRY_GAP_TOO_LARGE": "giá mở nến mới nhảy quá xa, bỏ lệnh",
    "BREAKOUT_FAILED_AT_NEXT_OPEN": "giá mở nến mới rơi lại dưới mức phá đỉnh, bỏ lệnh",
    "INVALID_STOP": "mức stop không hợp lệ",
    "INSUFFICIENT_CASH": "không đủ tiền mặt",
    "BELOW_MIN_NOTIONAL": "lệnh nhỏ hơn mức tối thiểu của sàn",
    "POSITION_NOTIONAL_LIMIT": "chạm giới hạn giá trị mỗi vị thế",
    "GROSS_EXPOSURE_LIMIT": "chạm giới hạn tổng vốn đang đầu tư",
    "OPEN_RISK_LIMIT": "chạm giới hạn tổng rủi ro đang mở",
    "MAX_OPEN_POSITIONS": "đã đủ số vị thế tối đa",
    "DRAWDOWN_CIRCUIT_BREAKER": "bộ ngắt sụt giảm vốn đang bật, tạm dừng mua",
    "ENTRY_CANCELLED_DATA_GAP": "hủy lệnh mua vì thiếu nến",
    "EXIT_DELAYED_DATA_GAP": "lệnh bán bị trễ vì thiếu nến",
    "ENTRY_PENDING": "lệnh mua chờ khớp",
    "EXIT_PENDING": "lệnh bán chờ khớp",
    "POSITION_HELD": "tiếp tục giữ",
    "STOP_LOSS": "chạm stop-loss",
    "STOP_LOSS_GAP": "giá mở nhảy qua stop-loss",
    "DONCHIAN_EXIT": "giá đóng thủng đáy kênh thoát",
    "SLOW_TREND_FAILURE": "giá đóng dưới EMA chậm (xu hướng gãy)",
    "CHANDELIER_EXIT": "giá đóng dưới mức chandelier (đỉnh gần nhất − 3 ATR)",
    "MARKET_REGIME_PASSED": "BTC cũng đang trong xu hướng tăng",
    "HTF_REGIME_PASSED": "xu hướng 4h đang tăng",
    "PULLBACK_SETUP_CONFIRMED": "vừa có nhịp quá bán ngắn (RSI3 thấp)",
    "REVERSAL_CONFIRMED": "nến đảo chiều: đóng trên đỉnh nến trước",
    "PULLBACK_TRIGGER_FAILED_AT_NEXT_OPEN": "giá mở nến sau thủng đáy nến tín hiệu, hủy lệnh",
    "HTF_REGIME_EXIT": "xu hướng 4h gãy (đóng dưới EMA chậm 4h)",
    "RETURN_TO_MEAN": "giá về lại trung bình",
    "RSI_RECOVERY_EXIT": "RSI đã hồi phục",
    "MAX_HOLDING_PERIOD": "giữ quá thời gian tối đa",
    "END_OF_DATA": "hết dữ liệu",
    "TREND_FILTER_PASSED": "xu hướng tăng đạt điều kiện",
    "CLOSE_BREAKOUT_CONFIRMED": "giá đóng phá đỉnh",
    "UPTREND_REGIME_PASSED": "đang trong xu hướng tăng dài hạn",
    "OVERSOLD_RECOVERY_CONFIRMED": "hồi phục từ vùng quá bán",
}

RULE_VI: dict[str, str] = {
    "close_above_ema_slow": "Giá đóng trên EMA chậm",
    "ema_fast_above_ema_slow": "EMA nhanh nằm trên EMA chậm",
    "close_above_breakout_level": "Giá đóng vượt đỉnh của các nến trước",
    "close_below_exit_channel_low": "Giá đóng thủng đáy kênh thoát",
    "close_below_ema_slow": "Giá đóng dưới EMA chậm",
    # Strategy C (trend_pullback, 1h)
    "htf_close_above_ema_slow": "Giá 4h đóng trên EMA100 của 4h",
    "htf_ema_fast_above_ema_slow": "EMA20 4h nằm trên EMA100 4h",
    "oversold_setup": "Vừa có nhịp quá bán ngắn (RSI3 ≤ ngưỡng) trong vài nến trước",
    "close_above_prev_high": "Nến đóng trên đỉnh của nến trước",
    "close_above_open": "Nến tăng (đóng cao hơn mở)",
    "htf_close_below_ema_slow": "Xu hướng 4h gãy (đóng dưới EMA100 4h)",
    "max_holding_bars_reached": "Đã giữ đủ thời gian tối đa",
}

BLOCKING = {
    "COOLDOWN_ACTIVE",
    "DRAWDOWN_CIRCUIT_BREAKER",
    "INSUFFICIENT_CASH",
    "BELOW_MIN_NOTIONAL",
    "POSITION_NOTIONAL_LIMIT",
    "GROSS_EXPOSURE_LIMIT",
    "OPEN_RISK_LIMIT",
    "MAX_OPEN_POSITIONS",
    "INVALID_STOP",
    "DATA_GAP",
    "DATA_NOT_READY",
    "STALE_MARKET_DATA",
    "INDICATOR_WARMUP",
}


def vi(text: str) -> str:
    """Turn 1,234.5 into 1.234,5: one number style everywhere, so no price is misread."""
    return text.translate(str.maketrans(",.", ".,"))


def fmt_price(x: float | None) -> str:
    if x is None:
        return "n/a"
    # enough decimals for low-priced coins (XRP, ADA, DOGE) without cluttering BTC/ETH
    return vi(f"{x:,.2f}" if abs(x) >= 10 else f"{x:.4f}" if abs(x) >= 1 else f"{x:.6f}")


def reasons_vi(codes: list[str]) -> str:
    return "; ".join(REASON_VI.get(c, c) for c in codes)


# --------------------------------------------------------------------------------------
# positions and advice
# --------------------------------------------------------------------------------------


def open_positions(orders: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Positions implied by the FILLED order events (long-only, one position per symbol)."""
    pos: dict[str, dict[str, Any]] = {}
    for o in sorted(orders, key=lambda r: (r["event_time_utc"], r["side"] != "SELL")):
        if o["status"] != "FILLED":
            continue
        if o["side"] == "BUY":
            pos[o["symbol"]] = {
                "quantity": o["quantity"],
                "entry_price": o["fill_price"],
                "entry_time_utc": iso(o["event_time_utc"]),
                "notional_usdt": o["notional_usdt"],
            }
        else:
            pos.pop(o["symbol"], None)
    return pos


def trade_rows(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order events for display, oldest first; a SELL carries the round trip's realized P/L
    (sell notional - fees - buy notional), matching the virtual account's cash accounting."""
    rows, buys = [], {}
    for o in sorted(orders, key=lambda r: (r["event_time_utc"], r["side"] != "SELL")):
        pnl = None
        filled = o["status"] == "FILLED"
        if filled and o["side"] == "BUY":
            buys[o["symbol"]] = o
            text = "mua theo tín hiệu của thuật toán"
        else:
            text = reasons_vi([str(c) for c in o["reason_codes"]])
        if filled and o["side"] == "SELL" and o["symbol"] in buys:
            b = buys.pop(o["symbol"])
            pnl = (o["notional_usdt"] - (o["fee_usdt"] or 0)) - (
                b["notional_usdt"] + (b["fee_usdt"] or 0)
            )
        rows.append(
            {
                "t": iso(o["event_time_utc"]),
                "symbol": o["symbol"],
                "side": o["side"],
                "status": o["status"],
                "price": o["fill_price"],
                "quantity": o["quantity"],
                "notional": o["notional_usdt"],
                "fee": o["fee_usdt"],
                "pnl": pnl,
                "text": text,
            }
        )
    return rows


def advise(
    decision: dict[str, Any] | None,
    position: dict[str, Any] | None,
    *,
    params: dict[str, Any],
    equity: float | None,
    strategy: str = "trend_breakout",
) -> dict[str, Any]:
    """Turn the latest persisted decision into a plain-language suggestion.

    ``kind`` is one of BUY / SELL / HOLD / WAIT / BLOCKED / STOPPED / NO_DATA. The text only
    restates what the frozen algorithm decided; it is not financial advice.
    """
    if decision is None:
        return {
            "kind": "NO_DATA",
            "headline": "Chưa có quyết định nào",
            "steps": ["Đợi nến đầu tiên đóng sau thời điểm bắt đầu paper."],
            "conditions": [],
        }
    action = decision["action"]
    codes = list(decision["reason_codes"])
    f = decision.get("features") or {}
    close, atr = f.get("close"), f.get("atr")
    rules = decision.get("rule_results") or {}
    order = list(RULE_VI)  # logical order, not the alphabetical order of the stored JSON
    conditions = [
        {"label": RULE_VI.get(k, k), "ok": rules[k]}
        for k in sorted(rules, key=lambda k: order.index(k) if k in order else len(order))
        if k != "features_finite" and rules[k] is not None
    ]

    if action == "ENTER_LONG":
        sz = decision.get("position_sizing") or {}
        stop_mult = params.get("initial_stop_atr_multiple")
        level = f.get("breakout_level")
        gap = params.get("max_entry_gap_atr")
        steps = []
        if strategy == "trend_pullback" and None not in (gap, close, atr, f.get("low")):
            steps.append(
                f"Mua ở giá mở của nến mới, chỉ khi giá mở cao hơn {fmt_price(f['low'])} (đáy "
                f"nến tín hiệu) và không quá {fmt_price(close + gap * atr)}; ngoài khoảng này "
                f"thuật toán bỏ lệnh."
            )
        elif level is not None and gap is not None and close is not None and atr is not None:
            steps.append(
                f"Mua ở giá mở của nến mới, chỉ khi giá mở nằm trong khoảng "
                f"{fmt_price(level)} – {fmt_price(close + gap * atr)} (ngoài khoảng này thuật "
                f"toán bỏ lệnh)."
            )
        else:
            steps.append("Mua ở giá mở của nến mới.")
        qty, notional = sz.get("quantity"), sz.get("notional_usdt")
        if qty is not None and notional is not None:
            share = f" (≈ {vi(f'{notional / equity:.1%}')} vốn)" if equity else ""
            size = f"{vi(f'{qty:.5f}')} ≈ {fmt_price(notional)} USDT{share}"
            steps.append(f"Khối lượng trên tài khoản mẫu: {size}.")
        if stop_mult is not None and atr is not None:
            steps.append(
                f"Đặt stop-loss = giá mua thực tế − {fmt_price(stop_mult * atr)} "
                f"(≈ {fmt_price(decision.get('stop_loss_price'))})."
            )
        if sz.get("risk_budget_usdt") is not None and equity:
            risk = sz["risk_budget_usdt"] / equity
            steps.append(f"Rủi ro nếu dính stop ≈ {vi(f'{risk:.1%}')} vốn.")
        return {
            "kind": "BUY",
            "headline": "Tín hiệu MUA",
            "steps": steps,
            "why": reasons_vi(codes),
            "conditions": conditions,
        }

    if action == "EXIT_LONG":
        if decision["execution_status"] == "STOP_TRIGGERED":
            return {
                "kind": "STOPPED",
                "headline": "Đã chạm stop-loss, vị thế đã bán",
                "steps": [
                    f"Stop {fmt_price(decision.get('stop_loss_price'))} bị chạm trong nến vừa rồi.",
                    "Thuật toán nghỉ vài nến trước khi xét mua lại.",
                ],
                "why": reasons_vi(codes),
                "conditions": conditions,
            }
        return {
            "kind": "SELL",
            "headline": "Tín hiệu BÁN",
            "steps": ["Bán toàn bộ vị thế ở giá mở của nến mới."],
            "why": reasons_vi(codes),
            "conditions": conditions,
        }

    if action == "HOLD" and strategy == "trend_pullback":
        stop = fmt_price(decision.get("stop_loss_price"))
        steps = [f"Giữ stop-loss tại {stop} (bán ngay nếu giá chạm)."]
        if f.get("exit_channel_low") is not None:
            steps.append(
                f"Bán nếu một nến 1h đóng dưới {fmt_price(f['exit_channel_low'])} "
                f"(đáy {params.get('exit_channel_lookback')} nến trước, cập nhật mỗi giờ)."
            )
        if f.get("htf_ema_slow") is not None:
            steps.append(f"Bán nếu nến 4h đóng dưới EMA100 4h ≈ {fmt_price(f['htf_ema_slow'])}.")
        if params.get("max_holding_bars"):
            steps.append(f"Giữ tối đa {params['max_holding_bars']} nến 1h rồi bán.")
        return {
            "kind": "HOLD",
            "headline": "GIỮ vị thế",
            "steps": steps,
            "why": "Chưa có điều kiện thoát nào xảy ra.",
            "conditions": conditions,
        }

    if action == "HOLD":
        stop = decision.get("stop_loss_price")
        exit_levels = [x for x in (f.get("exit_channel_low"), f.get("ema_slow")) if x is not None]
        steps = [f"Giữ stop-loss tại {fmt_price(stop)} (bán ngay nếu giá chạm)."]
        if exit_levels:
            steps.append(
                f"Bán nếu một nến đóng dưới khoảng {fmt_price(max(exit_levels))} "
                f"(mức này cập nhật theo từng nến)."
            )
        return {
            "kind": "HOLD",
            "headline": "GIỮ vị thế",
            "steps": steps,
            "why": "Chưa có điều kiện thoát nào xảy ra.",
            "conditions": conditions,
        }

    # NO_TRADE
    blockers = [c for c in codes if c in BLOCKING]
    candidate = any(
        c in codes
        for c in ("CLOSE_BREAKOUT_CONFIRMED", "OVERSOLD_RECOVERY_CONFIRMED", "REVERSAL_CONFIRMED")
    )
    if candidate or blockers:
        return {
            "kind": "BLOCKED",
            "headline": "Có tín hiệu mua nhưng bị chặn" if candidate else "Đứng ngoài",
            "steps": [f"Lý do: {reasons_vi(blockers or codes)}."],
            "why": reasons_vi(codes),
            "conditions": conditions,
        }
    steps = ["Không làm gì, chờ nến tiếp theo."]
    if strategy == "trend_pullback":
        regime = rules.get("htf_close_above_ema_slow") and rules.get("htf_ema_fast_above_ema_slow")
        if not rules:
            pass
        elif not regime:
            steps.append("Xu hướng 4h chưa tăng: thuật toán chỉ mua khi 4h đang tăng.")
        elif rules.get("oversold_setup") and f.get("high") is not None:
            steps.append(
                f"Đã có nhịp quá bán; tín hiệu mua cần một nến 1h tăng đóng trên "
                f"{fmt_price(f['high'])}."
            )
        else:
            steps.append(
                "Xu hướng 4h đang tăng; chờ một nhịp giảm ngắn (RSI3 rất thấp) rồi đảo chiều."
            )
        return {
            "kind": "WAIT",
            "headline": "Đứng ngoài",
            "steps": steps,
            "why": reasons_vi(codes),
            "conditions": conditions,
        }
    level = f.get("breakout_level")
    trend_ok = rules.get("close_above_ema_slow") and rules.get("ema_fast_above_ema_slow")
    if level is not None and trend_ok:
        steps.append(f"Xu hướng đã tăng; tín hiệu mua cần một nến đóng trên {fmt_price(level)}.")
    elif rules:
        steps.append("Xu hướng chưa đủ điều kiện tăng.")
    return {
        "kind": "WAIT",
        "headline": "Đứng ngoài",
        "steps": steps,
        "why": reasons_vi(codes),
        "conditions": conditions,
    }


# --------------------------------------------------------------------------------------
# state
# --------------------------------------------------------------------------------------


def _latest_decisions(db: Any, account: str) -> dict[str, dict[str, Any]]:
    rows = db.query(
        """SELECT d.symbol, d.record_json FROM decisions d JOIN (
               SELECT symbol, MAX(signal_close_utc) AS m FROM decisions WHERE account=?
               GROUP BY symbol) x
           ON d.symbol = x.symbol AND d.signal_close_utc = x.m WHERE d.account=?""",
        (account, account),
    )
    return {r["symbol"]: json.loads(r["record_json"]) for r in rows}


def _benchmark(
    closes: dict[str, pd.DataFrame], start: pd.Timestamp, times: list[pd.Timestamp]
) -> list[float | None]:
    """Equal-weight buy-and-hold of the account's symbols from the paper start (no costs)."""
    ratios = []
    for df in closes.values():
        s = df.set_index("close_time_utc")["close"].sort_index()
        base = s[s.index <= start]
        if base.empty:
            return [None] * len(times)
        aligned = s.reindex(times, method="ffill")
        ratios.append(aligned / base.iloc[-1])
    mean = pd.concat(ratios, axis=1).mean(axis=1)
    return [None if pd.isna(v) else float(v) for v in mean]


def _exit_level(decision: dict[str, Any] | None) -> float | None:
    """A 4h close below this ends a trend trade: the exit channel or the slow EMA."""
    f = (decision or {}).get("features") or {}
    levels = [x for x in (f.get("exit_channel_low"), f.get("ema_slow")) if x is not None]
    return max(levels) if levels else None


def build_state(trader: Any) -> dict[str, Any]:
    db = trader.db
    now = pd.Timestamp(trader.clock())
    cycles = db.query("SELECT * FROM cycles ORDER BY id DESC LIMIT 1")
    last_cycle = None
    if cycles:
        c = cycles[0]
        last_cycle = {
            "started_at_utc": c["started_at_utc"],
            "finished_at_utc": c["finished_at_utc"],
            "status": c["status"],
            "detail": json.loads(c["detail_json"] or "{}"),
        }
    candles: dict[tuple[str, str], pd.DataFrame] = {}
    for symbol, tf in trader._pairs():
        candles[(symbol, tf)] = trader.store.read(trader.data_cfg.exchange, symbol, tf)

    accounts = []
    for ps, sc in trader.strategies:
        acct = account_id(sc, list(ps.symbols))
        meta = db.query("SELECT * FROM accounts WHERE account=?", (acct,))
        tf = timeframe_delta(sc.timeframe)
        initial = trader.cfg.initial_equity_usdt
        eq = db.query("SELECT * FROM equity WHERE account=? ORDER BY close_time_utc", (acct,))
        latest = eq[-1] if eq else None
        equity = latest["equity"] if latest else initial
        peak = max([initial, *(e["equity"] for e in eq)])
        start = pd.Timestamp(meta[0]["paper_start_utc"]) if meta else None
        times = [pd.Timestamp(e["close_time_utc"]) for e in eq]
        closes = {s: candles[(s, sc.timeframe)] for s in ps.symbols}
        bench = (
            _benchmark(closes, start, [start, *times])
            if start is not None and all(not d.empty for d in closes.values())
            else []
        )
        curve = []
        if start is not None:
            curve.append(
                {
                    "t": start.isoformat(),
                    "equity": initial,
                    "benchmark": initial * bench[0] if bench and bench[0] else None,
                }
            )
            for i, e in enumerate(eq):
                b = bench[i + 1] if bench else None
                curve.append(
                    {
                        "t": e["close_time_utc"],
                        "equity": e["equity"],
                        "benchmark": initial * b if b is not None else None,
                    }
                )
        orders = [
            json.loads(o["record_json"])
            for o in db.query(
                "SELECT record_json FROM orders WHERE account=? ORDER BY event_time_utc", (acct,)
            )
        ]
        positions = open_positions(orders)
        decisions = _latest_decisions(db, acct)
        params = sc.parameters.model_dump()
        symbols = []
        for s in ps.symbols:
            df = closes[s]
            last_close_time = df["close_time_utc"].max() if not df.empty else None
            last_close = (
                float(df.loc[df["close_time_utc"].idxmax(), "close"]) if not df.empty else None
            )
            d = decisions.get(s)
            pos = positions.get(s)
            if pos is not None and last_close is not None:
                pos = {
                    **pos,
                    "mark_price": last_close,
                    "unrealized_usdt": pos["quantity"] * (last_close - pos["entry_price"]),
                    "unrealized_pct": last_close / pos["entry_price"] - 1,
                }
            decided_at = pd.Timestamp(d["signal_candle_close_utc"]) if d else None
            valid_until = decided_at + tf if decided_at is not None else None
            symbols.append(
                {
                    "symbol": s,
                    "timeframe": sc.timeframe,
                    "last_close": last_close,
                    "last_close_time_utc": last_close_time.isoformat()
                    if last_close_time is not None
                    else None,
                    "decision_close_utc": decided_at.isoformat()
                    if decided_at is not None
                    else None,
                    "valid_until_utc": valid_until.isoformat() if valid_until is not None else None,
                    "outdated": bool(
                        valid_until is not None and now > valid_until + OUTDATED_AFTER
                    ),
                    "position": pos,
                    "exit_level": _exit_level(d),
                    "advice": advise(d, pos, params=params, equity=equity, strategy=sc.name),
                }
            )
        journal = []
        for r in db.query(
            "SELECT record_json FROM decisions WHERE account=? "
            "ORDER BY signal_close_utc DESC, symbol LIMIT 120",
            (acct,),
        ):
            rec = json.loads(r["record_json"])
            journal.append(
                {
                    "t": iso(rec["signal_candle_close_utc"]),
                    "symbol": rec["symbol"],
                    "action": rec["display_action"],
                    "routine": rec["reason_codes"] in (["NO_ENTRY_SETUP"], ["POSITION_HELD"]),
                    "text": reasons_vi(rec["reason_codes"]),
                    "close": (rec.get("features") or {}).get("close"),
                }
            )
        trades = trade_rows(orders)[-50:][::-1]
        accounts.append(
            {
                "account": acct,
                "label": ps.label or "+".join(s.split("/")[0] for s in ps.symbols),
                "role": ps.role,
                "strategy": f"{sc.name} {sc.version}",
                "timeframe": sc.timeframe,
                "symbols": list(ps.symbols),
                "evidence_note": ps.evidence_note,
                "paper_start_utc": start.isoformat() if start is not None else None,
                "next_close_utc": _next_close(now, tf, closes),
                "initial_equity": initial,
                "equity": equity,
                "cash": latest["cash"] if latest else initial,
                "gross_exposure": latest["gross_exposure"] if latest else 0.0,
                "entries_paused": bool(latest["entries_paused"]) if latest else False,
                "return_pct": equity / initial - 1,
                "drawdown_pct": equity / peak - 1,
                "benchmark_return_pct": (
                    curve[-1]["benchmark"] / curve[0]["benchmark"] - 1
                    if curve and curve[-1]["benchmark"] and curve[0]["benchmark"]
                    else None
                ),
                "closed_bars": len(eq),
                "curve": curve,
                "symbols_state": symbols,
                "trades": trades,
                "closed_trades": sum(1 for r in trade_rows(orders) if r["pnl"] is not None),
                "journal": journal,
            }
        )
    for port in getattr(trader, "portfolios", []):
        accounts.append(portfolio_state(trader, port, now))
    return {
        "label": LABEL,
        "generated_at_utc": now.isoformat(),
        "loop_heartbeat_utc": db.get_meta("loop_heartbeat_utc"),
        "last_cycle": last_cycle,
        "accounts": accounts,
        "alerts": db.alerts(20),
    }


# --------------------------------------------------------------------------------------
# portfolio accounts (PROGRESS D-12, P19.2)
# --------------------------------------------------------------------------------------


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:+.1%}"


def portfolio_reason(row: dict[str, Any]) -> str:
    """Plain-language reason of one coin's target weight at a rebalance."""
    parts = []
    s1 = row.get("s1_score")
    if s1 is not None:
        parts.append(f"xu hướng: {round(s1 * 3)}/3 khung (20/60/120 ngày) đang tăng")
    if row.get("s2_rank") is not None:
        chosen = " → được chọn" if row.get("s2_selected") else ""
        mom = _pct(row.get("s2_momentum"))
        parts.append(f"động lượng 28 ngày hạng {int(row['s2_rank'])} ({mom}){chosen}")
    if row.get("sigma") is not None:
        parts.append(f"biến động {row['sigma']:.0%}/năm")
    if row.get("funding_hot"):
        parts.append("funding quá cao → tỷ trọng × 0,5")
    if not row.get("in_universe"):
        parts.append("không còn trong top 10 thanh khoản → bán")
    return "; ".join(parts) or "không có tín hiệu"


def next_rebalance(now: pd.Timestamp, rebalance: str) -> str:
    from quant_trading.data.universe_pit import rebalance_dates

    days = pd.date_range(now.floor("D") + pd.Timedelta(days=1), periods=21, freq="D", tz="UTC")
    return rebalance_dates(days, rebalance)[0].isoformat()


def portfolio_state(trader: Any, port: Any, now: pd.Timestamp) -> dict[str, Any]:
    db, acct = trader.db, port.account
    initial = port.cfg.constraints.initial_equity_usdt
    eq = db.query("SELECT * FROM equity WHERE account=? ORDER BY close_time_utc", (acct,))
    latest = eq[-1] if eq else None
    equity = latest["equity"] if latest else initial
    peak = max([initial, *(e["equity"] for e in eq)])
    rep = None
    with contextlib.suppress(Exception):  # the page still shows the stored records
        rep = port.replay()
    ew = rep.benchmark_equal_weight if rep is not None else pd.Series(dtype=float)
    btc = None
    if rep is not None and "BTC/USDT" in rep.matrices.symbols:
        c = rep.matrices.close["BTC/USDT"]
        base = c[c.index <= port.start].dropna()
        btc = (c / base.iloc[-1]) if len(base) else None
    curve = [
        {
            "t": port.start.isoformat(),
            "equity": initial,
            "benchmark": initial,
            "btc": initial if btc is not None else None,
        }
    ]
    for e in eq:
        t = pd.Timestamp(e["close_time_utc"])
        curve.append(
            {
                "t": e["close_time_utc"],
                "equity": e["equity"],
                "benchmark": float(ew[t]) if t in ew.index else None,
                "btc": float(initial * btc[t]) if btc is not None and t in btc.index else None,
            }
        )
    rets = pd.Series([e["equity"] for e in eq]).pct_change().dropna().iloc[-60:]
    realized_vol = float(rets.std(ddof=1) * (365**0.5)) if len(rets) >= 20 else None
    rebal = db.query(
        "SELECT * FROM portfolio_rebalances WHERE account=? "
        "ORDER BY rebalance_close_utc DESC LIMIT 1",
        (acct,),
    )
    last = None
    if rebal:
        rows = json.loads(rebal[0]["record_json"])
        decided = pd.Timestamp(rebal[0]["rebalance_close_utc"])
        filled = latest is not None and pd.Timestamp(latest["close_time_utc"]) > decided
        last = {
            "t": decided.isoformat(),
            "filled": filled,
            "rows": sorted(
                [
                    {
                        "symbol": r["symbol"],
                        "target": r["target_weight"],
                        "before": r["weight_before"],
                        "trade": r["trade"],
                        "reason": portfolio_reason(r),
                    }
                    for r in rows
                ],
                key=lambda r: (-r["target"], -r["before"], r["symbol"]),
            ),
        }
    holdings = []
    if rep is not None:
        pf = rep.result.portfolio
        tot = pf.equity()
        for s, p in sorted(pf.positions.items()):
            v = p.quantity * pf.mark_of(s)
            holdings.append(
                {
                    "symbol": s,
                    "quantity": p.quantity,
                    "mark": pf.mark_of(s),
                    "value": v,
                    "weight": v / tot if tot else None,
                    "unrealized": v - p.buy_notional - p.entry_fee,
                }
            )
        holdings.sort(key=lambda h: -h["value"])
    orders = [
        json.loads(o["record_json"])
        for o in db.query(
            "SELECT record_json FROM portfolio_orders WHERE account=? "
            "ORDER BY time_utc DESC, symbol LIMIT 60",
            (acct,),
        )
    ]
    last_close = pd.Timestamp(latest["close_time_utc"]) if latest else None
    return {
        "kind": "portfolio",
        "account": acct,
        "label": port.pp.label or "Danh mục",
        "role": port.pp.role,
        "strategy": f"{port.cfg.name} {port.cfg.version}",
        "timeframe": "1d",
        "universe": port.pp.universe,
        "funding_overlay": port.pp.funding_overlay,
        "evidence_note": port.pp.evidence_note,
        "paper_start_utc": port.start.isoformat(),
        "next_close_utc": (last_close + pd.Timedelta(days=1)).isoformat() if last_close else None,
        "next_rebalance_utc": next_rebalance(now, port.signals.rebalance),
        "initial_equity": initial,
        "equity": equity,
        "cash": latest["cash"] if latest else initial,
        "gross_exposure": latest["gross_exposure"] if latest else 0.0,
        "entries_paused": bool(latest["entries_paused"]) if latest else False,
        "return_pct": equity / initial - 1,
        "drawdown_pct": equity / peak - 1,
        "benchmark_return_pct": (
            curve[-1]["benchmark"] / initial - 1 if curve[-1]["benchmark"] else None
        ),
        "btc_return_pct": curve[-1]["btc"] / initial - 1 if curve[-1]["btc"] else None,
        "realized_vol": realized_vol,
        "target_vol": port.signals.target_vol,
        "closed_bars": len(eq),
        "curve": curve,
        "holdings": holdings,
        "last_rebalance": last,
        "orders": orders,
        "symbols_state": [],
        "closed_trades": len(orders),
        "data_rejected": rep.data_rejected if rep is not None else [],
    }


def _next_close(now: pd.Timestamp, tf: timedelta, closes: dict[str, pd.DataFrame]) -> str | None:
    lasts = [df["close_time_utc"].max() for df in closes.values() if not df.empty]
    if not lasts:
        return None
    nxt = min(lasts) + tf
    while nxt < now:
        nxt += tf
    return nxt.isoformat()


# --------------------------------------------------------------------------------------
# loop + server
# --------------------------------------------------------------------------------------


def cycle_due(
    now: datetime,
    last_cycle: dict[str, Any] | None,
    next_expected_close: datetime | None,
    *,
    recheck_after: timedelta = RECHECK_AFTER,
) -> bool:
    """Run a cycle when a candle should have closed, after a failure, or periodically."""
    if last_cycle is None or last_cycle.get("status") != "OK":
        return True
    started = pd.Timestamp(last_cycle["started_at_utc"]).to_pydatetime()
    if now - started >= recheck_after:
        return True
    return next_expected_close is not None and now >= next_expected_close + CLOSE_GRACE


def _next_expected_close(trader: Any) -> datetime | None:
    lasts = []
    for symbol, tf in trader._pairs():
        df = trader.store.read(trader.data_cfg.exchange, symbol, tf)
        if not df.empty:
            lasts.append(df["close_time_utc"].max() + timeframe_delta(tf))
    for port in getattr(trader, "portfolios", []):
        last = port.store.last_open(port.pp.symbols[0])
        if last is not None:
            lasts.append(last + pd.Timedelta(days=2))  # close of the next daily candle
    return min(lasts).to_pydatetime() if lasts else None


def loop_once(trader: Any) -> bool:
    """One loop tick: run a paper cycle if due; always record a heartbeat. Returns True if ran."""
    rows = trader.db.query("SELECT * FROM cycles ORDER BY id DESC LIMIT 1")
    ran = False
    if cycle_due(trader.clock(), rows[0] if rows else None, _next_expected_close(trader)):
        ran = True
        try:
            res = trader.cycle()
            log_event(log, logging.INFO, "paper cycle", mode="PAPER", status=res.status)
        except Exception as exc:  # keep the loop alive; the failure is visible on the page
            trader.db.alert("ERROR", "CYCLE_FAILED", f"paper cycle failed: {exc!r}")
            log_event(log, logging.ERROR, "paper cycle failed", mode="PAPER", error=repr(exc))
    trader.db.set_meta("loop_heartbeat_utc", now_iso())
    return ran


def run_loop(trader: Any, stop: threading.Event, monitor: LoopMonitor | None = None) -> None:
    while not stop.is_set():
        loop_once(trader)
        if monitor is not None:
            monitor.beat()
        stop.wait(trader.cfg.poll_interval_seconds)


def make_handler(
    trader: Any,
    *,
    state_ttl_seconds: float = STATE_TTL_SECONDS,
    monitor: LoopMonitor | None = None,
) -> type[BaseHTTPRequestHandler]:
    """Read-only handler. ``/api/state`` (and its phone version ``/app.json``) is cached
    briefly so a public page that is polled (or hammered) does not rebuild the state on every
    request; errors are logged, not echoed."""
    html = HTML_PATH.read_bytes()
    static = assets()
    lock = threading.Lock()
    cache: dict[str, Any] = {"at": None, "body": None, "app": None}

    def state_body(kind: str = "body") -> bytes:
        with lock:
            now = time.monotonic()
            if cache["body"] is None or now - cache["at"] >= state_ttl_seconds:
                state = build_state(trader)
                cache["app"] = json.dumps(app_state(state), default=str).encode()
                cache["body"] = json.dumps(state, default=str).encode()
                cache["at"] = now
            return cache[kind]

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            zipped = len(body) > 1024 and "gzip" in self.headers.get("Accept-Encoding", "")
            if zipped and not ctype.startswith("image/"):
                body = gzip.compress(body, 5)
            else:
                zipped = False
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            if zipped:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            path = self.path.split("?", 1)[0]
            if path == "/":
                self._send(200, html, "text/html; charset=utf-8")
            elif path == "/healthz":
                ok, reason = monitor.health() if monitor is not None else (True, "ok")
                if ok:
                    self._send(200, b"ok", "text/plain")
                else:
                    self._send(503, f"unhealthy: {reason}".encode(), "text/plain")
            elif path in static:
                self._send(200, *static[path])
            elif path in ("/api/state", "/app.json"):
                try:
                    kind = "app" if path == "/app.json" else "body"
                    self._send(200, state_body(kind), "application/json")
                except Exception as exc:
                    log_event(log, logging.ERROR, "state build failed", error=repr(exc))
                    self._send(500, b'{"error": "state unavailable"}', "application/json")
            else:
                self._send(404, b"not found", "text/plain")

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet access log
            return

    return Handler


def serve(trader: Any, port: int, *, host: str = HOST, loop: bool = True) -> None:
    """Run the paper loop (optional) and the read-only page. ``host`` stays 127.0.0.1 locally;
    a container behind a platform proxy (Railway) passes 0.0.0.0."""
    stop = threading.Event()
    monitor = LoopMonitor()
    worker = None
    if loop:
        worker = threading.Thread(target=run_loop, args=(trader, stop, monitor), daemon=True)
        monitor.thread = worker
        worker.start()
        threading.Thread(
            target=watchdog, args=(monitor, stop), kwargs={"trader": trader}, daemon=True
        ).start()
    server = ThreadingHTTPServer((host, port), make_handler(trader, monitor=monitor))
    print(f"{LABEL}\nDashboard: http://{host}:{port}  (Ctrl+C để dừng)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
        if worker is not None:
            worker.join(timeout=5)
