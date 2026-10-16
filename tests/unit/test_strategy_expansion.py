"""Symbol expansion (PROGRESS D-08): same rules as the frozen baseline, only more coins."""

from pathlib import Path

import pytest

from quant_trading.config import (
    DataConfig,
    MarketsConfig,
    PaperConfig,
    StrategyConfig,
    config_hash,
    load_config,
)
from quant_trading.paper.simulator import account_id

CONFIGS = Path(__file__).resolve().parents[2] / "configs"
BASE = CONFIGS / "strategies" / "trend_breakout_4h.yaml"
ALTS = CONFIGS / "strategies" / "trend_breakout_4h_alts.yaml"
OBSERVE = CONFIGS / "strategies" / "trend_breakout_4h_observe.yaml"


@pytest.mark.parametrize("path", [ALTS, OBSERVE])
def test_expansion_configs_have_identical_rules_to_the_frozen_baseline(path):
    base = load_config(BASE, StrategyConfig).model_dump(mode="json")
    other = load_config(path, StrategyConfig).model_dump(mode="json")
    assert {k: v for k, v in other.items() if k != "symbols"} == {
        k: v for k, v in base.items() if k != "symbols"
    }
    assert not set(other["symbols"]) & set(base["symbols"])


def test_alts_symbols_have_data_and_exchange_filters():
    alts = load_config(ALTS, StrategyConfig)
    data = load_config(CONFIGS / "data.yaml", DataConfig)
    markets = load_config(CONFIGS / "markets.yaml", MarketsConfig)
    assert set(alts.symbols) <= set(data.symbols) <= set(markets.markets)


def test_baseline_and_running_paper_account_are_unchanged():
    # the BTC+ETH paper account on Railway is keyed by this hash; editing the baseline file
    # would silently start a new account and break the frozen protocol
    base = load_config(BASE, StrategyConfig)
    assert config_hash(base)[:12] == "945247253b10"
    paper = load_config(CONFIGS / "paper.yaml", PaperConfig)
    first = paper.strategies[0]
    assert first.strategy_path == "configs/strategies/trend_breakout_4h.yaml"
    assert account_id(base, list(first.symbols)).endswith(":4h:BTC+ETH:945247253b10")


def test_only_the_frozen_candidate_is_a_candidate_account():
    paper = load_config(CONFIGS / "paper.yaml", PaperConfig)
    markets = load_config(CONFIGS / "markets.yaml", MarketsConfig)
    main, *rest = paper.strategies
    assert main.role == "candidate" and main.symbols == ["BTC/USDT", "ETH/USDT"]
    assert rest and all(ps.role == "observation" for ps in rest)
    assert all(ps.strategy_path.endswith("trend_breakout_4h_observe.yaml") for ps in rest)
    assert all("CHỈ QUAN SÁT" in (ps.evidence_note or "") for ps in rest)
    observed = [s for ps in rest for s in ps.symbols]
    assert len(observed) == len(set(observed)) and set(observed) <= set(markets.markets)
    assert not {"BTC/USDT", "ETH/USDT", "LUNA/USDT"} & set(observed)
