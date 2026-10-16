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
        assert 1 <= len(b["variants"]) <= 10  # predeclared, not an optimizer grid
        # strategy C (D-11) lists 2 values for 5 parameters; most variants change 1 parameter
        assert sum(len(v) == 1 for v in b["variants"]) >= len(b["variants"]) - 1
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


def test_protocol_v2_keeps_every_v1_item_unchanged(tmp_path):
    """Adding Strategy C (D-11) must not alter what protocol v1 froze for A and B."""
    import shutil

    v2 = protocol_content(ROOT / "configs")
    old = tmp_path / "configs"
    shutil.copytree(ROOT / "configs", old)
    (old / "strategies" / "trend_pullback_1h.yaml").unlink()
    (old / "protocol_trend_pullback.yaml").unlink()
    rob = yaml.safe_load((old / "robustness.yaml").read_text())
    del rob["variants"]["trend_pullback"]
    (old / "robustness.yaml").write_text(yaml.safe_dump(rob))
    v1 = protocol_content(old)
    assert "strategy_protocols" not in v1 and "strategy_protocols" in v2
    assert v2["evaluation"] == v1["evaluation"]
    for name, b in v1["baselines"].items():
        assert v2["baselines"][name] == b
    v2_rob = dict(v2["robustness"])
    v2_rob["variants"] = {k: v for k, v in v2_rob["variants"].items() if k != "trend_pullback"}
    assert v2_rob == v1["robustness"]
