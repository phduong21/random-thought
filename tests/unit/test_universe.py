"""Predeclared coin selection (PROGRESS D-08): filters, ranking and the single-use freeze."""

import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from quant_trading.config import ConfigError, UniverseConfig, load_config, parse_config
from quant_trading.data.commands import run_rank_universe
from quant_trading.data.universe import CoinStats, select_universe
from quant_trading.evaluation.ledger import Ledger

ROOT = Path(__file__).resolve().parents[2]


def cfg(**kw):
    base = load_config(ROOT / "configs" / "universe.yaml", UniverseConfig).model_dump()
    return UniverseConfig.model_validate({**base, **kw})


def coin(base, vol, listed=datetime(2019, 1, 1, tzinfo=UTC), median=10.0):
    return CoinStats(f"{base}/USDT", base, listed, vol, median, 365)


def test_repo_rule_is_the_predeclared_one():
    c = cfg()
    assert c.top_n == 8 and c.already_traded == ["BTC", "ETH"]
    assert c.rank_window_end_utc == datetime(2023, 2, 14, tzinfo=UTC)  # = development_end
    assert c.listed_on_or_before_utc == datetime(2021, 2, 14, tzinfo=UTC)


def test_filters_and_ranking():
    stats = [
        coin("BTC", 900),
        coin("BUSD", 800),
        coin("NEWX", 700, listed=datetime(2022, 6, 1, tzinfo=UTC)),
        coin("PEGGED", 600, median=1.001),  # not on the list, caught by the price band
        coin("AAA", 500),
        coin("BBB", 400),
        coin("CCC", 300),
        coin("ZERO", 0),
    ]
    out = select_universe(stats, cfg(top_n=2))
    assert out["selected"] == ["AAA/USDT", "BBB/USDT"]
    by = {r["base"]: r for r in out["ranking"]}
    assert by["BTC"]["excluded"] == "already traded"
    assert "stablecoin" in by["BUSD"]["excluded"]
    assert "listed after" in by["NEWX"]["excluded"]
    assert "stable band" in by["PEGGED"]["excluded"]
    assert by["CCC"]["excluded"] is None and not by["CCC"]["selected"]  # eligible, below top_n
    assert by["ZERO"]["excluded"] == "no volume in ranking window"
    assert [r["volume_rank"] for r in out["ranking"]] == list(range(1, 9))


def test_rule_must_be_ordered():
    with pytest.raises(ValueError):
        cfg(listed_on_or_before_utc=datetime(2022, 6, 1, tzinfo=UTC))
    with pytest.raises(ConfigError):
        parse_config({**cfg().model_dump(), "stable_price_band": (1.01, 1.05)}, UniverseConfig)


class FakeSource:
    source = "fake"

    def __init__(self, stats):
        self._stats = {s.symbol: s for s in stats}

    def active_symbols(self, quote):
        return sorted((s.symbol, s.base) for s in self._stats.values())

    def stats(self, symbol, base, cfg):
        return self._stats[symbol]


def test_freeze_is_recorded_once(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    for name in ("data.yaml", "universe.yaml"):
        (configs / name).write_text((ROOT / "configs" / name).read_text())
    bt = yaml.safe_load((ROOT / "configs" / "backtest.yaml").read_text())
    bt["reports_dir"] = str(tmp_path / "reports")
    (configs / "backtest.yaml").write_text(yaml.safe_dump(bt))
    src = FakeSource([coin("AAA", 5), coin("BBB", 4), coin("USDC", 9)])
    out = io.StringIO()
    rc = run_rank_universe(
        str(configs / "universe.yaml"), str(configs), freeze=True, source=src, out=out
    )
    assert rc == 0 and "selected: AAA/USDT, BBB/USDT" in out.getvalue()
    (f,) = Ledger(tmp_path / "reports" / "ledger.sqlite").freezes("SYMBOL_UNIVERSE")
    content = json.loads(f["content_json"])
    assert content["selected"] == ["AAA/USDT", "BBB/USDT"]
    assert len(content["ranking"]) == 3
    assert (tmp_path / "reports" / "universe" / "ranking.csv").exists()
    again = run_rank_universe(
        str(configs / "universe.yaml"), str(configs), freeze=True, source=src, out=io.StringIO()
    )
    assert again == 1  # single-use
