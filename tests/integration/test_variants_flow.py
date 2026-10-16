"""Variant protocol (PROGRESS P13.6): freeze first, holdout once, changed plan refused."""

import json

import pytest
import yaml

from quant_trading.backtest.runner import Research
from quant_trading.evaluation.variants import VariantProtocolError, freeze_variants, run_variant
from tests.fixtures.project import build_project


def plan(cfg, **kw):
    data = {
        "name": "test-plan",
        "symbols": ["BTC/USDT", "ETH/USDT"],
        "risk_overrides": {"max_open_positions": 2, "max_portfolio_open_risk_pct": 0.02},
        "variants": {"V1": str(cfg / "strategies" / "small_trend_4h.yaml")},
        "holdout_gate": {
            "min_closed_trades": 1,
            "stress_slippage_rate": 0.001,
            "max_drawdown_pct": 0.15,
            "max_largest_winner_profit_share": 0.5,
            "max_block_bootstrap_prob_le_zero": 0.0333,
            "block_bootstrap_samples": 200,
            "block_bootstrap_seed": 1,
        },
    }
    data.update(kw)
    path = cfg / "variants_test.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def test_variant_protocol(tmp_path):
    cfg = build_project(tmp_path)
    r = Research(cfg)
    p = plan(cfg)
    with pytest.raises(VariantProtocolError, match="not been frozen"):
        run_variant(r, p, "V1", "development")
    freeze_variants(r, p)
    with pytest.raises(VariantProtocolError, match="already frozen"):
        freeze_variants(r, p)
    dev = run_variant(r, p, "V1", "development")
    assert "gate" not in dev and dev["summary"]["closed_trades"] >= 0
    rec = r.ledger.get(dev["summary"]["experiment_id"])
    assert json.loads(rec["record_json"])["risk"]["max_portfolio_open_risk_pct"] == 0.02
    hold = run_variant(r, p, "V1", "holdout")
    g = hold["gate"]
    assert g["label"] in {"PAPER_CANDIDATE", "REJECTED", "INSUFFICIENT_EVIDENCE"}
    assert (hold["report"] / "gate.json").exists()
    (e,) = r.ledger.evaluations("VARIANT_HOLDOUT")
    assert e["label"] == g["label"] and json.loads(e["gate_json"])["variant"] == "V1"
    with pytest.raises(VariantProtocolError, match="single-use"):
        run_variant(r, p, "V1", "holdout")
    # any change to the plan after freezing is refused
    changed = plan(
        cfg, holdout_gate={**yaml.safe_load(p.read_text())["holdout_gate"], "min_closed_trades": 99}
    )
    with pytest.raises(VariantProtocolError, match="changed after it was frozen"):
        run_variant(r, changed, "V1", "development")


def test_variant_gate_labels():
    import pandas as pd

    from quant_trading.config import VariantHoldoutGate
    from quant_trading.evaluation.variants import apply_variant_gate

    gate = VariantHoldoutGate(
        min_closed_trades=3,
        stress_slippage_rate=0.001,
        max_drawdown_pct=0.15,
        max_largest_winner_profit_share=0.5,
        max_block_bootstrap_prob_le_zero=0.2,
        block_bootstrap_samples=500,
        block_bootstrap_seed=1,
    )
    months = [f"2025-{m:02d}-10" for m in range(1, 13)]
    good = pd.DataFrame({"exit_time_utc": months, "net_pnl": [10.0] * 11 + [-2.0]})
    summ = {"closed_trades": 12, "expectancy_net_usdt": 9.0, "max_drawdown": -0.05}
    assert apply_variant_gate(gate, summ, summ, good, True)["label"] == "PAPER_CANDIDATE"
    one_big = good.assign(net_pnl=[100.0] + [-1.0] * 11)
    assert apply_variant_gate(gate, summ, summ, one_big, True)["label"] == "REJECTED"
    few = {**summ, "closed_trades": 2}
    assert apply_variant_gate(gate, few, few, good.head(2), True)["label"] == (
        "INSUFFICIENT_EVIDENCE"
    )
    assert apply_variant_gate(gate, summ, summ, good, False)["label"] == "INSUFFICIENT_EVIDENCE"
    deep = {**summ, "max_drawdown": -0.2}
    assert apply_variant_gate(gate, deep, summ, good, True)["label"] == "REJECTED"
