"""Daily panel store, funding history and the point-in-time universe (P15.2-P15.4)."""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from quant_trading.config import PortfolioUniverse, QualityConfig
from quant_trading.data.funding import FundingStore, frame_from_rows, perp_for, sync_funding
from quant_trading.data.panel import (
    DAY_MS,
    PanelStore,
    frame_from_klines,
    needs_sync,
    panel_quality,
    sync_symbol,
)
from quant_trading.data.universe_pit import (
    build_matrices,
    eligibility,
    rebalance_dates,
    universes,
)
from tests.fixtures.portfolio import daily_frame, gbm, raw_klines


class FakeSource:
    source_id = "fake"

    def __init__(self, rows, server_ms):
        self.rows, self.server, self.calls = rows, server_ms, []

    def active_usdt_spot(self):
        return [("AAA/USDT", "AAA")]

    def daily_klines(self, symbol, start_ms, limit):
        self.calls.append(start_ms)
        return [r for r in self.rows if r[0] >= start_ms][:limit]

    def server_time_ms(self):
        return self.server


def test_klines_keep_quote_volume_and_drop_the_forming_candle():
    df = daily_frame(np.arange(1, 6) + 100.0, qv=np.arange(5) * 1e6)
    rows = raw_klines(df)
    server = rows[-1][0] + DAY_MS // 2  # last candle still forming
    out = frame_from_klines(rows, server)
    assert len(out) == 4
    assert out["quote_volume"].tolist() == [0.0, 1e6, 2e6, 3e6]
    assert (out["close_time_utc"] - out["open_time_utc"] == pd.Timedelta(days=1)).all()


def test_sync_paginates_is_incremental_and_never_overwrites(tmp_path):
    df = daily_frame(gbm(25, 1))
    rows = raw_klines(df)
    src = FakeSource(rows, rows[-1][0] + DAY_MS)
    store = PanelStore(tmp_path)
    r = sync_symbol(src, store, "AAA/USDT", datetime(2018, 1, 1, tzinfo=UTC), page_limit=10)
    assert r["added"] == 25 and len(src.calls) == 3
    again = sync_symbol(src, store, "AAA/USDT", datetime(2018, 1, 1, tzinfo=UTC), page_limit=10)
    assert again["added"] == 0 and again["rows"] == 0  # starts after the last stored day
    # a re-delivered candle with a different value is a conflict; the stored one is kept
    changed = [list(x) for x in rows[:3]]
    changed[1][4] = "999"
    up = store.upsert("AAA/USDT", frame_from_klines(changed, src.server))
    assert (up.added, up.identical, up.conflicts) == (0, 2, 1)
    assert store.read("AAA/USDT")["close"].iloc[1] == df["close"].iloc[1]


def test_quality_gate_reports_missing_days_without_filling(tmp_path):
    df = daily_frame(gbm(400, 2)).drop(index=[100, 101, 102])
    q = panel_quality(df.reset_index(drop=True), "AAA/USDT", QualityConfig())
    assert q["missing_days"] == 3 and q["accepted"] is False  # 3/400 > 0.5%
    assert panel_quality(daily_frame(gbm(400, 2)), "AAA/USDT", QualityConfig())["accepted"]


def test_needs_sync_once_per_closed_day(tmp_path):
    store = PanelStore(tmp_path)
    df = daily_frame(gbm(3, 0), start="2026-10-17")  # last candle opens 10-19, closes 10-20
    store.upsert("AAA/USDT", df)
    assert not needs_sync(store, "AAA/USDT", datetime(2026, 10, 20, 12, tzinfo=UTC))
    assert needs_sync(store, "AAA/USDT", datetime(2026, 10, 21, 0, 5, tzinfo=UTC))


# --- funding ---------------------------------------------------------------------------


class FakeFunding:
    source_id = "fake-funding"

    def __init__(self, rows):
        self.rows, self.calls = rows, 0

    def perpetuals(self):
        return {"AAAUSDT": "AAA", "1000BBBUSDT": "1000BBB"}

    def funding_page(self, perp, start_ms, limit):
        self.calls += 1
        return [r for r in self.rows if r["fundingTime"] >= start_ms][:limit]


def test_perp_mapping():
    perps = FakeFunding([]).perpetuals()
    assert perp_for("AAA", perps) == "AAAUSDT"
    assert perp_for("BBB", perps) == "1000BBBUSDT"
    assert perp_for("CCC", perps) is None


