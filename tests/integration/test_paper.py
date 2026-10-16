"""Paper mode: safety, persistence/idempotency, restart, shared code path, staleness, gaps,
divergence and accounting alerts, reconciliation and reporting (requirements 11, 14.2)."""

import json
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest
import yaml

from quant_trading.backtest.portfolio import AccountingError, Portfolio
from quant_trading.data.storage import CandleStore
from quant_trading.paper.reconciliation import reconcile_account
from quant_trading.paper.report import format_signals, latest_signals, operations_report
from quant_trading.paper.simulator import PaperRiskEngine, PaperSafetyError, PaperTrader
from tests.fixtures.fake_adapter import FakeAdapter
from tests.fixtures.project import H_MS, START_MS, build_project, hourly_rows, to_4h

N_HOURS = 24 * 300
PAPER_START = datetime.fromtimestamp((START_MS + 24 * 120 * H_MS) / 1000, tz=UTC)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def full_data():
    data = {}
    for seed, sym in ((1, "BTC/USDT"), (2, "ETH/USDT")):
        r1 = hourly_rows(N_HOURS, seed)
        data[(sym, "1h")] = r1
        data[(sym, "4h")] = to_4h(r1)
    return data


def setup(tmp_path, *, hours_known=24 * 200, strategies=True):
    cfg = build_project(tmp_path, n_hours=24 * 10)  # tiny initial store; paper syncs the rest
    paper = {
        "initial_equity_usdt": 10_000.0,
        "state_dir": str(tmp_path / "state"),
        "stale_after_bars": 1.5,
        "paper_start_utc": PAPER_START.isoformat(),
        "strategies": [
            {
                "strategy_path": str(cfg / "strategies" / "small_trend_4h.yaml"),
                "symbols": ["BTC/USDT", "ETH/USDT"],
            }
        ]
        if strategies
        else [],
    }
    (cfg / "paper.yaml").write_text(yaml.safe_dump(paper))
    clock = Clock(
        datetime.fromtimestamp((START_MS + hours_known * H_MS) / 1000, tz=UTC)
        + timedelta(minutes=5)
    )
    adapter = FakeAdapter(full_data(), server_time_ms=int(clock.t.timestamp() * 1000))
    return cfg, clock, adapter


def trader(cfg, clock, adapter, env=None, dotenv=None):
    def factory(_):
        adapter.set_server_time(int(clock().timestamp() * 1000))
        return adapter

    return PaperTrader(
        cfg,
        adapter_factory=factory,
        clock=clock,
        env=env or {},
        dotenv=dotenv,
        sleep=lambda _: None,
    )


def advance(clock, hours):
    clock.t = clock.t + timedelta(hours=hours)


# --- safety ---------------------------------------------------------------------------------


