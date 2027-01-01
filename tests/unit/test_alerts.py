"""Alerts: numbers agree with the decision, rejected coins stay silent, pushes are sent once."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from quant_trading.paper.alerts import build_alerts, crypto_alert, num, pushes, tick, vn_alerts
from quant_trading.paper.push import Credentials, payload, send
from tests.integration.test_paper import advance, setup, trader
from tests.unit.test_vn_market import make

ENTER = {
    "symbol": "BTC/USDT",
    "action": "ENTER_LONG",
    "signal_candle_close_utc": "2026-12-31T04:00:00Z",
    "execution_status": "PENDING_NEXT_OPEN",
    "features": {"close": 51128.1, "atr": 889.79, "breakout_level": 50419.29},
    "stop_loss_price": 49374.08,
    "position_sizing": {"notional_usdt": 1329.99, "equity_usdt": 9906.53},
}


def test_buy_alert_numbers():
    a = crypto_alert(ENTER, 0.5, 2.0)
    assert a["low"] == 50419.29 and a["high"] == pytest.approx(51128.1 + 0.5 * 889.79)
    assert a["stop"] == 49374.08 and a["stop_distance"] == pytest.approx(1779.58)
    assert a["share"] == pytest.approx(0.1343, abs=1e-4)
    assert a["expires"] == "2026-12-31T08:00:00+00:00"
    assert a["title"] == "Mua BTC: 50.419 – 51.573"
    assert "Cắt lỗ 49.374 (−3,4%)" in a["body"] and "13,4% vốn" in a["body"]


def test_exit_alerts():
    out = {**ENTER, "action": "EXIT_LONG", "execution_status": "PENDING_NEXT_OPEN"}
    assert crypto_alert(out, 0.5, 2.0)["kind"] == "SELL"
    hit = {**out, "execution_status": "STOP_TRIGGERED"}
    assert crypto_alert(hit, 0.5, 2.0)["title"].startswith("Cắt lỗ BTC")
    assert crypto_alert({**ENTER, "action": "NO_TRADE"}, 0.5, 2.0) is None


def test_number_format():
    assert [num(x) for x in (51128.1, 72.456, 1.23456, 0.0000123)] == [
        "51.128",
        "72,46",
        "1,2346",
        "0,000012",
    ]


def test_vn_prices_use_exchange_steps():
    assert [tick(x) for x in (9.876, 23.432, 19.3375, 61.95, 10.0)] == [
        9.87,
        23.4,
        19.3,
        61.9,
        10.0,
    ]


def test_only_candidates_alert_and_every_alert_has_a_decision(tmp_path):
    cfg, clock, ad = setup(tmp_path, hours_known=24 * 200)
    t = trader(cfg, clock, ad)
    advance(clock, 24 * 60)
    t.cycle()
    alerts = build_alerts(t, None)
    acted = t.db.query(
        "SELECT COUNT(*) n FROM decisions WHERE action IN ('ENTER_LONG','EXIT_LONG')"
    )[0]["n"]
    assert alerts and len(alerts) == min(acted, 20)
    assert len({a["id"] for a in alerts}) == len(alerts)
    for a in alerts:
        if a["kind"] == "BUY":
            assert a["stop"] < a["low"] <= a["high"] and 0 < a["share"] <= 0.5
    t.strategies = [(ps.model_copy(update={"role": "observation"}), sc) for ps, sc in t.strategies]
    assert build_alerts(t, None) == []


def test_vn_alerts_follow_the_review():
    alerts = vn_alerts(make("2027-01-04"))
    assert len(alerts) == 10 and {a["kind"] for a in alerts} == {"BUY"}
    a = alerts[0]
    assert 0 <= a["ref_price"] * 0.85 - a["stop"] < 100
    assert 0 <= a["ref_price"] * 1.03 - a["high"] < 100
    assert a["time"] == "2027-01-04T08:00:00+00:00"
    assert a["expires"] == "2027-01-05T08:00:00+00:00"
    assert vn_alerts(None) == [] and vn_alerts(make("2026-12-31")) == []


def test_pushes_group_vn_and_skip_sent_or_expired():
    vn, now = vn_alerts(make("2027-01-04")), datetime(2027, 1, 4, 10, tzinfo=UTC)
    btc = crypto_alert({**ENTER, "signal_candle_close_utc": "2027-01-04T08:00:00Z"}, 0.5, 2.0)
    out = pushes([btc, *vn], set(), now)
    assert [p["market"] for p in out] == ["crypto", "vn"] and len(out[1]["ids"]) == 10
    assert out[1]["title"] == "Cổ phiếu VN: 10 việc cho phiên tới" and "Mua S" in out[1]["body"]
    assert pushes([btc, *vn], {btc["id"], *[a["id"] for a in vn]}, now) == []
    assert pushes([btc, *vn], set(), now + timedelta(days=2)) == []


@pytest.fixture
def env():
    ec = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ec")
    from cryptography.hazmat.primitives import serialization as s

    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()).decode()
    return key, {
        "APNS_KEY": pem,
        "APNS_KEY_ID": "KID",
        "APNS_TEAM_ID": "TEAM",
        "APNS_DEVICES": "aa, bb",
    }


def test_push_is_signed_and_sent_once(tmp_path, env):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    key, e = env
    now = datetime(2026, 12, 31, 5, tzinfo=UTC)
    alert, calls = crypto_alert(ENTER, 0.5, 2.0), []

    def post(url, headers, body):
        calls.append((url, headers, json.loads(body)))
        return (200, "") if url.endswith("aa") else (410, "Unregistered")

    ledger = tmp_path / "pushed.json"
    lines = send([alert], ledger, e, now, post=post)
    assert lines[-1].endswith("delivered to 1/2") and len(calls) == 2
    url, headers, body = calls[0]
    assert url == "https://api.push.apple.com/3/device/aa"
    assert body["aps"]["alert"]["title"] == alert["title"] and body["ids"] == [alert["id"]]
    head, claims, sig = headers["authorization"].split()[1].split(".")
    raw = base64.urlsafe_b64decode(sig + "==")
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.public_key().verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    assert send([alert], ledger, e, now, post=post) == ["nothing new to send"]
    assert not any(e["APNS_KEY"][30:60] in x or x == "aa" for x in lines)


def test_failed_push_is_retried_and_missing_secrets_are_harmless(tmp_path, env):
    alert, now = crypto_alert(ENTER, 0.5, 2.0), datetime(2026, 12, 31, 5, tzinfo=UTC)
    ledger = tmp_path / "pushed.json"
    send([alert], ledger, env[1], now, post=lambda *a: (503, "busy"))
    assert json.loads(ledger.read_text()) == []
    assert send([alert], ledger, {}, now) == ["push is not configured; nothing sent"]
    assert Credentials.load({**env[1], "APNS_KEY_ID": ""}) is None
    assert len(payload(pushes([alert], set(), now)[0])) < 4096


def test_alert_times_are_utc():
    a = crypto_alert(ENTER, 0.5, 2.0)
    assert pd.Timestamp(a["time"]).tzinfo is not None
