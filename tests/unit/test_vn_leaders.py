"""Calm leaders: ranking, keep band, market exposure, no look-ahead (synthetic data only)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from quant_trading.data.vn import VnStore
from quant_trading.strategies.vn_leaders import BlendSignals, LeaderSignals, profit_growth
from quant_trading.strategies.vn_momentum import build_panel, simulate, week_starts
from tests.unit.test_vn_momentum import DATES, stock

CFG = yaml.safe_load(Path("configs/vn_leaders.yaml").read_text())


@pytest.fixture
def make(tmp_path):
    def build(change=None, step=0.0005):
        store = VnStore(tmp_path)
        frames = {f"S{i:02d}": stock(i, 0.0012 - 0.0001 * i) for i in range(30)}
        if change:
            change(frames)
        for code, df in frames.items():
            store.write(code, df)
        index = pd.Series(1000 * np.exp(step * np.arange(700)), index=DATES)
        return LeaderSignals(
            build_panel(store, sorted(frames), index), CFG["universe"], CFG["signals"]
        )

    return build


def run(sig, fn=None, **kw):
    weeks = week_starts(DATES)
    return simulate(
        sig, fn or sig.follow(), DATES[300], DATES[-1], CFG["execution"], decide_on=weeks, **kw
    )


def test_week_starts_handle_short_weeks():
    days = pd.DatetimeIndex(["2026-12-28", "2026-12-29", "2027-01-04", "2027-01-05", "2027-01-06"])
    assert list(week_starts(days)) == [0, 2]
    assert list(week_starts(days, 2)) == [1, 4]  # the first week has only two sessions


def test_ranking_prefers_calm_stocks_near_their_high(make):
    sig = make()
    order = [i for i, _ in sig.ranking(600)]
    idx = np.array(order)
    calm = pd.Series(-sig.vol[600][idx]).rank(pct=True) + pd.Series(sig.near_high[600][idx]).rank(
        pct=True
    )
    assert calm.is_monotonic_decreasing and len(order) == 30


def test_keep_band_limits_replacement(make):
    sig = make()
    ranked = [i for i, _ in sig.ranking(600)]
    held = [ranked[14], ranked[15], ranked[2]]
    chosen = sig.select(600, held)
    assert ranked[14] in chosen and ranked[2] in chosen and ranked[15] not in chosen
    assert len(chosen) == 10 and len(set(chosen)) == 10
    assert sig.select(600, []) == ranked[:10]


def test_half_exposure_in_a_weak_market(make):
    strong, weak = make().follow()(600), make(step=-0.0005).follow()(600)
    assert sum(strong.values()) == pytest.approx(1.0)
    assert sum(weak.values()) == pytest.approx(0.5) and len(weak) == 10


def test_no_lookahead(make):
    before = make()

    def later(frames):
        for df in frames.values():
            df.loc[601:, ["open", "close", "adj_open", "adj_close", "value"]] *= 0.3

    after = make(change=later)
    assert after.ranking(600) == before.ranking(600)
    assert after.follow()(600) == before.follow()(600)


def test_orders_follow_reviews_and_random_matches_exposure(make):
    sig = make()
    res = run(sig)
    weeks = set(week_starts(DATES))
    assert res.orders and (res.cash >= -1e-6).all()
    for o in res.orders:
        t = DATES.get_loc(o["date"])
        assert any(t - k in weeks for k in range(1, 5))
    a = run(sig, sig.follow_random(np.random.default_rng(1), 0.2))
    b = run(sig, sig.follow_random(np.random.default_rng(1), 0.2))
    assert (a.equity == b.equity).all()
    assert len(a.decisions[-1]["target"]) == 10


def reports(codes, first="2017-03-31", n=12):
    quarters = pd.date_range(first, periods=n, freq="QE")
    rows = []
    for k, q in enumerate(quarters):
        for i, c in enumerate(codes):
            rows.append((c, 23000, str(q.date()), 100.0 + k * (i - 5)))
            rows.append((c, 14000, str(q.date()), 1000.0))
    return pd.DataFrame(rows, columns=["code", "item", "quarter", "value"])


def test_profit_growth_waits_for_the_report():
    codes = ["A", "B"]
    f = reports(codes)
    days = pd.DatetimeIndex(["2018-06-28", "2018-06-29", "2018-06-30"])
    g = profit_growth(f, codes, days, 90)  # 2018-03-31 becomes usable on 2018-06-29
    assert np.isnan(g[0]).all()  # the quarter before has no report from a year earlier
    assert g[1] == pytest.approx([4 * (0 - 5) / 1000, 4 * (1 - 5) / 1000])
    late = f[f["quarter"] <= "2018-03-31"]
    assert np.allclose(profit_growth(late, codes, days, 90)[1:], g[1:])


def test_blend_rewards_growth_and_never_looks_ahead(make):
    base = make()
    cfg = yaml.safe_load(Path("configs/vn_blend.yaml").read_text())
    f = reports(base.p.codes)
    sig = BlendSignals(base.p, cfg["universe"], cfg["signals"], f)
    idx = sig.eligible(600)
    parts = sig.parts(600, idx)
    assert set(parts) == {"growth", "trend", "calm"}
    assert pd.Series(parts["growth"], index=idx).sort_index().is_monotonic_increasing
    day = base.p.dates[600]
    unknown = pd.to_datetime(f["quarter"]) + pd.Timedelta(days=90) > day
    changed = f.assign(value=f["value"].where(~unknown, -9e9))
    again = BlendSignals(base.p, cfg["universe"], cfg["signals"], changed)
    assert again.ranking(600) == sig.ranking(600)
