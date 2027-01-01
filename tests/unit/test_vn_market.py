"""Daily HOSE data: right numbers, one build per day, outages, and a paper account whose past
decisions never change."""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from quant_trading.data.exchange_adapter import DataFetchError
from quant_trading.paper import vn_paper
from quant_trading.paper.vn_market import build, final_index, load_or_build

DAYS = pd.bdate_range("2025-06-02", "2027-02-26")
INDEX = pd.Series(np.linspace(1000, 1400, len(DAYS)), index=DAYS)
CODES = [f"S{i:02d}" for i in range(60)]


def at(day: str, hour: int = 10) -> datetime:
    return datetime.fromisoformat(day).replace(hour=hour, tzinfo=UTC)


def source(calls, day, revise=1.0):
    """A fake VNDirect holding data up to ``day``."""
    days = DAYS[day >= DAYS]

    def prices(i):
        rng = np.random.default_rng(i)
        drift = 0.0012 - 0.00004 * i
        c = 20 * np.exp(np.cumsum(rng.normal(drift, 0.006 + 0.0001 * i, len(DAYS))))
        c[:200] *= revise
        return [
            {
                "date": str(d.date()),
                "floor": "HOSE",
                "open": x,
                "high": x,
                "low": x,
                "close": x,
                "adOpen": x,
                "adHigh": x,
                "adLow": x,
                "adClose": x,
                "ceilingPrice": x * 1.07,
                "floorPrice": x * 0.93,
                "nmVolume": 1e6,
                "nmValue": (100 - i) * 1e9,
            }
            for d, x in zip(days, c, strict=False)
        ]

    def fetch(path):
        calls.append(path)
        if path.startswith("/stocks?"):
            rows = [{"code": c, "companyName": f"Cty {c}"} for c in CODES]
        elif path.startswith("/financial_statements"):
            q = pd.Timestamp(path.split("fiscalDate:")[1][:10])
            rows = [
                {"code": c, "numericValue": 100.0 + q.year * (30 - k)} for k, c in enumerate(CODES)
            ]
            if "itemCode:14000" in path:
                rows = [{"code": c, "numericValue": 1e4} for c in CODES]
        elif "sort=nmValue" in path:
            rows = [{"code": c, "nmValue": 5e9} for c in CODES] + [{"code": "TINY", "nmValue": 1e6}]
        else:
            rows = prices(int(path.split("code:S")[1][:2]))
        return {"data": rows, "totalElements": len(rows)}

    return fetch


def make(day, previous=None, calls=None, **kw):
    fetch = source(calls if calls is not None else [], day, **kw)
    return build(at(day), fetch=fetch, index_source=lambda: INDEX[:day], previous=previous)


def test_description_before_the_first_decision():
    out = make("2026-12-31")
    assert out["asof"] == "2026-12-31" and out["index"]["above_sma200"]
    assert out["breadth"]["stocks"] == 50 and "TINY" not in out["tracked"]
    r120 = [s["r120"] for s in out["strong"]]
    assert r120 == sorted(r120, reverse=True) and out["strong"][0]["name"].startswith("Cty S")
    p = out["paper"]
    assert p["equity"] == p["initial"] and p["review"] is None and out["decisions"] == {}
    assert p["next_review"] == "2027-01-04" and len(p["ranking"]) == 15
    assert p["result"]["label"] == "REJECTED"


def test_paper_account_trades_forward_and_keeps_its_decisions():
    first = make("2027-01-04")
    chosen = first["decisions"]["2027-01-04"]
    p = first["paper"]
    assert len(chosen) == 10 and not p["review"]["filled"] and p["cash_share"] == 1.0
    assert {m["code"] for m in p["review"]["moves"]} == set(chosen)

    later = make("2027-02-10", previous=first)
    assert later["decisions"]["2027-01-04"] == chosen and len(later["decisions"]) == 6
    q = later["paper"]
    assert q["review"]["filled"] and {h["code"] for h in q["holdings"]} <= set(CODES)
    assert q["equity"] != q["initial"] and len(q["curve"]) == 29 and q["orders"]

    # revised history would rank differently today, but the recorded choices stay
    revised = make("2027-02-10", previous=first, revise=5.0)
    assert revised["decisions"]["2027-01-04"] == chosen
    fresh = make("2027-02-10")
    assert fresh["decisions"]["2027-01-04"] == chosen  # a lost state rebuilds the same account
    assert fresh["paper"]["equity"] == pytest.approx(q["equity"])


def test_today_is_ignored_before_the_close():
    assert (
        final_index(INDEX[:"2026-12-31"], at("2026-12-31", 8)).index[-1]
        == DAYS[DAYS < "2026-12-31"][-1]
    )


def test_built_once_a_day_and_survives_outages(tmp_path):
    calls, day = [], "2026-12-31"
    kw = {"fetch": source(calls, day), "index_source": lambda: INDEX[:day]}
    path = tmp_path / "vn.json"
    first = load_or_build(path, at(day), **kw)
    n = len(calls)
    assert load_or_build(path, at(day), **kw) == first and len(calls) == n

    def down():
        raise DataFetchError("blocked")

    assert load_or_build(path, at(day), index_source=down) == first
    assert load_or_build(tmp_path / "none.json", at(day), index_source=down) is None


def test_one_missing_stock_postpones_the_update():
    good = source([], "2026-12-31")

    def flaky(path):
        if "code:S07" in path:
            raise DataFetchError("timeout")
        return good(path)

    with pytest.raises(DataFetchError):
        build(at("2026-12-31"), fetch=flaky, index_source=lambda: INDEX[:"2026-12-31"])


def test_report_quarters_cover_a_year_before_the_first_decision():
    q = vn_paper.report_quarters(pd.Timestamp("2026-12-31"))
    assert q[0] <= "2025-03-31" and q[-1] == "2026-12-31"
