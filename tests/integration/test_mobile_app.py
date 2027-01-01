"""Phone app: slim state agrees with the dashboard state, and every asset is served read-only."""

from __future__ import annotations

import gzip
import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

from quant_trading.paper.dashboard import HOST, build_state, make_handler
from quant_trading.paper.mobile import MAX_CURVE_POINTS, MAX_ORDERS, app_state, export_site, thin
from tests.integration.test_paper_portfolio import make, portfolio_setup


def test_thin_keeps_both_ends():
    curve = [{"i": i} for i in range(1000)]
    out = thin(curve)
    assert len(out) == MAX_CURVE_POINTS and out[0] == curve[0] and out[-1] == curve[-1]
    assert thin(curve[:5]) == curve[:5]


def test_static_site_is_complete_and_has_no_server_links(tmp_path):
    t = make(*portfolio_setup(tmp_path))
    t.cycle()
    state = build_state(t)
    out = tmp_path / "site"
    export_site(state, out)
    page = (out / "index.html").read_text()
    for name in ("app.json", "manifest.webmanifest", "sw.js", "icon-180.png"):
        assert (out / name).exists() and f'"{name}"' in page
    assert 'href="/' not in page and 'fetch("/' not in page
    assert json.loads((out / "manifest.webmanifest").read_text())["start_url"] == "./"
    assert "__PAGE__" not in (out / "sw.js").read_text()
    assert json.loads((out / "app.json").read_text()) == json.loads(
        json.dumps({**app_state(state), "alerts": [], "push": False}, default=str)
    )


def test_public_host_override(monkeypatch):
    from quant_trading.data.exchange_adapter import CcxtAdapter

    assert CcxtAdapter()._ex.urls["api"]["public"].startswith("https://api.binance.com")
    monkeypatch.setenv("BINANCE_PUBLIC_API", "https://mirror.example/api/v3/")
    assert CcxtAdapter()._ex.urls["api"]["public"] == "https://mirror.example/api/v3"


def test_app_state_only_removes_and_server_serves_the_app(tmp_path):
    t = make(*portfolio_setup(tmp_path))
    t.cycle()
    state = build_state(t)
    slim = app_state(state)
    for full, a in zip(state["accounts"], slim["accounts"], strict=True):
        assert "journal" not in a and len(a["curve"]) <= MAX_CURVE_POINTS
        assert a["curve"][-1] == full["curve"][-1]
        assert len(a.get("trades", [])) <= MAX_ORDERS
        for k in set(a) - {"curve", "trades", "orders"}:
            assert a[k] == full.get(k, []), k
    server = ThreadingHTTPServer((HOST, 0), make_handler(t))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def get(path, **headers):
        r = urllib.request.urlopen(urllib.request.Request(base + path, headers=headers))
        return r.headers, r.read()

    try:
        for path, ctype in (
            ("/app", "text/html"),
            ("/manifest.webmanifest", "application/manifest+json"),
            ("/sw.js", "text/javascript"),
            ("/icon-180.png", "image/png"),
            ("/icon-512.png", "image/png"),
        ):
            assert get(path)[0]["Content-Type"].startswith(ctype)
        plain = json.loads(get("/app.json")[1])
        headers, body = get("/app.json", **{"Accept-Encoding": "gzip"})
        assert headers["Content-Encoding"] == "gzip"
        assert json.loads(gzip.decompress(body)) == plain
        assert [a["account"] for a in plain["accounts"]] == [
            a["account"] for a in state["accounts"]
        ]
    finally:
        server.shutdown()
        server.server_close()


def test_only_a_failing_signal_account_raises_the_warning():
    def cycle(**status):
        return {
            "generated_at_utc": "2027-01-01T00:00:00+00:00",
            "accounts": [
                {"account": "A", "role": "candidate", "curve": []},
                {"account": "B", "role": "observation", "curve": []},
            ],
            "last_cycle": {
                "finished_at_utc": "2027-01-01T00:00:00+00:00",
                "status": "OK" if set(status.values()) == {"OK"} else "DEGRADED",
                "detail": {
                    "accounts": {k: {"status": v, "error": None} for k, v in status.items()}
                },
            },
        }

    def shown(**status):
        c = app_state(cycle(**status))["last_cycle"]
        return c["status"], c["problems"]

    assert shown(A="OK", B="OK") == ("OK", {})
    assert shown(A="OK", B="FAILED") == ("OK", {"B": "FAILED"})
    assert shown(A="SKIPPED", B="OK") == ("DEGRADED", {"A": "SKIPPED"})
    assert shown(B="FAILED")[0] == "DEGRADED"  # the signal account did not run at all
