"""HOSE momentum: trading rules, accounting and no look-ahead (synthetic data only)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from quant_trading.data.vn import VnStore, drop_unfinished, fetch_prices, parse_prices
from quant_trading.strategies.vn_momentum import VnSignals, build_panel, month_starts, simulate

CFG = yaml.safe_load(Path("configs/vn_momentum.yaml").read_text())
DATES = pd.bdate_range("2018-01-01", periods=700)


def stock(seed: int, drift: float, *, value=5e10, board="HOSE", n=700) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    c = 30 * np.exp(np.cumsum(rng.normal(drift, 0.012, n)))
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame(
        {
            "date": DATES[:n], "board": board, "open": o, "high": np.maximum(o, c),
            "low": np.minimum(o, c), "close": c, "adj_open": o, "adj_high": np.maximum(o, c),
            "adj_low": np.minimum(o, c), "adj_close": c, "ceiling": o * 1.07,
            "floor_price": o * 0.93, "volume": value / (c * 1000), "value": value,
        }
    )  # fmt: skip


@pytest.fixture
def make(tmp_path):
    def build(change=None, falling_index=False, **extra):
        store = VnStore(tmp_path)
        frames = {f"S{i:02d}": stock(i, 0.0012 - 0.00015 * i) for i in range(20)}
        frames |= extra
        if change:
            change(frames)
        for code, df in frames.items():
            store.write(code, df)
        step = -0.0005 if falling_index else 0.0005
        index = pd.Series(1000 * np.exp(step * np.arange(700)), index=DATES)
        return VnSignals(build_panel(store, sorted(frames), index), CFG["universe"], CFG["signals"])

    return build


def run(sig, fn=None, **kw):
    return simulate(sig, fn or sig.target, DATES[300], DATES[-1], CFG["execution"], **kw)


def test_parse_and_unfinished_day():
    rows = [{"date": "2026-12-31", "adClose": 1, "close": 2}, {"date": "2026-12-30", "close": 3}]
    df = parse_prices(rows)
    assert list(df["close"]) == [3, 2]
    at = lambda h: datetime(2026, 12, 31, h, tzinfo=UTC)  # noqa: E731
    assert len(drop_unfinished(df, at(8))) == 1 and len(drop_unfinished(df, at(9))) == 2
    with pytest.raises(Exception, match="incomplete"):
        fetch_prices("AAA", fetch=lambda _: {"data": rows, "totalElements": 5})


def test_universe_rules(make):
    sig = make(THIN=stock(50, 0.001, value=1e9), UPC=stock(51, 0.001, board="UPCOM"))
    names = {sig.p.codes[i] for i in sig.members(600)}
    assert "THIN" not in names and "UPC" not in names and "S00" in names
    assert len(sig.members(200)) == 0  # under 260 days of history


def test_targets_positive_momentum_and_regime(make):
    sig = make()
    w = sig.target(600)
    assert 0 < len(w) <= 10 and max(w.values()) <= 0.15 and sum(w.values()) <= 1 + 1e-9
    assert (sig.momentum(600, np.array(list(w))) > 0).all()
    assert make(falling_index=True).target(600) == {}


def test_no_lookahead(make):
    before = make()

    def later(frames):
        for df in frames.values():
            df.loc[601:, ["open", "close", "adj_open", "adj_close", "value"]] *= 3.0

    assert make(change=later).target(600) == before.target(600)


def test_fills_lots_settlement_and_accounting(make):
    sig = make()
    res = run(sig)
    assert res.orders and (res.cash >= -1e-6).all()
    starts = set(month_starts(DATES))
    for o in res.orders:
        t = DATES.get_loc(o["date"])
        assert t - 1 not in range(0) and any(t - k in starts for k in range(1, 11))
        if o["side"] == "BUY":
            shares = o["vnd"] / (sig.p.open[t][o["i"]] * 1000)
            assert shares % 100 == pytest.approx(0, abs=1e-4) or shares % 100 > 99.99
    for d in res.decisions[1:]:
        mine = [o for o in res.orders if d["date"] < o["date"] <= d["date"] + pd.Timedelta(days=16)]
        sold = [o["date"] for o in mine if o["side"] == "SELL"]
        bought = [o["date"] for o in mine if o["side"] == "BUY"]
        if sold and bought:  # T+2: no purchase with money that has not arrived
            assert DATES.get_loc(min(bought)) - DATES.get_loc(max(sold)) >= 2
    worse = run(sig, stress=True)
    assert worse.equity[-1] < res.equity[-1]
    last = sig.last[len(DATES) - 1]
    value = sum(q * last[i] * 1000 for i, q in res.holdings.items())
    assert res.equity[-1] == pytest.approx(res.cash[-1] + value)


def test_ceiling_blocks_buys_and_floor_blocks_sells(make):
    def stuck_high(frames):
        for df in frames.values():
            df["ceiling"] = df["open"]

    assert run(make(change=stuck_high)).orders == []

    def stuck_low(frames):
        for df in frames.values():
            df.loc[400:, "floor_price"] = df.loc[400:, "open"]

    res = run(make(change=stuck_low))
    assert not [o for o in res.orders if o["side"] == "SELL" and o["date"] >= DATES[400]]
    assert res.dropped > 0


def test_stock_that_disappears_is_a_total_loss(make):
    def vanish(frames):
        frames["S00"] = frames["S00"].iloc[:500]

    sig = make(change=vanish)
    i = sig.p.codes.index("S00")
    res = run(sig, lambda t: {i: 0.15} if t < 500 else {})
    assert res.written_off == 1 and i not in res.holdings


def test_split_does_not_change_the_result(make):
    base = run(make(), lambda t: {0: 0.15})

    def split(frames):  # 2-for-1 halfway: traded prices halve, adjusted history is unchanged
        df = frames["S00"]
        df.loc[:449, ["open", "close", "ceiling", "floor_price"]] *= 2

    after = run(make(change=split), lambda t: {0: 0.15})
    assert after.equity[-1] == pytest.approx(base.equity[-1], rel=0.01)


def test_stop_loss_sells_after_settlement_and_bans_the_stock(make):
    def fall(frames):
        df = frames["S00"]
        cols = ["open", "close", "adj_open", "adj_close", "ceiling", "floor_price"]
        df.loc[330:, cols] *= 0.8  # one bad night: -20%

    sig = make(change=fall)
    ex = {**CFG["execution"], "stop_loss": 0.15, "stop_cooldown_days": 20, "max_retry_days": 4}
    weeks = np.arange(301, 700, 5)
    res = simulate(sig, lambda t: {0: 0.5}, DATES[300], DATES[-1], ex, decide_on=weeks)
    assert res.stopped == [(330, 0)]
    sold = [o for o in res.orders if o["side"] == "SELL"]
    assert sold[0]["date"] == DATES[331]
    again = [o["date"] for o in res.orders if o["side"] == "BUY" and o["date"] > DATES[331]]
    assert min(again) > DATES[350]  # not bought back during the cool-down
