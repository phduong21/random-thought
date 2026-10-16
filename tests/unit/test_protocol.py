from pathlib import Path

import pytest
import yaml

from quant_trading.config import RobustnessConfig, load_config
from quant_trading.evaluation.ledger import Ledger
from quant_trading.evaluation.protocol import (
    assert_protocol_unchanged,
    freeze_protocol,
    protocol_content,
)
from tests.fixtures.project import build_project

ROOT = Path(__file__).resolve().parents[2]


def test_robustness_matrix_is_small_and_valid():
    rob = load_config(ROOT / "configs" / "robustness.yaml", RobustnessConfig)
    content = protocol_content(ROOT / "configs")
    for b in content["baselines"].values():
        assert 1 <= len(b["variants"]) <= 8  # predeclared, not an optimizer grid
    assert rob.cost_scenarios.stress == [0.001, 0.002]


def test_freeze_detects_later_changes(tmp_path):
    cfg = build_project(tmp_path)
    led = Ledger(tmp_path / "ledger.sqlite")
    with pytest.raises(RuntimeError, match="not been frozen"):
        assert_protocol_unchanged(cfg, led)
    freeze_protocol(cfg, led)
    assert_protocol_unchanged(cfg, led)
    rob = yaml.safe_load((cfg / "robustness.yaml").read_text())
    rob["variants"]["trend_breakout"]["4h"].append({"breakout_lookback": 40})
    (cfg / "robustness.yaml").write_text(yaml.safe_dump(rob))
    with pytest.raises(RuntimeError, match="changed after it was frozen"):
        assert_protocol_unchanged(cfg, led)
