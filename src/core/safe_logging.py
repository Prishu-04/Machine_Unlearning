"""Structured logging with safeguards against recording fact values or prompts.

Rules enforced at format time for every record on the ``pgmu`` logger tree:

1. Event names must be snake_case identifiers (``fact_deleted``). Free text in
   the message position is replaced, so values cannot be interpolated into it.
   Positional message arguments are dropped.
2. Structured fields (``extra={...}``) are allowed only as bool/int/float/None or
   short identifier-like strings (no whitespace, at most 64 characters). Anything
   else is replaced by a marker that records only its length or type.
3. Fields whose names look sensitive (value, prompt, question, response,
   payload, canary, text, ...) are always replaced.
4. Exceptions are reduced to their type name; messages and tracebacks can echo
   input values (for example validation errors) and are not written.

Limitations (do not treat this as a guarantee):
- A short identifier-like value stored under an innocuous field name passes the
  shape rule, so callers must not log fact values at all. Canary values look
  like identifiers.
- The ``pgmu`` logger does not propagate and owns its handlers; handlers added
  elsewhere would bypass these rules.
- Third-party loggers (for example uvicorn) are not covered.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any, Literal, TextIO

LOGGER_NAME = "pgmu"
REDACTED = "[REDACTED]"

_EVENT_RE = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")
_SAFE_STRING_RE = re.compile(r"^[A-Za-z0-9_.:/\\-]{0,64}$")
_DENIED_KEY_RE = re.compile(
    r"(^|_)(value|values|prompt|prompts|question|response|payload|canary|secret|"
    r"password|token|vector|embedding|text|content|answer|query|body)(_|$)"
)
_STANDARD_ATTRIBUTES = frozenset(
    logging.LogRecord("x", logging.INFO, "x", 0, "x", (), None).__dict__
) | {"message", "asctime", "taskName"}


def sanitize_field(key: str, value: object) -> object:
    """Return a value that is safe to write for the given field name."""
    if _DENIED_KEY_RE.search(key.lower()):
        return REDACTED
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if _SAFE_STRING_RE.fullmatch(value):
            return str(value)
        return f"[REDACTED:len={len(value)}]"
    return f"[REDACTED:type={type(value).__name__}]"


class SafeFormatter(logging.Formatter):
    """Formats records as JSON or text lines after applying the rules above."""

    def __init__(self, output: Literal["json", "text"] = "json") -> None:
        super().__init__()
        self._output = output

    def format(self, record: logging.LogRecord) -> str:
        message = record.msg
        if isinstance(message, str) and _EVENT_RE.fullmatch(message):
            event = message
        else:
            event = "[REDACTED:event]"

        data: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": event,
        }
        if record.args:
            data["args_dropped"] = True
        for key, value in record.__dict__.items():
            if key in _STANDARD_ATTRIBUTES or key.startswith("_"):
                continue
            data[key] = sanitize_field(key, value)
        if record.exc_info and record.exc_info[0] is not None:
            data["exc_type"] = record.exc_info[0].__name__

        if self._output == "json":
            return json.dumps(data, ensure_ascii=True)
        head = f"{data.pop('ts')} {data.pop('level')} {data.pop('logger')} {data.pop('event')}"
        tail = " ".join(f"{k}={v}" for k, v in data.items())
        return f"{head} {tail}".rstrip()


def configure_logging(
    level: str = "INFO",
    output: Literal["json", "text"] = "json",
    stream: TextIO | None = None,
) -> logging.Logger:
    """(Re)configure the ``pgmu`` logger. Safe to call more than once.

    The logger owns its handlers: existing handlers are removed so that no
    unsanitized handler stays attached.
    """
    numeric = logging.getLevelNamesMapping().get(level.upper())
    if numeric is None:
        raise ValueError(f"unknown log level: {level!r}")
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(SafeFormatter(output))
    logger.addHandler(handler)
    logger.setLevel(numeric)
    logger.propagate = False
    return logger


def install_default_handler() -> None:
    """Attach a safe WARNING-level handler if the logger has none."""
    if not logging.getLogger(LOGGER_NAME).handlers:
        configure_logging("WARNING", "json")
