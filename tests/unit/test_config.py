from pathlib import Path

import pytest

from quant_trading.config import (
    BacktestConfig,
    ConfigError,
    CostsConfig,
    DataConfig,
    EvaluationConfig,
    MeanReversionParams,
    PaperConfig,
    RiskConfig,
    StrategyConfig,
    TrendBreakoutParams,
    check_strategy_against_risk,
    config_hash,
    load_config,
    load_yaml,
    parse_config,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIGS = ROOT / "configs"


def _risk_dict(**overrides):
    base = load_yaml(CONFIGS / "risk.yaml")
    base.update(overrides)
    return base


@pytest.mark.parametrize(
    ("filename", "model"),
    [
        ("data.yaml", DataConfig),
        ("costs.yaml", CostsConfig),
        ("risk.yaml", RiskConfig),
        ("backtest.yaml", BacktestConfig),
        ("evaluation.yaml", EvaluationConfig),
        ("paper.yaml", PaperConfig),
    ],
)
def test_repository_configs_are_valid(filename, model):
    assert isinstance(load_config(CONFIGS / filename, model), model)


def test_missing_file_raises_config_error(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yaml", RiskConfig)


def test_non_mapping_yaml_rejected(tmp_path):
    p = tmp_path / "bad.yaml"
    p.write_text("- 1\n- 2\n")
    with pytest.raises(ConfigError, match="mapping"):
        load_yaml(p)


def test_missing_critical_field_raises():
    data = _risk_dict()
    del data["risk_per_trade_pct"]
    with pytest.raises(ConfigError, match="risk_per_trade_pct"):
        parse_config(data, RiskConfig)


def test_unknown_key_rejected():
    with pytest.raises(ConfigError, match="Extra inputs"):
        parse_config(_risk_dict(risk_per_trade=0.01), RiskConfig)


@pytest.mark.parametrize(
    "overrides",
    [
        {"risk_per_trade_pct": -0.01},
        {"risk_per_trade_pct": 0.0},
        {"max_gross_exposure_pct": 1.5},  # leverage
        {"allow_leverage": True},
        {"allow_short": True},
        {"allow_pyramiding": True},
        {"risk_per_trade_pct": 0.02, "max_portfolio_open_risk_pct": 0.01},
        {"max_position_notional_pct": 0.95, "max_gross_exposure_pct": 0.9},
    ],
)
def test_invalid_risk_values_rejected(overrides):
    with pytest.raises(ConfigError):
        parse_config(_risk_dict(**overrides), RiskConfig)


def test_stress_slippage_must_exceed_base():
    data = load_yaml(CONFIGS / "costs.yaml")
    data["stress_slippage_rates"] = [0.0005]
    with pytest.raises(ConfigError, match="stress"):
        parse_config(data, CostsConfig)


def test_splits_must_sum_to_one():
    data = load_yaml(CONFIGS / "evaluation.yaml")
    data["splits"] = {"development": 0.6, "validation": 0.2, "holdout": 0.3}
    with pytest.raises(ConfigError, match="sum to 1.0"):
        parse_config(data, EvaluationConfig)


def test_data_start_must_be_utc():
    data = load_yaml(CONFIGS / "data.yaml")
    data["history_start_utc"] = "2017-08-01T00:00:00+07:00"
    with pytest.raises(ConfigError, match="UTC"):
        parse_config(data, DataConfig)


def test_config_hash_is_stable_and_key_order_independent():
    a = parse_config(_risk_dict(), RiskConfig)
    reordered = dict(reversed(list(_risk_dict().items())))
    b = parse_config(reordered, RiskConfig)
    assert config_hash(a) == config_hash(b)
    assert len(config_hash(a)) == 64


def test_config_hash_changes_when_value_changes():
    a = parse_config(_risk_dict(), RiskConfig)
    b = parse_config(_risk_dict(risk_per_trade_pct=0.004), RiskConfig)
    assert config_hash(a) != config_hash(b)


# --- strategy configs (STRATEGY_SPEC 4.2 and 5.2 baselines) ---------------------------

EXPECTED_TREND = {
    "1h": dict(
        ema_fast_period=50,
        ema_slow_period=200,
        breakout_lookback=24,
        exit_channel_lookback=12,
        atr_period=14,
        initial_stop_atr_multiple=2.0,
        max_entry_gap_atr=0.5,
        cooldown_after_stop_bars=3,
    ),
    "4h": dict(
        ema_fast_period=20,
        ema_slow_period=100,
        breakout_lookback=20,
        exit_channel_lookback=10,
        atr_period=14,
        initial_stop_atr_multiple=2.0,
        max_entry_gap_atr=0.5,
        cooldown_after_stop_bars=3,
    ),
}

EXPECTED_MEAN_REV = {
    "1h": dict(
        ema_slow_period=200,
        ema_slope_lookback=20,
        bb_period=20,
        bb_stddev=2.0,
        rsi_period=14,
        rsi_oversold=30,
        rsi_recovery=30,
        rsi_exit_level=55,
        atr_period=14,
        initial_stop_atr_multiple=1.5,
        max_holding_bars=20,
        cooldown_after_stop_bars=3,
    ),
    "4h": dict(
        ema_slow_period=100,
        ema_slope_lookback=5,
        bb_period=20,
        bb_stddev=2.0,
        rsi_period=14,
        rsi_oversold=30,
        rsi_recovery=30,
        rsi_exit_level=55,
        atr_period=14,
        initial_stop_atr_multiple=1.5,
        max_holding_bars=12,
        cooldown_after_stop_bars=3,
    ),
}


@pytest.mark.parametrize("tf", ["1h", "4h"])
def test_trend_breakout_configs_match_spec(tf):
    cfg = load_config(CONFIGS / "strategies" / f"trend_breakout_{tf}.yaml", StrategyConfig)
    assert cfg.name == "trend_breakout"
    assert cfg.version == "0.1.0"
    assert cfg.timeframe == tf
    assert cfg.symbols == ["BTC/USDT", "ETH/USDT"]
    assert isinstance(cfg.parameters, TrendBreakoutParams)
    assert cfg.parameters.model_dump() == EXPECTED_TREND[tf]


@pytest.mark.parametrize("tf", ["1h", "4h"])
def test_mean_reversion_configs_match_spec(tf):
    cfg = load_config(CONFIGS / "strategies" / f"mean_reversion_{tf}.yaml", StrategyConfig)
    assert cfg.name == "mean_reversion"
    assert cfg.version == "0.1.0"
    assert cfg.timeframe == tf
    assert isinstance(cfg.parameters, MeanReversionParams)
    assert cfg.parameters.model_dump() == EXPECTED_MEAN_REV[tf]


def test_strategy_params_must_match_name():
    data = load_yaml(CONFIGS / "strategies" / "trend_breakout_1h.yaml")
    data["name"] = "mean_reversion"
    with pytest.raises(ConfigError):
        parse_config(data, StrategyConfig)


def test_strategy_timeframe_restricted_to_decision_timeframes():
    data = load_yaml(CONFIGS / "strategies" / "trend_breakout_1h.yaml")
    data["timeframe"] = "1d"
    with pytest.raises(ConfigError):
        parse_config(data, StrategyConfig)


def test_ema_fast_must_be_below_slow():
    data = load_yaml(CONFIGS / "strategies" / "trend_breakout_1h.yaml")
    data["parameters"]["ema_fast_period"] = 200
    with pytest.raises(ConfigError, match="ema_fast_period"):
        parse_config(data, StrategyConfig)


def test_strategy_cooldown_must_match_risk_config():
    risk = parse_config(_risk_dict(cooldown_after_stop_bars=5), RiskConfig)
    strat = load_config(CONFIGS / "strategies" / "trend_breakout_1h.yaml", StrategyConfig)
    with pytest.raises(ConfigError, match="cooldown"):
        check_strategy_against_risk(strat, risk)
    check_strategy_against_risk(strat, load_config(CONFIGS / "risk.yaml", RiskConfig))


def test_markets_config_loads_exact_decimals():
    from decimal import Decimal

    from quant_trading.config import MarketsConfig

    cfg = load_config(CONFIGS / "markets.yaml", MarketsConfig)
    btc = cfg.markets["BTC/USDT"]
    assert btc.qty_step == Decimal("0.00001")
    assert btc.min_notional == Decimal("5")
    assert cfg.markets["ETH/USDT"].qty_step == Decimal("0.0001")
    assert cfg.markets["DOGE/USDT"].qty_step == Decimal("1")
    # every symbol with data has exchange filters, and nothing else
    assert set(cfg.markets) == set(load_config(CONFIGS / "data.yaml", DataConfig).symbols)


def test_markets_config_rejects_bad_values():
    from quant_trading.config import MarketsConfig

    data = load_yaml(CONFIGS / "markets.yaml")
    data["markets"]["BTC/USDT"]["qty_step"] = "0"
    with pytest.raises(ConfigError):
        parse_config(data, MarketsConfig)
