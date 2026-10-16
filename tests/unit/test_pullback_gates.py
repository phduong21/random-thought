"""Strategy C gates (PROGRESS D-11, P14.4)."""

import numpy as np
import pandas as pd
import pytest

from quant_trading.config import PullbackHoldoutGate, PullbackValidationGate
from quant_trading.evaluation.evaluate import apply_pullback_gates, net_without_top
from quant_trading.evaluation.pullback import (
    apply_pullback_holdout_gate,
    monthly_matrix,
    pooled_block_bootstrap,
)

G = PullbackValidationGate(
    min_closed_trades=100,
    stress_slippage_rate=0.002,
    min_gross_to_cost_ratio=2.0,
    max_block_bootstrap_prob_le_zero=0.05,
    max_drawdown_pct=0.15,
    max_largest_winner_profit_share=0.5,
    net_positive_without_top_n=3,
    min_positive_walk_forward_fraction=0.5,
    min_usable_walk_forward_windows=6,
    min_random_entry_percentile=90,
)


def wf(pos=5, neg=2):
    return pd.DataFrame(
        {"baseline_usable": [True] * (pos + neg), "baseline_positive": [True] * pos + [False] * neg}
    )


def good():
    oos = {"closed_trades": 150, "expectancy_net_usdt": 5.0, "max_drawdown": -0.06}
    extra = {
        "gross_pnl_before_costs": 3000.0,
        "total_costs": 1000.0,
        "block_bootstrap": {"prob_mean_le_zero": 0.01},
        "largest_winner_share": 0.1,
        "net_without_top_n": 400.0,
        "random_entry": {"percentile_expectancy": 96.0},
    }
    return oos, {"expectancy_net_usdt": 2.0}, extra


def test_all_criteria_pass():
    oos, stress, extra = good()
    assert (
        apply_pullback_gates(G, oos=oos, oos_valid=True, stress=stress, wf=wf(), extra=extra).label
        == "PAPER_CANDIDATE"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"stress": {"expectancy_net_usdt": -0.1}},
        {"extra": {"gross_pnl_before_costs": 1900.0}},  # 1.9 x costs
        {"extra": {"block_bootstrap": {"prob_mean_le_zero": 0.06}}},
        {"oos": {"max_drawdown": -0.16}},
        {"extra": {"largest_winner_share": 0.51}},
        {"extra": {"net_without_top_n": -1.0}},
        {"extra": {"random_entry": {"percentile_expectancy": 89.9}}},
        {"wf": wf(3, 4)},
    ],
)
def test_each_criterion_can_reject(change):
    oos, stress, extra = good()
    w = change.get("wf", wf())
    oos = {**oos, **change.get("oos", {})}
    stress = change.get("stress", stress)
    extra = {**extra, **change.get("extra", {})}
    g = apply_pullback_gates(G, oos=oos, oos_valid=True, stress=stress, wf=w, extra=extra)
    assert g.label == "REJECTED" and g.failed


def test_small_sample_or_few_windows_is_insufficient():
    oos, stress, extra = good()
    few = apply_pullback_gates(
        G, oos={**oos, "closed_trades": 60}, oos_valid=True, stress=stress, wf=wf(), extra=extra
    )
    assert few.label == "INSUFFICIENT_EVIDENCE"
    short = apply_pullback_gates(
        G, oos=oos, oos_valid=True, stress=stress, wf=wf(3, 1), extra=extra
    )
    assert short.label == "INSUFFICIENT_EVIDENCE"


def test_net_without_top():
    assert net_without_top(np.array([10.0, 5.0, 3.0, 1.0, -4.0]), 3) == pytest.approx(-3.0)
    assert net_without_top(np.array([-1.0, -2.0]), 3) == pytest.approx(-3.0)  # losers stay


def test_monthly_matrix_and_pooled_bootstrap():
    t = {
        "A": pd.DataFrame(
            {
                "exit_time_utc": ["2024-01-05", "2024-01-20", "2024-03-02"],
                "net_pnl": [10.0, -2.0, 5.0],
            }
        ),
        "B": pd.DataFrame(columns=["exit_time_utc", "net_pnl"]),
    }
    m = monthly_matrix(
        t, pd.Timestamp("2023-12-31", tz="UTC"), pd.Timestamp("2024-03-31", tz="UTC")
    )
    assert list(m["A"]) == [0.0, 8.0, 0.0, 5.0] and list(m["B"]) == [0.0] * 4
    pooled = pooled_block_bootstrap(m, 2000, 1)
    assert pooled["months"] == 4 and pooled["mean_monthly_net_per_coin"] == pytest.approx(13 / 8)
    assert 0 <= pooled["prob_mean_le_zero"] < 0.5


def test_holdout_gate():
    g = PullbackHoldoutGate(
        min_closed_trades=40,
        stress_slippage_rate=0.002,
        max_drawdown_pct=0.15,
        max_largest_winner_profit_share=0.5,
        net_positive_without_top_n=3,
        min_random_entry_percentile=75,
    )
    base = {"closed_trades": 50, "expectancy_net_usdt": 3.0, "max_drawdown": -0.05}
    extra = {
        "largest_winner_share": 0.2,
        "net_without_top_n": 50.0,
        "random_entry": {"percentile_expectancy": 80.0},
    }
    assert (
        apply_pullback_holdout_gate(g, base, {"expectancy_net_usdt": 1.0}, extra, True)["label"]
        == "PAPER_CANDIDATE"
    )
    bad = {**extra, "random_entry": {"percentile_expectancy": 60.0}}
    assert (
        apply_pullback_holdout_gate(g, base, {"expectancy_net_usdt": 1.0}, bad, True)["label"]
        == "REJECTED"
    )
    few = {**base, "closed_trades": 30}
    assert (
        apply_pullback_holdout_gate(g, few, {"expectancy_net_usdt": 1.0}, extra, True)["label"]
        == "INSUFFICIENT_EVIDENCE"
    )