def test_funding_sync_pages_forward_and_appends_once(tmp_path):
    t0 = int(pd.Timestamp("2020-01-01", tz="UTC").value // 1_000_000)
    rows = [{"fundingTime": t0 + i * 8 * 3_600_000 + 5, "fundingRate": "0.0001"} for i in range(25)]
    src = FakeFunding(rows)
    store = FundingStore(tmp_path)
    kw = {"start": datetime(2020, 1, 1, tzinfo=UTC), "limit": 10, "pause": 0, "now_ms": t0 * 2}
    assert sync_funding(src, store, "AAAUSDT", **kw) == 25
    assert sync_funding(src, store, "AAAUSDT", **kw) == 0
    assert store.read("AAAUSDT")["funding_rate"].sum() == pytest.approx(25e-4)
    assert len(frame_from_rows(rows + rows)) == 25


# --- point-in-time universe --------------------------------------------------------------

UCFG = PortfolioUniverse(
    min_history_days=180,
    adv_window_days=30,
    min_adv_usdt=5e6,
    stable_vol_window_days=30,
    stable_max_daily_vol=0.005,
    fixed_u1=["BTC/USDT", "ETH/USDT"],
    top_n={"U2": 2, "U3": 3},
    gate_universe="U2",
)


def _panel():
    n = 500
    return {
        "BTC/USDT": daily_frame(gbm(n, 1), qv=4e8),
        "ETH/USDT": daily_frame(gbm(n, 2), qv=3e8),
        "AAA/USDT": daily_frame(gbm(n, 3), qv=5e8),
        "LOW/USDT": daily_frame(gbm(n, 4), qv=1e6),  # below the ADV floor
        "USDX/USDT": daily_frame(1 + gbm(n, 5, vol=0.0005) * 0, qv=9e8),  # flat: stablecoin
        "NEW/USDT": daily_frame(gbm(n - 300, 6), start="2018-10-28", qv=9e8),  # short history
        "WBTC/USDT": daily_frame(gbm(n, 7), qv=6e8),  # statically excluded
    }


def test_eligibility_rules():
    m = build_matrices(_panel())
    ok = eligibility(m, UCFG, ["WBTC"])
    t = m.index[-1]
    assert ok.loc[t].to_dict() == {
        "AAA/USDT": True,
        "BTC/USDT": True,
        "ETH/USDT": True,
        "LOW/USDT": False,
        "NEW/USDT": True,  # 200 days of history by the end
        "USDX/USDT": False,
        "WBTC/USDT": False,
    }
    # NEW becomes eligible exactly when its 180th candle closes
    first_ok = ok["NEW/USDT"].idxmax()
    assert m.close.loc[:first_ok, "NEW/USDT"].notna().sum() == 180
    assert not ok.loc[m.index[178], "BTC/USDT"] and ok.loc[m.index[179], "BTC/USDT"]


def test_ranking_and_universes():
    m = build_matrices(_panel())
    u = universes(m, UCFG, ["WBTC"])
    t = m.index[-1]
    assert sorted(s for s, v in u["U2"].loc[t].items() if v) == ["AAA/USDT", "NEW/USDT"]
    assert sorted(s for s, v in u["U3"].loc[t].items() if v) == [
        "AAA/USDT",
        "BTC/USDT",
        "NEW/USDT",
    ]
    assert sorted(s for s, v in u["U1"].loc[t].items() if v) == ["BTC/USDT", "ETH/USDT"]


def test_universe_never_reads_after_t():
    p = _panel()
    full = universes(build_matrices(p), UCFG, ["WBTC"])
    t = build_matrices(p).index[350]
    cut = {s: df[df["close_time_utc"] <= t] for s, df in p.items()}
    # change every candle after t, and add a coin listed after t
    changed = {s: df.copy() for s, df in p.items()}
    for df in changed.values():
        late = df["close_time_utc"] > t
        df.loc[late, ["close", "quote_volume"]] *= 7.0
    changed["LATE/USDT"] = daily_frame(gbm(100, 9), start="2019-03-01", qv=1e10)
    for variant in (cut, changed):
        u = universes(build_matrices(variant), UCFG, ["WBTC"])
        for k in full:
            a = full[k].loc[:t].drop(columns=[], errors="ignore")
            b = u[k].loc[:t, a.columns]
            assert a.equals(b), k


def test_rebalance_dates_are_mondays():
    idx = pd.date_range("2018-01-01", "2018-03-01", freq="D", tz="UTC")
    w = rebalance_dates(idx, "weekly")
    b = rebalance_dates(idx, "biweekly")
    assert (w.dayofweek == 0).all() and w[0] == pd.Timestamp("2018-01-01", tz="UTC")
    assert list(b) == list(w[::2])
