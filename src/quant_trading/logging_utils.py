"""Structured JSON-lines logging (requirements NFR-08).

Every record carries severity, timestamp (UTC) and, when known, run_id, symbol, timeframe,
candle_ts, strategy, strategy_version and reason_code. Values under secret-looking keys are
redacted so credentials never reach a log (NFR-07).
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CONTEXT_FIELDS = (
    "run_id",
    "mode",
    "symbol",
    "timeframe",
    "candle_ts",
    "strategy",
    "strategy_version",
    "reason_code",
)

_SECRET_MARKERS = ("secret", "password", "passphrase", "token", "api_key", "apikey", "private_key")
REDACTED = "***REDACTED***"


def _is_secret_key(key: str) -> bool:
    k = key.lower()
    return any(marker in k for marker in _SECRET_MARKERS)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: (REDACTED if _is_secret_key(str(k)) else redact(v)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "severity": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for name in CONTEXT_FIELDS:
            val = getattr(record, name, None)
            if val is not None:
                payload[name] = _jsonable(val)
        extra = getattr(record, "fields", None)
        if extra:
            payload["fields"] = redact({k: _jsonable(v) for k, v in extra.items()})
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, sort_keys=True)


def configure_logging(level: str = "INFO", log_file: str | Path | None = None) -> None:
    root = logging.getLogger("quant_trading")
    root.setLevel(level.upper())
    for h in list(root.handlers):
        root.removeHandler(h)
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if log_file is not None:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    for h in handlers:
        h.setFormatter(JsonFormatter())
        root.addHandler(h)
    root.propagate = False


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name if name.startswith("quant_trading") else f"quant_trading.{name}")


def log_event(
    logger: logging.Logger,
    level: int,
    message: str,
    *,
    exc_info: bool = False,
    **fields: Any,
) -> None:
    """Log ``message`` with context fields promoted to top level and the rest under ``fields``."""
    context = {k: fields.pop(k) for k in CONTEXT_FIELDS if k in fields}
    logger.log(level, message, extra={**context, "fields": fields}, exc_info=exc_info)
