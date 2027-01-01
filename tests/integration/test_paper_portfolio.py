"""Paper account of the daily portfolio: idempotent replay, restart, rebuild, divergence, and
paper == backtest on the same candles (P19.1)."""

from __future__ import annotations

from datetime import timedelta

import pandas as pd
import yaml

from quant_trading.backtest.costs import LiquidityCostModel
from quant_trading.backtest.rebalance import RebalanceSettings, run_rebalance
from quant_trading.config import PortfolioConfig, load_config
from quant_trading.data.panel import PanelStore
from quant_trading.data.universe_pit import adv30, build_matrices, rebalance_dates, universes
from quant_trading.paper.portfolio import SCHEMA_VERSION
from quant_trading.paper.simulator import PaperTrader
from quant_trading.strategies.portfolio import PortfolioSignalModel, SignalInputs
from tests.fixtures.portfolio import daily_frame, gbm, raw_klines
from tests.integration.test_paper import PAPER_START, advance, setup

COINS = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "ADA/USDT", "DOGE/USDT"]


class FakePanel:
    source_id = "fake-panel"

    def __init__(self, clock):
        self.clock = clock
        self.rows = {}
        for i, s in enumerate(COINS):
            df = daily_frame(
                gbm(1200, 10 + i, drift=0.002 * (-1) ** i), start="2018-01-01", qv=1e8 * (i + 1)
            )
            self.rows[s] = raw_klines(df)

    def active_usdt_spot(self):
        return [(s, s.split("/")[0]) for s in COINS]

    def daily_klines(self, symbol, start_ms, limit):
        return [r for r in self.rows[symbol] if r[0] >= start_ms][:limit]

    def server_time_ms(self):
        return int(self.clock().timestamp() * 1000)


def portfolio_setup(tmp_path):
    cfg, clock, ad = setup(tmp_path)
    paper = yaml.safe_load((cfg / "paper.yaml").read_text())
    paper["portfolios"] = [
        {
            "config_path": str(cfg / "portfolio.yaml"),
            "universe": "U2",
            "symbols": COINS,
            "label": "Danh mục",
            "paper_start_utc": PAPER_START.isoformat(),
        }
    ]
    (cfg / "paper.yaml").write_text(yaml.safe_dump(paper))
    advance(clock, 24 * 60)  # 60 more days: several weekly rebalances after the start
    src = FakePanel(clock)
    return cfg, clock, ad, src


def make(cfg, clock, ad, src):
    def factory(_):
        ad.set_server_time(int(clock().timestamp() * 1000))
        return ad

    return PaperTrader(
        cfg,
        adapter_factory=factory,
        clock=clock,
        env={},
        dotenv=None,
        sleep=lambda _: None,
        panel_source_factory=lambda: src,
    )


def _rows(t, table, acct):
    return t.db.query(f"SELECT * FROM {table} WHERE account=? ORDER BY 2", (acct,))


def test_cycle_is_idempotent_and_restart_does_not_duplicate(tmp_path):
    cfg, clock, ad, src = portfolio_setup(tmp_path)
    t = make(cfg, clock, ad, src)
    r = t.cycle()
    port = next(a for a in r.accounts if a.account.startswith("PAPER:portfolio"))
    assert port.status == "OK", port.error
    assert port.new_records["rebalances"] >= 5 and port.new_records["orders"] > 0
    assert t.db.get_meta("schema_version") == SCHEMA_VERSION
    again = next(a for a in t.cycle().accounts if a.account == port.account)
    assert again.new_records == {"rebalances": 0, "orders": 0, "equity": 0}
    eq = _rows(t, "equity", port.account)
    assert pd.Timestamp(eq[0]["close_time_utc"]) > pd.Timestamp(PAPER_START)
    advance(clock, 24 * 9)
    t2 = make(cfg, clock, ad, src)  # restart
    more = next(a for a in t2.cycle().accounts if a.account == port.account)
    assert more.new_records["equity"] == 9 and more.new_records["rebalances"] >= 1
    n = t2.db.query("SELECT COUNT(*) n FROM portfolio_orders")[0]["n"]
    t2.cycle()
    assert t2.db.query("SELECT COUNT(*) n FROM portfolio_orders")[0]["n"] == n


