"""Strategy C protocol end to end on the synthetic project (PROGRESS P14.4)."""

import json

import pytest
import yaml

from quant_trading.backtest.runner import Research
from quant_trading.evaluation.evaluate import evaluate_validation
from quant_trading.evaluation.protocol import freeze_protocol
from quant_trading.evaluation.pullback import (
    PullbackProtocolError,
    evaluate_pullback_holdout,
    freeze_pullback_candidates,
)
from tests.fixtures.project import build_project
from tests.integration.test_pullback_pipeline import SMALL_C


def test_validation_freeze_and_single_use_holdout(tmp_path):
    cfg = build_project(tmp_path, n_hours=24 * 500)
    (cfg / "strategies" / "trend_pullback_1h.yaml").write_text(yaml.safe_dump(SMALL_C))
    proto = yaml.safe_load((cfg / "protocol_trend_pullback.yaml").read_text())
    proto["universe"] = ["BTC/USDT", "ETH/USDT"]
    proto["clean_holdout"]["symbols"] = ["ETH/USDT"]
    proto["random_entry"] = {"simulations": 6, "pilot": 6, "max_iterations": 3, "tolerance": 0.05}
    proto["block_bootstrap"]["samples"] = 300
    (cfg / "protocol_trend_pullback.yaml").write_text(yaml.safe_dump(proto))
    r = Research(cfg)
    freeze_protocol(cfg, r.ledger, "v2")
    path = str(cfg / "strategies" / "trend_pullback_1h.yaml")
    with pytest.raises(PullbackProtocolError, match="validation missing"):
        freeze_pullback_candidates(r)
    for sym in ("BTC/USDT", "ETH/USDT"):
        res = evaluate_validation(r, path, (sym,), workers=1)
        g = json.loads((res["report_dir"] / "gate.json").read_text())
        assert g["label"] in {"PAPER_CANDIDATE", "REJECTED", "INSUFFICIENT_EVIDENCE"}
        assert any("random entry" in x for x in g["passed"] + g["failed"] + g["insufficient"])
        assert (res["report_dir"] / "random_entry_validation.csv").exists()
    frozen = freeze_pullback_candidates(r)
    assert "prob_mean_le_zero" in frozen["pooled_validation"]
    with pytest.raises(PullbackProtocolError, match="already exists"):
        freeze_pullback_candidates(r)
    out = evaluate_pullback_holdout(r, workers=1)
    assert "ETH/USDT" in out["results"]  # the clean coin always runs
    stages = {
        e["symbols"]: e["stage"]
        for e in r.ledger.evaluations()
        if e["strategy"] == "trend_pullback"
        and e["stage"] in ("FINAL_HOLDOUT", "CLEAN_HOLDOUT_CHECK")
    }
    assert stages
    for res in out["results"].values():
        if res["stage"] == "CLEAN_HOLDOUT_CHECK":
            assert res["label"].startswith("INFO_")
    with pytest.raises(PullbackProtocolError, match="single-use"):
        evaluate_pullback_holdout(r, workers=1)
