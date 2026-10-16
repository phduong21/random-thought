import io
import json
import logging

from quant_trading.logging_utils import REDACTED, JsonFormatter, get_logger, log_event, redact


def _capture(logger_name: str = "test_capture"):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = get_logger(logger_name)
    logger.handlers = [handler]
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    return logger, stream


def test_log_line_is_json_with_context_fields():
    logger, stream = _capture()
    log_event(
        logger,
        logging.WARNING,
        "entry blocked",
        run_id="r1",
        symbol="BTC/USDT",
        timeframe="4h",
        candle_ts="2024-01-01T04:00:00+00:00",
        strategy="trend_breakout",
        strategy_version="0.1.0",
        reason_code="COOLDOWN_ACTIVE",
        bars_left=2,
    )
    rec = json.loads(stream.getvalue().strip())
    assert rec["severity"] == "WARNING"
    assert rec["message"] == "entry blocked"
    assert rec["run_id"] == "r1"
    assert rec["symbol"] == "BTC/USDT"
    assert rec["timeframe"] == "4h"
    assert rec["strategy"] == "trend_breakout"
    assert rec["strategy_version"] == "0.1.0"
    assert rec["reason_code"] == "COOLDOWN_ACTIVE"
    assert rec["fields"] == {"bars_left": 2}
    assert rec["ts"].endswith("+00:00")
    assert rec["logger"] == "quant_trading.test_capture"


def test_one_json_object_per_line():
    logger, stream = _capture("multi")
    log_event(logger, logging.INFO, "a")
    log_event(logger, logging.INFO, "b")
    lines = stream.getvalue().strip().splitlines()
    assert [json.loads(line)["message"] for line in lines] == ["a", "b"]


def test_secrets_are_redacted():
    logger, stream = _capture("secrets")
    log_event(logger, logging.INFO, "cfg", api_key="abc", nested={"secret": "x", "ok": 1})
    rec = json.loads(stream.getvalue().strip())
    assert rec["fields"]["api_key"] == REDACTED
    assert rec["fields"]["nested"] == {"secret": REDACTED, "ok": 1}
    assert "abc" not in stream.getvalue()


def test_redact_handles_lists():
    assert redact([{"password": "p"}, 1]) == [{"password": REDACTED}, 1]


def test_exception_is_included():
    logger, stream = _capture("exc")
    try:
        raise ValueError("boom")
    except ValueError:
        log_event(logger, logging.ERROR, "failed", exc_info=True, reason_code="DATA_GAP")
    rec = json.loads(stream.getvalue().strip())
    assert "ValueError: boom" in rec["exception"]
    assert rec["reason_code"] == "DATA_GAP"