def test_paper_matches_backtest_and_rebuilds_identically(tmp_path):
    cfg, clock, ad, src = portfolio_setup(tmp_path)
    t = make(cfg, clock, ad, src)
    t.cycle()
    acct = t.portfolios[0].account
    stored = [(r["close_time_utc"], r["equity"]) for r in _rows(t, "equity", acct)]
    # the same engine on the same stored candles, outside paper
    pc = load_config(cfg / "portfolio.yaml", PortfolioConfig)
    store = PanelStore(t.data_cfg.data_dir)
    m = build_matrices(store.load(COINS))
    from quant_trading.data.commands import excluded_bases

    u = universes(m, pc.universe, excluded_bases(cfg))["U2"]
    model = PortfolioSignalModel(pc.signals, SignalInputs(m, u, None), pc.constraints)
    k = pc.constraints
    res = run_rebalance(
        m,
        adv30(m, 30),
        lambda x: model.target(x, "P"),
        rebalance_dates(m.index, "weekly"),
        pd.Timestamp(PAPER_START),
        m.index[-1],
        RebalanceSettings(
            k.initial_equity_usdt,
            k.max_weight_per_coin,
            k.max_gross,
            k.rebalance_buffer,
            k.min_order_usdt,
            k.breaker_drawdown,
        ),
        LiquidityCostModel.from_config(pc.costs),
    )
    direct = [(r.close_time_utc.isoformat(), r.equity) for r in res.equity_curve.itertuples()]
    assert stored == direct
    assert len(res.orders) == t.db.query("SELECT COUNT(*) n FROM portfolio_orders")[0]["n"]
    # losing the SQLite file rebuilds exactly the same records
    orders = t.db.query("SELECT order_id, record_json FROM portfolio_orders ORDER BY 1")
    t.db.path.unlink()
    t3 = make(cfg, clock, ad, src)
    t3.cycle()
    assert t3.db.query("SELECT order_id, record_json FROM portfolio_orders ORDER BY 1") == orders


def test_revised_candle_is_a_divergence(tmp_path):
    cfg, clock, ad, src = portfolio_setup(tmp_path)
    t = make(cfg, clock, ad, src)
    t.cycle()
    store = PanelStore(t.data_cfg.data_dir)
    for s in COINS:
        df = store.read(s)
        late = df["close_time_utc"] > pd.Timestamp(PAPER_START) + timedelta(days=10)
        df.loc[late, ["open", "high", "low", "close"]] *= 1.5
        df.to_parquet(store.path(s), index=False)
    t2 = make(cfg, clock, ad, src)
    r = next(a for a in t2.cycle().accounts if a.account == t.portfolios[0].account)
    assert r.status == "FAILED"
    assert any(a["code"] == "DIVERGENCE" for a in t2.db.alerts())


def test_dashboard_shows_the_portfolio_tab(tmp_path):
    from quant_trading.paper.dashboard import build_state, next_rebalance, portfolio_reason

    cfg, clock, ad, src = portfolio_setup(tmp_path)
    t = make(cfg, clock, ad, src)
    t.cycle()
    state = build_state(t)
    a = next(x for x in state["accounts"] if x.get("kind") == "portfolio")
    assert a["label"] == "Danh mục" and a["timeframe"] == "1d"
    assert a["closed_bars"] == len(a["curve"]) - 1 and a["curve"][0]["equity"] == 10_000.0
    assert a["last_rebalance"]["rows"] and a["holdings"] is not None
    assert pd.Timestamp(a["next_rebalance_utc"]).dayofweek == 0
    assert a["benchmark_return_pct"] is not None
    json_ok = __import__("json").dumps(state, default=str)
    assert "PAPER:portfolio" in json_ok
    assert next_rebalance(pd.Timestamp("2026-10-20 10:00", tz="UTC"), "weekly").startswith(
        "2026-10-26"
    )
    text = portfolio_reason(
        {
            "s1_score": 2 / 3,
            "s2_rank": 3.0,
            "s2_momentum": 0.12,
            "s2_selected": True,
            "sigma": 0.8,
            "funding_hot": True,
            "in_universe": True,
        }
    )
    assert "2/3" in text and "hạng 3 (+12.0%)" in text and "× 0,5" in text
