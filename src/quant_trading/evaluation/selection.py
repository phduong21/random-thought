"""Holdout protection for parameter selection (requirements 14.3, STRATEGY_SPEC 12.4).

Any function that chooses parameters must go through ``select_parameters``, which refuses a
selection window that reaches into the final holdout.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TypeVar

import pandas as pd

from quant_trading.evaluation.splits import SplitBoundaries

P = TypeVar("P")


class HoldoutLeakError(RuntimeError):
    pass


def assert_not_holdout(window_end: pd.Timestamp, boundaries: SplitBoundaries) -> None:
    if window_end > boundaries.validation_end:
        raise HoldoutLeakError(
            f"selection window ends {window_end.isoformat()} inside the final holdout "
            f"(holdout starts after {boundaries.validation_end.isoformat()})"
        )


def select_parameters(
    candidates: Sequence[P],
    score: Callable[[P, pd.Timestamp, pd.Timestamp], float],
    window: tuple[pd.Timestamp, pd.Timestamp],
    boundaries: SplitBoundaries,
) -> tuple[P, list[tuple[P, float]]]:
    """Pick the best-scoring candidate on ``window`` only. Ties keep the earlier candidate."""
    assert_not_holdout(window[1], boundaries)
    if not candidates:
        raise ValueError("no candidates")
    scored = [(c, float(score(c, window[0], window[1]))) for c in candidates]
    best = max(scored, key=lambda cs: (cs[1], -scored.index(cs)))
    return best[0], scored
