"""A replay on another machine may change the last float digit, never a decision."""

import math

import pytest

from quant_trading.paper.store import difference

REC = {"action": "BUY", "trade": True, "rank": 3, "x": 0.1 + 0.2, "rows": [{"w": 1e-5, "n": None}]}


def copy(**changes):
    return {**REC, **changes}


def test_last_digit_noise_is_the_same_record():
    noisy = copy(
        x=math.nextafter(REC["x"], 1),
        rows=[{"w": math.nextafter(1e-5, 1), "n": None}],
    )
    assert noisy != REC
    assert difference(REC, noisy) is None
    assert difference({"pnl": 0.0}, {"pnl": 2e-12}) is None  # cancellation around zero
    assert difference({"q": 1}, {"q": 1.0}) is None


@pytest.mark.parametrize(
    ("changed", "where"),
    [
        (copy(action="SELL"), "action 'BUY' -> 'SELL'"),
        (copy(trade=False), "trade True -> False"),
        (copy(trade=1), "trade True -> 1"),
        (copy(rank=4), "rank 3 -> 4"),
        (copy(x=0.3000001), "x "),
        (copy(rows=[{"w": 1.0001e-5, "n": None}]), "rows[0].w "),
        (copy(rows=[{"w": 1e-5, "n": 0.0}]), "rows[0].n None -> 0.0"),
        (copy(rows=[]), "rows length 1 -> 0"),
        (copy(extra=1), "record fields ['extra']"),
    ],
)
def test_real_changes_are_named(changed, where):
    assert (difference(REC, changed) or "").startswith(where)