def test_refuses_trade_credentials(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    with pytest.raises(PaperSafetyError, match="BINANCE_API_KEY"):
        trader(cfg, clock, ad, env={"BINANCE_API_KEY": "abc"})
    dot = tmp_path / ".env"
    dot.write_text("EXCHANGE_SECRET_KEY=xyz\n")
    with pytest.raises(PaperSafetyError, match="EXCHANGE_SECRET_KEY"):
        trader(cfg, clock, ad, dotenv=dot)
    trader(cfg, clock, ad, env={"BINANCE_API_KEY": ""})  # empty value is fine


def test_refuses_without_frozen_candidates(tmp_path):
    cfg, clock, ad = setup(tmp_path, strategies=False)
    with pytest.raises(PaperSafetyError, match="no frozen candidate"):
        trader(cfg, clock, ad)


# --- persistence, idempotency, restart -------------------------------------------------------


def test_cycle_persists_paper_decisions_idempotently(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    r1 = t.cycle()
    assert r1.status == "OK"
    acct = r1.accounts[0]
    assert acct.new_records["decisions"] > 0
    rows = t.db.query("SELECT record_json FROM decisions")
    recs = [json.loads(r["record_json"]) for r in rows]
    assert all(r["mode"] == "PAPER" for r in recs)
    assert min(pd.Timestamp(r["signal_candle_close_utc"]) for r in recs) > pd.Timestamp(PAPER_START)
    r2 = t.cycle()  # nothing new arrived
    assert r2.accounts[0].new_records == {"decisions": 0, "orders": 0, "equity": 0}
    assert t.db.query("SELECT COUNT(*) n FROM bars_received")[0]["n"] > 0


def test_new_bars_add_records_and_restart_does_not_duplicate(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    t.cycle()
    advance(clock, 24 * 20)
    r = t.cycle()
    assert r.accounts[0].new_records["decisions"] > 0
    before = {
        k: t.db.query(f"SELECT COUNT(*) n FROM {k}")[0]["n"]
        for k in ("decisions", "orders", "equity")
    }
    assert before["orders"] > 0, "fixture should produce simulated fills"
    # "restart": brand-new process objects on the same state directory
    t2 = trader(cfg, clock, ad)
    r2 = t2.cycle()
    assert r2.accounts[0].new_records == {"decisions": 0, "orders": 0, "equity": 0}
    after = {
        k: t2.db.query(f"SELECT COUNT(*) n FROM {k}")[0]["n"]
        for k in ("decisions", "orders", "equity")
    }
    assert before == after
    # restored state matches: the replayed open positions equal the persisted last equity row
    last = t2.db.query("SELECT * FROM equity ORDER BY close_time_utc DESC LIMIT 1")[0]
    assert r2.accounts[0].result.equity_curve.iloc[-1]["open_positions"] == last["open_positions"]


def test_pending_entry_at_cycle_end_fills_in_next_cycle_without_duplicates(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    # step one 4h bar at a time until a BUY is the latest decision, then step once more
    t.cycle()
    for _ in range(400):
        advance(clock, 4)
        t.cycle()
        buys = t.db.query(
            "SELECT * FROM decisions WHERE action='ENTER_LONG' "
            "ORDER BY signal_close_utc DESC LIMIT 1"
        )
        latest_close = t.db.query("SELECT MAX(signal_close_utc) m FROM decisions")[0]["m"]
        if buys and buys[0]["signal_close_utc"] == latest_close:
            break
    else:
        pytest.skip("no entry signal in fixture window")
    key = json.loads(buys[0]["record_json"])["decision_id"]
    assert not [
        o
        for o in t.db.query("SELECT record_json FROM orders")
        if json.loads(o["record_json"])["decision_id"] == key
    ]
    advance(clock, 4)
    t.cycle()
    t.cycle()
    linked = [
        json.loads(o["record_json"])
        for o in t.db.query("SELECT record_json FROM orders")
        if json.loads(o["record_json"])["decision_id"] == key
    ]
    assert len(linked) == 1  # exactly one fill (or cancellation) for the intent
    assert pd.Timestamp(linked[0]["event_time_utc"]) == pd.Timestamp(
        buys[0]["signal_close_utc"]
    )  # at the next bar open == signal close time


# --- shared code path / reconciliation ----------------------------------------------------------


def test_paper_matches_backtest_on_same_candles(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    t.cycle()
    advance(clock, 24 * 30)
    t.cycle()
    account = t.db.query("SELECT account FROM accounts")[0]["account"]
    rc = reconcile_account(t, account)
    assert rc["decisions_compared"] > 100
    assert rc["decision_mismatches"] == []
    assert rc["order_mismatches"] == []
    assert rc["explanation_required"] is False


# --- data problems ------------------------------------------------------------------------------


def test_stale_data_raises_alert_and_creates_no_decisions(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    t.cycle()
    n = t.db.query("SELECT COUNT(*) n FROM decisions")[0]["n"]
    now_ms = int(clock.t.timestamp() * 1000)
    tf_ms = {"1h": H_MS, "4h": 4 * H_MS}
    # feed stops delivering: only candles already closed at the first cycle remain available
    ad.data = {k: [r for r in v if r[0] + tf_ms[k[1]] <= now_ms] for k, v in ad.data.items()}
    advance(clock, 24)
    res = t.cycle()
    assert any(res.stale.values())
    assert t.db.query("SELECT COUNT(*) n FROM decisions")[0]["n"] == n
    assert any(a["code"] == "STALE_MARKET_DATA" for a in t.db.alerts())


def test_fetch_failure_is_alerted_not_silently_ignored(tmp_path):
    from quant_trading.data.exchange_adapter import DataFetchError

    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    ad.fail_plan = [DataFetchError("exchange down")] * 10
    res = t.cycle()
    assert res.fetch_failures
    assert any(a["code"] == "DATA_NOT_READY" for a in t.db.alerts())


def test_missing_bar_blocks_entry_on_following_bar(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    gap_open = int(PAPER_START.timestamp() * 1000) + 40 * 4 * H_MS
    for sym in ("BTC/USDT", "ETH/USDT"):
        ad.data[(sym, "4h")] = [r for r in ad.data[(sym, "4h")] if r[0] != gap_open]
    t = trader(cfg, clock, ad)
    t.cycle()
    after = pd.Timestamp(gap_open + 2 * 4 * H_MS, unit="ms", tz="UTC").isoformat()
    rows = t.db.query("SELECT record_json FROM decisions WHERE signal_close_utc=?", (after,))
    assert rows
    for r in rows:
        rec = json.loads(r["record_json"])
        if rec["position_state_before"] in ("FLAT",):
            assert "DATA_GAP" in rec["reason_codes"]


def test_divergence_is_detected_and_alerted(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    t.cycle()
    row = t.db.query("SELECT idempotency_key, record_json FROM decisions LIMIT 1")[0]
    rec = json.loads(row["record_json"])
    rec["reason_codes"] = ["TAMPERED"]
    with t.db.tx() as c:
        c.execute(
            "UPDATE decisions SET record_json=? WHERE idempotency_key=?",
            (json.dumps(rec, sort_keys=True), row["idempotency_key"]),
        )
    res = t.cycle()
    assert res.accounts[0].status == "FAILED"
    assert any(a["code"] == "DIVERGENCE" and a["severity"] == "CRITICAL" for a in t.db.alerts())


def test_accounting_failure_trips_breaker_alert(tmp_path, monkeypatch):
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)

    def broken(self):
        raise AccountingError("equity != ledger")

    monkeypatch.setattr(Portfolio, "reconcile", broken)
    res = t.cycle()
    assert res.status == "DEGRADED"
    assert any(a["code"] == "ACCOUNTING_RECONCILIATION_FAILED" for a in t.db.alerts())


def test_manual_reset_is_applied_during_replay():
    from decimal import Decimal

    from quant_trading.backtest.costs import CostModel
    from quant_trading.config import MarketSpec, RiskConfig, load_config
    from tests.fixtures.project import ROOT

    risk_cfg = load_config(ROOT / "configs" / "risk.yaml", RiskConfig)
    m = {
        "BTC/USDT": MarketSpec(
            tick_size=Decimal("0.01"),
            qty_step=Decimal("0.00001"),
            min_qty=Decimal("0.00001"),
            max_qty=Decimal("9000"),
            min_notional=Decimal("5"),
        )
    }
    day = datetime(2024, 1, 2, tzinfo=UTC)
    r = PaperRiskEngine(
        risk_cfg, CostModel(0.001, 0.0005), m, 10_000, resets=[day + timedelta(hours=10)]
    )
    r.on_bar_close(day + timedelta(hours=1), 8_000)
    assert r.entries_paused
    r.on_bar_close(day + timedelta(hours=10), 8_000)
    assert not r.entries_paused


# --- outputs ------------------------------------------------------------------------------------


def test_signals_and_operations_report_are_labelled_paper(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    t = trader(cfg, clock, ad)
    t.cycle()
    sig = latest_signals(t.db)
    assert {s["symbol"] for s in sig} == {"BTC/USDT", "ETH/USDT"}
    text = format_signals(sig)
    assert "PAPER / SIMULATED" in text
    account = t.db.query("SELECT account FROM accounts")[0]["account"]
    rep = operations_report(t, {account: reconcile_account(t, account)})
    for needle in (
        "PAPER / SIMULATED",
        "latest closed candle",
        "Equity",
        "Latest signals",
        "Simulated fills",
        "Paper vs backtest",
        "Warnings",
    ):
        assert needle in rep


def test_cli_paper_once_and_signals(tmp_path, monkeypatch, capsys):
    from quant_trading import cli

    cfg, clock, ad = setup(tmp_path)
    monkeypatch.setattr("quant_trading.paper.simulator.default_adapter", lambda c: ad)
    monkeypatch.chdir(tmp_path)  # no .env here
    ad.set_server_time(int(clock.t.timestamp() * 1000))
    monkeypatch.setattr(
        "quant_trading.paper.simulator.datetime",
        type("D", (), {"now": staticmethod(lambda tz=None: clock.t)}),
    )
    rc = cli.main(["paper", "--configs", str(cfg), "--config", str(cfg / "paper.yaml")])
    out = capsys.readouterr().out
    assert "PAPER / SIMULATED" in out and rc in (0, 1)
    cli.main(["signals", "--latest", "--config", str(cfg / "paper.yaml")])
    assert "PAPER / SIMULATED" in capsys.readouterr().out
    assert CandleStore(tmp_path / "data").last_open_time("binance", "BTC/USDT", "4h") is not None


def test_paper_config_errors_are_caught_at_startup(tmp_path):
    from quant_trading.config import ConfigError

    cfg, clock, ad = setup(tmp_path)
    paper = yaml.safe_load((cfg / "paper.yaml").read_text())
    good = paper["strategies"][0]
    for strategies, msg in (
        ([{**good, "symbols": ["SOL/USDT"]}], "not eligible"),  # not in the strategy's list
        ([good, dict(good)], "duplicate paper account"),
    ):
        (cfg / "paper.yaml").write_text(yaml.safe_dump({**paper, "strategies": strategies}))
        with pytest.raises(ConfigError, match=msg):
            trader(cfg, clock, ad)


def test_account_with_its_own_start_never_replays_earlier_candles(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    paper = yaml.safe_load((cfg / "paper.yaml").read_text())
    own_start = PAPER_START + timedelta(hours=48)
    paper["strategies"].append(
        {
            **paper["strategies"][0],
            "symbols": ["ETH/USDT"],
            "paper_start_utc": own_start.isoformat(),
        }
    )
    (cfg / "paper.yaml").write_text(yaml.safe_dump(paper))
    t = trader(cfg, clock, ad)
    t.cycle()
    accts = {r["account"]: r for r in t.db.query("SELECT * FROM accounts")}
    eth = next(a for a in accts if a.split(":")[4] == "ETH")
    main = next(a for a in accts if a.split(":")[4] == "BTC+ETH")
    assert pd.Timestamp(accts[eth]["paper_start_utc"]) == pd.Timestamp(own_start)
    assert pd.Timestamp(accts[main]["paper_start_utc"]) == pd.Timestamp(PAPER_START)
    first = t.db.query("SELECT MIN(close_time_utc) t FROM equity WHERE account=?", (eth,))[0]["t"]
    assert pd.Timestamp(first) > pd.Timestamp(own_start)
    # moving an existing account's start is refused instead of silently diverging
    paper["strategies"][1]["paper_start_utc"] = (own_start + timedelta(hours=4)).isoformat()
    (cfg / "paper.yaml").write_text(yaml.safe_dump(paper))
    res = trader(cfg, clock, ad).cycle()
    moved = next(a for a in res.accounts if a.account == eth)
    assert moved.status == "FAILED" and "paper start changed" in moved.error
    assert any(a["code"] == "PAPER_START_CHANGED" for a in t.db.alerts())


def test_paper_start_must_be_utc(tmp_path):
    from quant_trading.config import ConfigError

    cfg, clock, ad = setup(tmp_path)
    paper = yaml.safe_load((cfg / "paper.yaml").read_text())
    paper["strategies"][0]["paper_start_utc"] = "2026-10-15T16:00:00+07:00"
    (cfg / "paper.yaml").write_text(yaml.safe_dump(paper))
    with pytest.raises(ConfigError, match="UTC"):
        trader(cfg, clock, ad)


def test_strategy_c_paper_matches_backtest_with_4h_context(tmp_path):
    """P14.8: paper syncs the 4h context of a 1h strategy and replays it like a backtest."""
    from tests.integration.test_pullback_pipeline import SMALL_C

    cfg, clock, ad = setup(tmp_path)
    (cfg / "strategies" / "small_pullback_1h.yaml").write_text(yaml.safe_dump(SMALL_C))
    paper = yaml.safe_load((cfg / "paper.yaml").read_text())
    paper["strategies"] = [
        {
            "strategy_path": str(cfg / "strategies" / "small_pullback_1h.yaml"),
            "symbols": ["BTC/USDT"],
            "role": "candidate",
        }
    ]
    (cfg / "paper.yaml").write_text(yaml.safe_dump(paper))
    t = trader(cfg, clock, ad)
    assert ("BTC/USDT", "4h") in t._pairs() and ("BTC/USDT", "1h") in t._pairs()
    assert t.cycle().status == "OK"
    advance(clock, 24 * 30)
    assert t.cycle().status == "OK"
    account = t.db.query("SELECT account FROM accounts")[0]["account"]
    rc = reconcile_account(t, account)
    assert rc["decisions_compared"] > 500
    assert rc["decision_mismatches"] == [] and rc["order_mismatches"] == []
    assert rc["orders_paper"] > 0
    # an unchanged store reuses the cached features instead of recomputing them
    cached = t._feature_cache[next(iter(t._feature_cache))][1]
    t.cycle()
    assert t._feature_cache[next(iter(t._feature_cache))][1] is cached
