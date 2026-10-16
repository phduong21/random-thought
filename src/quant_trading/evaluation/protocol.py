"""Freezing the evaluation protocol before validation (STRATEGY_SPEC 10.6: "Freeze the exact
matrix before running validation/holdout")."""

from __future__ import annotations

from pathlib import Path

from quant_trading.config import (
    EvaluationConfig,
    RobustnessConfig,
    StrategyConfig,
    config_hash,
    load_config,
    parse_config,
)
from quant_trading.evaluation.ledger import Ledger

BASELINES = [
    "trend_breakout_1h.yaml",
    "trend_breakout_4h.yaml",
    "mean_reversion_1h.yaml",
    "mean_reversion_4h.yaml",
]


def variant_config(base: StrategyConfig, overrides: dict) -> StrategyConfig:
    data = base.model_dump(mode="json")
    data["parameters"] = {**data["parameters"], **overrides}
    return parse_config(data, StrategyConfig, source=f"{base.name} {base.timeframe} variant")


def protocol_content(configs_dir: str | Path) -> dict:
    c = Path(configs_dir)
    rob = load_config(c / "robustness.yaml", RobustnessConfig)
    ev = load_config(c / "evaluation.yaml", EvaluationConfig)
    baselines = {}
    for name in BASELINES:
        cfg = load_config(c / "strategies" / name, StrategyConfig)
        variants = rob.variants[cfg.name][cfg.timeframe]
        # every predeclared variant must be a valid configuration
        for v in variants:
            variant_config(cfg, v)
        baselines[name] = {"config_hash": config_hash(cfg), "variants": variants}
    return {
        "robustness": rob.model_dump(mode="json"),
        "evaluation": ev.model_dump(mode="json"),
        "baselines": baselines,
    }


def freeze_protocol(configs_dir: str | Path, ledger: Ledger) -> str:
    return ledger.record_freeze("EVALUATION_PROTOCOL", "v1", protocol_content(configs_dir))


def frozen_protocol_hash(ledger: Ledger) -> str | None:
    rows = ledger.freezes("EVALUATION_PROTOCOL")
    return rows[-1]["content_hash"] if rows else None


def assert_protocol_unchanged(configs_dir: str | Path, ledger: Ledger) -> str:
    """Validation/holdout runs require the current protocol to equal the frozen one."""
    import hashlib
    import json

    frozen = frozen_protocol_hash(ledger)
    if frozen is None:
        raise RuntimeError("evaluation protocol has not been frozen yet (P8.1)")
    blob = json.dumps(protocol_content(configs_dir), sort_keys=True, default=str)
    current = hashlib.sha256(blob.encode()).hexdigest()
    if current != frozen:
        raise RuntimeError(
            "robustness/evaluation/baseline configuration changed after it was frozen; "
            "this is a new experiment and must be recorded explicitly"
        )
    return current
