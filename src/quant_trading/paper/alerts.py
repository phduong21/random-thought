"""What to do now, in numbers a person can act on (PROGRESS D-16).

An alert is derived from a recorded decision, never computed on its own, so it always agrees with
the strategy. The user places the orders; nothing here can. Each alert has a stable id, a price
range that is still worth buying in, a stop, the share of the account to use, and an expiry.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

from quant_trading.paper.vn_paper import STOP_LOSS

KEEP = 20
VN_OPEN = timedelta(hours=2)  # 09:00 in Vietnam is 02:00 UTC
VN_CLOSE = timedelta(hours=8)  # 15:00 in Vietnam


def num(x: float) -> str:
    """Vietnamese number format with enough digits for cheap coins."""
    digits = 0 if x >= 1000 else 2 if x >= 10 else 4 if x >= 1 else 6
    return f"{x:,.{digits}f}".replace(",", " ").replace(".", ",").replace(" ", ".")


def dong(thousand: float) -> str:
    return num(round(thousand * 1000)) + "đ"


def tick(thousand: float) -> float:
    """Round down to a price HOSE accepts: steps of 10, 50 or 100 dong."""
    price = thousand * 1000
    step = 10 if price < 10_000 else 50 if price < 50_000 else 100
    return int(price / step + 1e-6) * step / 1000


def percent(x: float) -> str:
    return f"{abs(x) * 100:.1f}".replace(".", ",").removesuffix(",0") + "%"


def iso(t: Any) -> str:
    return pd.Timestamp(t).tz_convert("UTC").isoformat()


def crypto_alert(rec: dict[str, Any], gap: float, stop_multiple: float) -> dict[str, Any] | None:
    """One alert for a Strategy A decision, or None when there is nothing to do."""
    coin = rec["symbol"].split("/")[0]
    f, close_time = rec["features"], pd.Timestamp(rec["signal_candle_close_utc"])
    base = {
        "id": f"crypto:{coin}:{close_time:%Y%m%d%H%M}:{rec['action']}",
        "market": "crypto",
        "symbol": coin,
        "time": iso(close_time),
        "expires": iso(close_time + pd.Timedelta(hours=4)),
        "ref_price": f["close"],
    }
    if rec["action"] == "ENTER_LONG":
        size = rec["position_sizing"]
        low, high = f["breakout_level"], f["close"] + gap * f["atr"]
        stop, distance = rec["stop_loss_price"], stop_multiple * f["atr"]
        share = size["notional_usdt"] / size["equity_usdt"]
        return {
            **base,
            "kind": "BUY",
            "low": low,
            "high": high,
            "stop": stop,
            "stop_distance": distance,
            "share": share,
            "title": f"Mua {coin}: {num(low)} – {num(high)}",
            "body": (
                f"Cắt lỗ {num(stop)} (−{percent(stop / f['close'] - 1)}). Dùng khoảng "
                f"{percent(share)} vốn. Giá ra ngoài khoảng trên thì bỏ qua."
            ),
        }
    if rec["action"] == "EXIT_LONG":
        stopped = rec["execution_status"] == "STOP_TRIGGERED"
        why = (
            "Giá đã chạm mức cắt lỗ. Nếu lệnh cắt lỗ của bạn chưa khớp thì bán ngay."
            if stopped
            else "Xu hướng đã gãy. Bán toàn bộ ở giá hiện tại."
        )
        return {
            **base,
            "kind": "STOP" if stopped else "SELL",
            "title": f"{'Cắt lỗ' if stopped else 'Bán hết'} {coin}, giá quanh {num(f['close'])}",
            "body": why,
        }
    return None


def crypto_alerts(trader: Any) -> list[dict[str, Any]]:
    """Alerts of the candidate accounts only; rejected coins never ask for real money."""
    from quant_trading.paper.simulator import account_id

    out = []
    for ps, sc in trader.strategies:
        if ps.role != "candidate":
            continue
        rows = trader.db.query(
            "SELECT record_json FROM decisions WHERE account=? "
            "AND action IN ('ENTER_LONG','EXIT_LONG') ORDER BY signal_close_utc DESC LIMIT ?",
            (account_id(sc, list(ps.symbols)), KEEP),
        )
        p = sc.parameters
        for r in rows:
            a = crypto_alert(
                json.loads(r["record_json"]), p.max_entry_gap_atr, p.initial_stop_atr_multiple
            )
            if a:
                out.append(a)
    return out


def next_session(day: str) -> pd.Timestamp:
    """The next weekday (public holidays are not known here)."""
    d = pd.Timestamp(day, tz="UTC") + pd.Timedelta(days=1)
    while d.dayofweek >= 5:
        d += pd.Timedelta(days=1)
    return d


def vn_alerts(vn: dict[str, Any] | None) -> list[dict[str, Any]]:
    paper = (vn or {}).get("paper")
    if not paper:
        return []
    out = []
    for event in paper.get("events", []):
        session = next_session(event["date"])
        base = {
            "market": "vn",
            "time": iso(pd.Timestamp(event["date"], tz="UTC") + VN_CLOSE),
            "expires": iso(session + VN_CLOSE),
        }
        for m in event["moves"]:
            price, key = m["close"], f"vn:{m['code']}:{event['date'].replace('-', '')}"
            one = {
                **base,
                "symbol": m["code"],
                "name": m["name"],
                "ref_price": price * 1000,
                "share": abs(m["target"] - m["before"]),
            }
            if event["kind"] == "STOP":
                out.append(
                    {
                        **one,
                        "id": f"{key}:STOP",
                        "kind": "STOP",
                        "title": f"Cắt lỗ {m['code']}, giá quanh {dong(price)}",
                        "body": "Giá đóng cửa dưới mức cắt lỗ. Bán hết ở phiên tới.",
                    }
                )
            elif m["target"] > m["before"]:
                stop, top = tick(price * (1 - STOP_LOSS)), tick(price * 1.03)
                out.append(
                    {
                        **one,
                        "id": f"{key}:BUY",
                        "kind": "BUY",
                        "low": tick(price * 0.97) * 1000,
                        "high": top * 1000,
                        "stop": stop * 1000,
                        "stop_share": STOP_LOSS,
                        "title": f"Mua {m['code']} quanh {dong(price)}",
                        "body": (
                            f"Mua đầu phiên tới, không mua đuổi quá {dong(top)}. Cắt lỗ "
                            f"{dong(stop)} (−{percent(STOP_LOSS)}). Dùng khoảng "
                            f"{percent(one['share'])} vốn."
                        ),
                    }
                )
            else:
                all_of_it = m["target"] == 0
                out.append(
                    {
                        **one,
                        "id": f"{key}:SELL",
                        "kind": "SELL" if all_of_it else "TRIM",
                        "title": f"{'Bán hết' if all_of_it else 'Bán bớt'} {m['code']}, "
                        f"giá quanh {dong(price)}",
                        "body": (
                            "Mã đã rớt khỏi top 15. Bán đầu phiên tới."
                            if all_of_it
                            else f"Giảm còn {percent(m['target'])} vốn ở phiên tới."
                        ),
                    }
                )
    return out


def build_alerts(trader: Any, vn: dict[str, Any] | None) -> list[dict[str, Any]]:
    both = crypto_alerts(trader) + vn_alerts(vn)
    return sorted(both, key=lambda a: a["time"], reverse=True)[: 2 * KEEP]


def pushes(alerts: list[dict[str, Any]], sent: set[str], now: datetime) -> list[dict[str, Any]]:
    """Notifications still worth sending. Several VN moves of one day become one notification."""
    live = [
        a for a in alerts if a["id"] not in sent and pd.Timestamp(a["expires"]) > pd.Timestamp(now)
    ]
    out = [
        {"ids": [a["id"]], "title": a["title"], "body": a["body"], "market": "crypto"}
        for a in live
        if a["market"] == "crypto"
    ]
    vn = [a for a in live if a["market"] == "vn"]
    if len(vn) == 1:
        a = vn[0]
        out.append({"ids": [a["id"]], "title": a["title"], "body": a["body"], "market": "vn"})
    elif vn:
        verbs = (("STOP", "Cắt lỗ"), ("SELL", "Bán hết"), ("TRIM", "Bán bớt"), ("BUY", "Mua"))
        parts = []
        for kind, verb in verbs:
            names = [a["symbol"] for a in vn if a["kind"] == kind]
            if names:
                parts.append(f"{verb} {', '.join(names)}")
        out.append(
            {
                "ids": [a["id"] for a in vn],
                "title": f"Cổ phiếu VN: {len(vn)} việc cho phiên tới",
                "body": ". ".join(parts) + ". Mở app xem giá mua và mức cắt lỗ.",
                "market": "vn",
            }
        )
    return out
