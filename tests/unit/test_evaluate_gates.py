import pandas as pd

from quant_trading.config import GateConfig
from quant_trading.evaluation.evaluate import apply_gates, walk_forward_windows
from quant_trading.evaluation.splits import SplitBoundaries

G = GateConfig()


def wf(n_usable, n_positive, n_empty=0):
    rows = [{"baseline_usable": True, "baseline_positive": i < n_positive} for i in range(n_usable)]
    rows += [{"baseline_usable": False, "baseline_positive": False}] * n_empty
    return pd.DataFrame(rows)


def oos(trades=40, exp=10.0, dd=-0.05):
    return {"closed_trades": trades, "expectancy_net_usdt": exp, "max_drawdown": dd}


GOOD_CONC = {"largest_winner_share": 0.2}


def test_all_gates_pass_gives_paper_candidate():
    g = apply_gates(
        G,
        oos=oos(),
        oos_valid=True,
        stress={"expectancy_net_usdt": 5.0},
        wf=wf(10, 7),
        conc=GOOD_CONC,
    )
    assert g.label == "PAPER_CANDIDATE" and not g.failed and not g.insufficient


def test_negative_expectancy_with_enough_trades_is_rejected():
    g = apply_gates(
        G,
        oos=oos(exp=-3.0),
        oos_valid=True,
        stress={"expectancy_net_usdt": -8.0},
        wf=wf(10, 7),
        conc=GOOD_CONC,
    )
    assert g.label == "REJECTED"


def test_too_few_trades_is_insufficient_not_rejected():
    g = apply_gates(
        G,
        oos=oos(trades=12, exp=-3.0),
        oos_valid=True,
        stress={"expectancy_net_usdt": -8.0},
        wf=wf(10, 2),
        conc=GOOD_CONC,
    )
    assert g.label == "INSUFFICIENT_EVIDENCE"


def test_stress_cost_erasing_edge_rejects():
    g = apply_gates(
        G,
        oos=oos(),
        oos_valid=True,
        stress={"expectancy_net_usdt": -1.0},
        wf=wf(10, 7),
        conc=GOOD_CONC,
    )
    assert g.label == "REJECTED"
    assert any("stressed-cost" in f for f in g.failed)


def test_walk_forward_majority_required_strictly():
    g = apply_gates(
        G,
        oos=oos(),
        oos_valid=True,
        stress={"expectancy_net_usdt": 5.0},
        wf=wf(10, 5),
        conc=GOOD_CONC,
    )
    assert g.label == "REJECTED"


def test_too_few_usable_wf_windows_is_insufficient():
    g = apply_gates(
        G,
        oos=oos(),
        oos_valid=True,
        stress={"expectancy_net_usdt": 5.0},
        wf=wf(3, 3, n_empty=10),
        conc=GOOD_CONC,
    )
    assert g.label == "INSUFFICIENT_EVIDENCE"


def test_outlier_dependence_rejects():
    g = apply_gates(
        G,
        oos=oos(),
        oos_valid=True,
        stress={"expectancy_net_usdt": 5.0},
        wf=wf(10, 7),
        conc={"largest_winner_share": 0.8},
    )
    assert g.label == "REJECTED"


def test_excess_drawdown_rejects():
    g = apply_gates(
        G,
        oos=oos(dd=-0.2),
        oos_valid=True,
        stress={"expectancy_net_usdt": 5.0},
        wf=wf(10, 7),
        conc=GOOD_CONC,
    )
    assert g.label == "REJECTED"


def test_invalid_run_is_insufficient():
    g = apply_gates(
        G,
        oos=oos(),
        oos_valid=False,
        stress={"expectancy_net_usdt": 5.0},
        wf=wf(10, 7),
        conc=GOOD_CONC,
    )
    assert g.label == "INSUFFICIENT_EVIDENCE"


def test_walk_forward_windows_stay_before_holdout_and_roll():
    b = SplitBoundaries(
        *(
            pd.Timestamp(x, tz="UTC")
            for x in ("2018-01-01", "2022-01-01", "2023-06-01", "2025-01-01")
        )
    )
    ws = walk_forward_windows(b, 24, 3, 3)
    assert ws[0]["test_start"] == pd.Timestamp("2020-01-01", tz="UTC")
    assert all(w["test_end"] <= b.validation_end for w in ws)
    assert all(w["train_end"] == w["test_start"] for w in ws)
    assert all((w["train_end"] - w["train_start"]).days in range(729, 733) for w in ws)
    starts = [w["test_start"] for w in ws]
    assert starts == sorted(starts) and len(set(starts)) == len(starts)
    assert len(ws) == 13  # 2020-01 .. 2023-03 test starts
