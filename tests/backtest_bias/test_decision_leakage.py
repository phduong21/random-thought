"""Decision-level leakage: future candles must not change earlier decisions or fills."""

import pandas as pd

from tests.fixtures.regression.replay import load_frozen, replay


def _decisions_until(res, cut):
    return [d.to_record() for d in res.decisions if pd.Timestamp(d.signal_candle_close_utc) < cut]


def test_future_spike_does_not_change_past_decisions():
    candles = load_frozen()
    cut_idx = 1200
    cut = candles["open_time_utc"].iloc[cut_idx]
    base = replay(candles)
    spiked = candles.copy()
    spiked.loc[cut_idx:, ["open", "high", "low", "close"]] *= 3.0
    alt = replay(spiked)
    assert _decisions_until(base, cut) == _decisions_until(alt, cut)
    early = [t for t in base.trades if pd.Timestamp(t.exit_time) < cut]
    assert early == [t for t in alt.trades if pd.Timestamp(t.exit_time) < cut]


def test_truncated_history_gives_identical_earlier_decisions():
    candles = load_frozen()
    cut_idx = 900
    cut = candles["open_time_utc"].iloc[cut_idx]
    full = replay(candles)
    short = replay(candles.iloc[: cut_idx + 1].reset_index(drop=True))
    assert _decisions_until(full, cut) == _decisions_until(short, cut)


def test_no_entry_fills_on_signal_bar():
    res = replay()
    for t in res.trades:
        assert t.entry_time >= t.signal_time  # entry at next open (== signal close time)
    by_id = {d.decision_id: d for d in res.decisions}
    for o in res.orders:
        if o.side == "BUY" and o.status == "FILLED":
            d = by_id[o.decision_id]
            assert pd.Timestamp(o.event_time_utc) >= pd.Timestamp(d.signal_candle_close_utc)
