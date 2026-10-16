"""Paper dashboard: state built from real paper cycles, local read-only HTTP server, loop ticks."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from quant_trading.paper.dashboard import (
    HOST,
    build_state,
    loop_once,
    make_handler,
    trade_rows,
)
from tests.integration.test_paper import advance, setup, trader


def test_state_reflects_persisted_paper_records(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    t.cycle()
    s = build_state(t)
    assert "PAPER / SIMULATED" in s["label"]
    (a,) = s["accounts"]
    n_eq = t.db.query("SELECT COUNT(*) n FROM equity")[0]["n"]
    assert a["closed_bars"] == n_eq > 0
    assert len(a["curve"]) == n_eq + 1  # paper start + one point per closed bar
    assert a["curve"][0]["equity"] == a["curve"][0]["benchmark"] == 10_000
    last = t.db.query("SELECT equity FROM equity ORDER BY close_time_utc DESC LIMIT 1")[0]
    assert a["equity"] == last["equity"]
    n_orders = t.db.query("SELECT COUNT(*) n FROM orders")[0]["n"]
    assert len(a["trades"]) == min(50, n_orders)
    kinds = {x["symbol"]: x["advice"]["kind"] for x in a["symbols_state"]}
    assert set(kinds) == {"BTC/USDT", "ETH/USDT"}
    assert "NO_DATA" not in kinds.values()
    for x in a["symbols_state"]:
        # an open position must agree with the latest decision (hold, or an exit in progress)
        if x["position"] is not None:
            assert x["advice"]["kind"] in ("HOLD", "SELL")
        if x["advice"]["kind"] == "HOLD":
            assert x["position"] is not None
        assert not x["outdated"]
    if all(x["position"] is None for x in a["symbols_state"]):
        orders = [
            json.loads(r["record_json"]) for r in t.db.query("SELECT record_json FROM orders")
        ]
        realized = sum(r["pnl"] or 0 for r in trade_rows(orders))
        assert realized == pytest.approx(a["equity"] - a["initial_equity"], abs=1e-6)


def test_server_is_local_and_read_only(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    t.cycle()
    server = ThreadingHTTPServer((HOST, 0), make_handler(t))
    assert server.server_address[0] == "127.0.0.1"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert urllib.request.urlopen(base + "/healthz").read() == b"ok"
        page = urllib.request.urlopen(base + "/").read().decode()
        assert "Paper trading" in page and "không bao giờ đặt lệnh thật" in page
        state = json.loads(urllib.request.urlopen(base + "/api/state").read())
        assert state["accounts"][0]["symbols"] == ["BTC/USDT", "ETH/USDT"]
        with pytest.raises(urllib.error.HTTPError) as e404:
            urllib.request.urlopen(base + "/api/orders")
        assert e404.value.code == 404
        req = urllib.request.Request(base + "/api/state", data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as e501:
            urllib.request.urlopen(req)
        assert e501.value.code == 501  # no state-changing endpoint exists
    finally:
        server.shutdown()
        server.server_close()


def test_loop_runs_cycles_only_when_due_and_survives_failures(tmp_path, monkeypatch):
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    assert loop_once(t)  # no cycle yet -> runs
    assert t.db.get_meta("loop_heartbeat_utc") is not None
    assert not loop_once(t)  # nothing new is due
    assert len(t.db.query("SELECT id FROM cycles")) == 1
    advance(clock, 4)
    assert loop_once(t)  # a 4h candle closed
    before = t.db.query("SELECT COUNT(*) n FROM decisions")[0]["n"]
    assert before > 0

    def boom(**_):
        raise RuntimeError("network down")

    monkeypatch.setattr(t, "cycle", boom)
    advance(clock, 4)
    assert loop_once(t)  # the exception is caught and alerted, the loop keeps going
    assert any(a["code"] == "CYCLE_FAILED" for a in t.db.alerts())


def test_state_endpoint_is_cached_briefly(tmp_path, monkeypatch):
    import quant_trading.paper.dashboard as dash

    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    t.cycle()
    calls = []
    real = dash.build_state
    monkeypatch.setattr(dash, "build_state", lambda tr: calls.append(1) or real(tr))
    server = ThreadingHTTPServer((HOST, 0), make_handler(t, state_ttl_seconds=60))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/api/state"
    try:
        bodies = {urllib.request.urlopen(url).read() for _ in range(5)}
        assert len(calls) == 1 and len(bodies) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_lost_state_db_is_rebuilt_identically_from_candles(tmp_path):
    """With a pinned paper start, a fresh container that lost state/paper.sqlite (but has or
    re-fetches the candles) reconstructs exactly the same decisions, orders and equity."""
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    t.cycle()
    advance(clock, 24)
    t.cycle()

    def snapshot(tr):
        return {
            table: tr.db.query(f"SELECT {cols} FROM {table} ORDER BY 1")
            for table, cols in (
                ("decisions", "idempotency_key, record_json"),
                ("orders", "order_id, record_json"),
                ("equity", "*"),
            )
        }

    before = snapshot(t)
    assert before["orders"], "fixture should produce simulated fills"
    (tmp_path / "state" / "paper.sqlite").unlink()
    rebuilt = trader(cfg, clock, ad)
    rebuilt.cycle()
    assert snapshot(rebuilt) == before


def test_extra_accounts_are_isolated_and_listed(tmp_path):
    """Adding per-coin accounts (PROGRESS P12.8) must not change the existing account."""
    import yaml

    cfg, clock, ad = setup(tmp_path / "one")
    t = trader(cfg, clock, ad)
    t.cycle()
    advance(clock, 24)
    t.cycle()
    (single,) = build_state(t)["accounts"]

    cfg2, clock2, ad2 = setup(tmp_path / "two")
    paper = yaml.safe_load((cfg2 / "paper.yaml").read_text())
    paper["strategies"].append(
        {**paper["strategies"][0], "symbols": ["ETH/USDT"], "label": "Mở rộng: ETH"}
    )
    (cfg2 / "paper.yaml").write_text(yaml.safe_dump(paper))
    t2 = trader(cfg2, clock2, ad2)
    t2.cycle()
    advance(clock2, 24)
    t2.cycle()
    main, extra = build_state(t2)["accounts"]
    assert main["account"] == single["account"] and main["label"] == "BTC+ETH"
    for k in ("equity", "curve", "trades", "closed_trades"):
        assert main[k] == single[k], k
    assert extra["label"] == "Mở rộng: ETH" and extra["symbols"] == ["ETH/USDT"]
    assert extra["account"].split(":")[4] == "ETH" and extra["account"] != main["account"]
    sells = [
        json.loads(r["record_json"])
        for r in t2.db.query("SELECT record_json FROM orders WHERE account=?", (extra["account"],))
    ]
    assert extra["closed_trades"] == sum(
        1 for o in sells if o["side"] == "SELL" and o["status"] == "FILLED"
    )


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_loop_monitor_health_states():
    from quant_trading.paper.dashboard import LoopMonitor

    clock = FakeClock()
    m = LoopMonitor(stale_after=100, startup_grace=50, clock=clock)
    assert m.health()[0]  # no loop thread: page only
    alive = threading.Event()
    m.thread = threading.Thread(target=alive.wait, daemon=True)
    m.thread.start()
    assert m.health() == (True, "starting")
    clock.t += 60  # no tick within the startup grace
    assert not m.health()[0]
    m.beat()
    assert m.health() == (True, "ok")
    clock.t += 101  # loop stuck
    ok, reason = m.health()
    assert not ok and "last ticked" in reason
    m.beat()
    alive.set()
    m.thread.join(1)
    ok, reason = m.health()
    assert not ok and reason == "paper loop thread stopped"


def test_healthz_reports_a_dead_loop_and_watchdog_exits(tmp_path):
    from quant_trading.paper.dashboard import LoopMonitor, watchdog

    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    m = LoopMonitor()
    m.thread = threading.Thread(target=lambda: None)
    m.thread.start()
    m.thread.join()  # the loop thread has died
    server = ThreadingHTTPServer((HOST, 0), make_handler(t, monitor=m))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as e503:
            urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/healthz")
        assert e503.value.code == 503
    finally:
        server.shutdown()
        server.server_close()
    exits = []
    watchdog(m, threading.Event(), interval=0.01, exit_process=exits.append, trader=t)
    assert exits == [1]
    assert any(a["code"] == "LOOP_UNHEALTHY" for a in t.db.alerts())


def test_run_loop_beats_the_monitor(tmp_path):
    from quant_trading.paper.dashboard import LoopMonitor, run_loop

    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    m = LoopMonitor()
    stop = threading.Event()
    w = threading.Thread(target=run_loop, args=(t, stop, m), daemon=True)
    m.thread = w
    w.start()
    for _ in range(200):
        if m.last_beat is not None:
            break
        threading.Event().wait(0.05)
    stop.set()
    w.join(5)
    assert m.last_beat is not None
