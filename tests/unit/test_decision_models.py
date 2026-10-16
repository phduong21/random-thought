from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from quant_trading.decision.models import (
    ALLOWED_TRANSITIONS,
    Action,
    DataInfo,
    Decision,
    EntryInfo,
    InvalidTransition,
    PositionState,
    ReasonCode,
    RiskInfo,
    StrategyRef,
    clean_float,
    idempotency_key,
    transition,
)

T = datetime(2024, 1, 1, 4, tzinfo=UTC)
SPEC_REASON_CODES = [
    "DATA_NOT_READY",
    "DATA_GAP",
    "STALE_MARKET_DATA",
    "INDICATOR_WARMUP",
    "NO_ENTRY_SETUP",
    "POSITION_ALREADY_OPEN",
    "COOLDOWN_ACTIVE",
    "ENTRY_GAP_TOO_LARGE",
    "BREAKOUT_FAILED_AT_NEXT_OPEN",
    "INVALID_STOP",
    "INSUFFICIENT_CASH",
    "BELOW_MIN_NOTIONAL",
    "POSITION_NOTIONAL_LIMIT",
    "GROSS_EXPOSURE_LIMIT",
    "OPEN_RISK_LIMIT",
    "MAX_OPEN_POSITIONS",
    "DRAWDOWN_CIRCUIT_BREAKER",
    "INVALID_RISK_CONFIG",
    "DUPLICATE_IDEMPOTENCY_KEY",
]


def _decision(**overrides):
    base = dict(
        decision_id="d1",
        idempotency_key="k1",
        mode="BACKTEST",
        account="acct",
        generated_at_utc=T,
        signal_candle_close_utc=T,
        symbol="BTC/USDT",
        timeframe="4h",
        strategy=StrategyRef(name="trend_breakout", version="0.1.0", config_hash="h"),
        action=Action.NO_TRADE,
        execution_status="NOT_APPLICABLE",
        position_state_before=PositionState.FLAT,
        reason_codes=[ReasonCode.NO_ENTRY_SETUP],
        risk=RiskInfo(status="NOT_EVALUATED"),
        data=DataInfo(quality_status="VALID", last_candle_final=True),
    )
    base.update(overrides)
    return Decision(**base)


def test_all_spec_reason_codes_exist():
    for code in SPEC_REASON_CODES:
        assert ReasonCode(code).value == code
    assert ReasonCode("ENTRY_CANCELLED_DATA_GAP")
    assert ReasonCode("MAX_HOLDING_PERIOD")


def test_display_action_mapping():
    assert _decision().display_action == "NO_TRADE"
    buy = _decision(
        action=Action.ENTER_LONG,
        execution_status="PENDING_NEXT_OPEN",
        risk=RiskInfo(status="APPROVED"),
        entry=EntryInfo(reference_price=100.0),
        reason_codes=[ReasonCode.CLOSE_BREAKOUT_CONFIRMED],
    )
    assert buy.display_action == "BUY"
    assert buy.to_record()["display_action"] == "BUY"


def test_buy_must_be_risk_approved_and_pending():
    with pytest.raises(ValidationError, match="APPROVED"):
        _decision(
            action=Action.ENTER_LONG,
            execution_status="PENDING_NEXT_OPEN",
            risk=RiskInfo(status="REJECTED"),
            entry=EntryInfo(),
        )
    with pytest.raises(ValidationError):
        _decision(
            action=Action.ENTER_LONG,
            execution_status="NOT_APPLICABLE",
            risk=RiskInfo(status="APPROVED"),
            entry=EntryInfo(),
        )


def test_hold_only_for_open_position():
    with pytest.raises(ValidationError, match="HOLD"):
        _decision(action=Action.HOLD, reason_codes=[ReasonCode.POSITION_HELD])
    ok = _decision(
        action=Action.HOLD,
        position_state_before=PositionState.OPEN,
        reason_codes=[ReasonCode.POSITION_HELD],
    )
    assert ok.display_action == "HOLD"


def test_unknown_values_must_be_null_not_nan():
    with pytest.raises(ValidationError):
        _decision(features={"atr": float("nan")})
    with pytest.raises(ValidationError):
        _decision(stop_loss_price=float("inf"))
    d = _decision(features={"atr": None})
    assert d.to_record()["features"]["atr"] is None


def test_timestamps_must_be_utc():
    with pytest.raises(ValidationError):
        _decision(generated_at_utc=datetime(2024, 1, 1))
    with pytest.raises(ValidationError):
        _decision(signal_candle_close_utc=datetime(2024, 1, 1, tzinfo=timezone(timedelta(hours=7))))


def test_reason_required_and_extra_fields_rejected():
    with pytest.raises(ValidationError):
        _decision(reason_codes=[])
    with pytest.raises(ValidationError):
        _decision(confidence=0.93)


def test_record_is_json_serialisable():
    import json

    json.dumps(_decision().to_record())


def test_clean_float():
    assert clean_float(float("nan")) is None
    assert clean_float(None) is None
    assert clean_float(1) == 1.0


# --- state machine ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("FLAT", "ENTRY_PENDING"),
        ("ENTRY_PENDING", "OPEN"),
        ("ENTRY_PENDING", "FLAT"),
        ("OPEN", "EXIT_PENDING"),
        ("OPEN", "COOLDOWN"),
        ("EXIT_PENDING", "FLAT"),
        ("COOLDOWN", "FLAT"),
        ("FLAT", "ENTRY_PAUSED"),
        ("ENTRY_PAUSED", "FLAT"),
    ],
)
def test_allowed_transitions(a, b):
    assert transition(PositionState(a), PositionState(b)) == PositionState(b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("FLAT", "OPEN"),  # no fill without a pending entry
        ("FLAT", "EXIT_PENDING"),
        ("OPEN", "ENTRY_PENDING"),  # no pyramiding
        ("EXIT_PENDING", "OPEN"),
        ("ENTRY_PAUSED", "ENTRY_PENDING"),  # paused must be reset first
        ("COOLDOWN", "ENTRY_PENDING"),
    ],
)
def test_invalid_transitions_raise(a, b):
    with pytest.raises(InvalidTransition):
        transition(PositionState(a), PositionState(b))


def test_every_state_has_transition_rules():
    assert set(ALLOWED_TRANSITIONS) == set(PositionState)


# --- idempotency key -------------------------------------------------------------------------


def test_idempotency_key_stable_and_sensitive():
    kw = dict(
        mode="BACKTEST",
        account="a",
        symbol="BTC/USDT",
        timeframe="1h",
        candle_close_utc=T,
        strategy_name="trend_breakout",
        strategy_version="0.1.0",
        config_hash="h",
    )
    k = idempotency_key(**kw)
    assert k == idempotency_key(**kw)
    for field, other in [
        ("symbol", "ETH/USDT"),
        ("timeframe", "4h"),
        ("candle_close_utc", T + timedelta(hours=1)),
        ("strategy_version", "0.1.1"),
        ("config_hash", "h2"),
    ]:
        assert idempotency_key(**{**kw, field: other}) != k
