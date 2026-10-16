import json

import pandas as pd
import pytest
import yaml

from quant_trading.backtest.runner import Research
from quant_trading.evaluation.evaluate import LABELS, evaluate_validation
from quant_trading.evaluation.protocol import freeze_protocol
from tests.fixtures.project import build_project


@pytest.fixture(scope="module")
def evaluated(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("evalproj")
    cfg = build_project(tmp, n_hours=24 * 500)
    ev = yaml.safe_load((cfg / "evaluation.yaml").read_text())
    ev["walk_forward"].update({"train_months": 3, "test_months": 1, "step_months": 1})
    (cfg / "evaluation.yaml").write_text(yaml.safe_dump(ev))
    research = Research(cfg)
    freeze_protocol(cfg, research.ledger)
    res = evaluate_validation(
        research, str(cfg / "strategies" / "small_trend_4h.yaml"), ("BTC/USDT",)
    )
    return research, res, cfg


def test_evaluation_writes_all_artifacts(evaluated):
    _, res, _ = evaluated
    d = res["report_dir"]
    for f in (
        "cost_sensitivity.csv",
        "robustness_matrix.csv",
        "walk_forward_windows.csv",
        "subperiods.csv",
        "concentration.json",
        "gate.json",
        "summary.md",
    ):
        assert (d / f).exists(), f
    assert res["label"] in LABELS
    assert "Evaluation (VALIDATION)" in (d / "summary.md").read_text()


def test_cost_and_robustness_tables(evaluated):
    _, res, _ = evaluated
    costs = res["costs"]
    assert costs["slippage_per_side"].tolist() == [0.0005, 0.001, 0.002]
    assert len(res["robust"]) == 7 and res["robust"]["variant"].iloc[0] == "baseline"


def test_walk_forward_windows_are_out_of_sample_and_before_holdout(evaluated):
    research, res, _ = evaluated
    wf = res["wf"]
    assert len(wf) >= 4
    for _, r in wf.iterrows():
        assert pd.Timestamp(r["train_end"]) <= pd.Timestamp(r["test_start"])
        assert pd.Timestamp(r["test_end"]) <= research.boundaries.validation_end


def test_evaluation_is_recorded_and_holdout_untouched(evaluated):
    research, res, _ = evaluated
    rows = research.ledger.evaluations("VALIDATION")
    assert rows[-1]["label"] == res["label"]
    assert json.loads(rows[-1]["gate_json"])["details"]["provisional"] is True
    assert research.ledger.holdout_status("trend_breakout", "4h") == "UNTOUCHED"


def test_changed_protocol_blocks_evaluation(evaluated):
    research, _, cfg = evaluated
    rob = yaml.safe_load((cfg / "robustness.yaml").read_text())
    rob["cost_scenarios"]["stress"] = [0.003]
    (cfg / "robustness.yaml").write_text(yaml.safe_dump(rob))
    with pytest.raises(RuntimeError, match="changed after it was frozen"):
        evaluate_validation(
            research, str(cfg / "strategies" / "small_trend_4h.yaml"), ("BTC/USDT",)
        )


def _cfg_hash(path):
    from quant_trading.config import StrategyConfig, config_hash, load_config

    return config_hash(load_config(path, StrategyConfig))


def test_holdout_requires_frozen_candidate_and_is_single_use(tmp_path):
    from quant_trading.evaluation.evaluate import (
        HoldoutProtocolError,
        evaluate_holdout,
        freeze_candidates,
    )

    cfg = build_project(tmp_path, n_hours=24 * 500)
    ev = yaml.safe_load((cfg / "evaluation.yaml").read_text())
    ev["walk_forward"].update({"train_months": 3, "test_months": 1, "step_months": 1})
    ev["gates"].update(
        {
            "min_oos_closed_trades": 1,
            "min_usable_walk_forward_windows": 1,
            "min_positive_walk_forward_fraction": 0.01,
            "max_drawdown_pct": 0.99,
            "max_largest_winner_profit_share": 1.0,
        }
    )
    (cfg / "evaluation.yaml").write_text(yaml.safe_dump(ev))
    research = Research(cfg)
    freeze_protocol(cfg, research.ledger)
    strat = str(cfg / "strategies" / "small_trend_4h.yaml")
    with pytest.raises(HoldoutProtocolError, match="no frozen candidate"):
        evaluate_holdout(research, strat, ("BTC/USDT",))
    val = evaluate_validation(research, strat, ("BTC/USDT",))
    # Test scaffolding: force this validation result to count as a candidate so the holdout path
    # is exercised regardless of how the synthetic data happens to perform.
    research.ledger.record_evaluation(
        stage="VALIDATION",
        strategy="trend_breakout",
        timeframe="4h",
        symbols=["BTC/USDT"],
        cfg_hash=_cfg_hash(strat),
        base_experiment_id=val["experiment_id"],
        label="PAPER_CANDIDATE",
        gate={},
        report_path=str(val["report_dir"]),
    )
    frozen = freeze_candidates(research)
    assert len(frozen["candidates"]) == 1
    assert research.ledger.holdout_status("trend_breakout", "4h") == "UNTOUCHED"
    res = evaluate_holdout(research, strat, ("BTC/USDT",))
    assert res["label"] in LABELS
    assert research.ledger.holdout_status("trend_breakout", "4h") == "EVALUATED_ONCE"
    assert (res["report_dir"] / "gate.json").exists()
    with pytest.raises(HoldoutProtocolError, match="single-use"):
        evaluate_holdout(research, strat, ("BTC/USDT",))
    with pytest.raises(HoldoutProtocolError, match="not a frozen candidate"):
        evaluate_holdout(research, strat, ("ETH/USDT",))


def test_holdout_gate_labels():
    from quant_trading.config import HoldoutGateConfig
    from quant_trading.evaluation.evaluate import apply_holdout_gates

    r = HoldoutGateConfig()
    ok = {"closed_trades": 20, "expectancy_net_usdt": 5.0, "max_drawdown": -0.05}
    assert (
        apply_holdout_gates(
            r,
            holdout=ok,
            stress={"expectancy_net_usdt": 2.0},
            combined_largest_winner_share=0.3,
            valid=True,
        ).label
        == "PAPER_CANDIDATE"
    )
    bad = {**ok, "expectancy_net_usdt": -1.0}
    assert (
        apply_holdout_gates(
            r,
            holdout=bad,
            stress={"expectancy_net_usdt": -2.0},
            combined_largest_winner_share=0.3,
            valid=True,
        ).label
        == "REJECTED"
    )
    few = {**bad, "closed_trades": 4}
    assert (
        apply_holdout_gates(
            r,
            holdout=few,
            stress={"expectancy_net_usdt": -2.0},
            combined_largest_winner_share=0.3,
            valid=True,
        ).label
        == "INSUFFICIENT_EVIDENCE"
    )
