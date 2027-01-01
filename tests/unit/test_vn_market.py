"""Daily HOSE description: right numbers, one build per day, and outages keep the last one."""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from quant_trading.data.exchange_adapter import DataFetchError
from quant_trading.paper.vn_market import build, final_index, load_or_build

DAYS = pd.bdate_range(end="2026-12-31", periods=300)
NOW = datetime(2026, 12, 31, 10, tzinfo=UTC)  # 17:00 in Vietnam
INDEX = pd.Series(np.linspace(1000, 1300, 300), index=DAYS)


def source(calls):
    def fetch(path):
        calls.append(path)
        if path.startswith("/stocks?"):
            return {"data": [{"code": f"S{i:02d}", "companyName": f"Cty {i}"} for i in range(60)]}
        if "sort=nmValue" in path:
            return {"data": [{"code": f"S{i:02d}", "nmValue": 1} for i in range(60)]}
        i = int(path.split("code:S")[1][:2])
        c = 20 * np.exp(np.linspace(0, 0.5 - 0.02 * i, 300))
        rows = [
            {"date": str(d.date()), "close": x, "adClose": x, "nmValue": (60 - i) * 1e9}
            for d, x in zip(DAYS, c, strict=True)
        ]
        return {"data": rows, "totalElements": len(rows)}

    return fetch


def test_description_and_ranking():
    out = build(NOW, fetch=source([]), index_source=lambda: INDEX)
    assert out["asof"] == "2026-12-31" and out["index"]["above_sma200"]
    assert out["breadth"]["stocks"] == 50  # the 50 most traded of 60
    assert out["breadth"]["above_ma200"] == 25
    assert out["strong"][0]["code"] == "S00" and out["weak"][0]["code"] == "S49"
    assert out["strong"][0]["name"] == "Cty 0"
    assert out["index"]["curve"][-1]["close"] == pytest.approx(1300)
    assert out["research"]["label"] == "REJECTED"


def test_today_is_ignored_before_the_close():
    assert final_index(INDEX, datetime(2026, 12, 31, 8, tzinfo=UTC)).index[-1] == DAYS[-2]


def test_built_once_a_day_and_survives_outages(tmp_path):
    calls = []
    kw = {"fetch": source(calls), "index_source": lambda: INDEX}
    path = tmp_path / "vn.json"
    first = load_or_build(path, NOW, **kw)
    n = len(calls)
    assert load_or_build(path, NOW, **kw) == first and len(calls) == n

    def down():
        raise DataFetchError("blocked")

    assert load_or_build(path, NOW, index_source=down) == first
    assert load_or_build(tmp_path / "none.json", NOW, index_source=down) is None
