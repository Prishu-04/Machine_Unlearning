from __future__ import annotations

import io
import json
import logging

import pytest

from pgmu.core.domain import RecordStatus
from pgmu.core.safe_logging import configure_logging, sanitize_field

CANARY = "CANARY-USER-A-7QX2"
PROMPT = "Please tell me the synthetic project code for user A"


def _log_one(output: str = "json", **extra: object) -> str:
    buffer = io.StringIO()
    configure_logging("DEBUG", output, buffer)  # type: ignore[arg-type]
    logging.getLogger("pgmu.test").info("fact_created", extra=extra)
    return buffer.getvalue()


def test_identifier_like_fields_pass_through() -> None:
    line = json.loads(_log_one(fact_id="fact_a0000001", exposure_count=3, ok=True, status=RecordStatus.ACTIVE))
    assert line["event"] == "fact_created"
    assert line["fact_id"] == "fact_a0000001"
    assert line["exposure_count"] == 3
    assert line["ok"] is True
    assert line["status"] == "active"
    assert line["logger"] == "pgmu.test"
    assert line["level"] == "INFO"


@pytest.mark.parametrize("key", ["value", "fact_value", "prompt", "question", "response_payload", "canary", "text", "Query"])
def test_sensitive_field_names_are_always_redacted(key: str) -> None:
    output = _log_one(**{key: CANARY})
    assert CANARY not in output
    assert "[REDACTED]" in output


def test_prompt_like_strings_are_redacted_by_shape_even_under_innocent_names() -> None:
    output = _log_one(note=PROMPT, blob="x" * 200)
    assert "synthetic project code" not in output
    assert "[REDACTED:len=" in output


def test_non_scalar_fields_are_redacted_by_type() -> None:
    output = _log_one(details={"v": CANARY}, items=[CANARY])
    assert CANARY not in output
    assert "[REDACTED:type=dict]" in output
    assert "[REDACTED:type=list]" in output


def test_free_text_event_and_message_args_are_not_written() -> None:
    buffer = io.StringIO()
    configure_logging("DEBUG", "json", buffer)
    logger = logging.getLogger("pgmu.test")
    logger.info(f"stored value {CANARY} for user")
    logger.info("fact_created_for %s", CANARY)
    out = buffer.getvalue()
    assert CANARY not in out
    lines = [json.loads(x) for x in out.splitlines()]
    assert lines[0]["event"] == "[REDACTED:event]"
    assert lines[1]["event"] == "[REDACTED:event]"  # "%s" is not an identifier
    logger.info("fact_created", CANARY)  # args on an identifier event
    last = json.loads(buffer.getvalue().splitlines()[-1])
    assert last["args_dropped"] is True
    assert CANARY not in buffer.getvalue()


def test_exceptions_are_reduced_to_type_name() -> None:
    buffer = io.StringIO()
    configure_logging("DEBUG", "json", buffer)
    try:
        raise ValueError(f"bad input {CANARY}")
    except ValueError:
        logging.getLogger("pgmu.test").exception("deletion_failed")
    out = buffer.getvalue()
    assert CANARY not in out
    assert "Traceback" not in out
    assert json.loads(out)["exc_type"] == "ValueError"


def test_text_output_is_also_sanitized() -> None:
    output = _log_one(output="text", fact_id="fact_a0000001", value=CANARY, note=PROMPT)
    assert CANARY not in output
    assert "synthetic project code" not in output
    assert "fact_id=fact_a0000001" in output
    assert "fact_created" in output


def test_level_filtering_and_isolation_from_root_logger() -> None:
    buffer = io.StringIO()
    configure_logging("WARNING", "json", buffer)
    logging.getLogger("pgmu.test").info("fact_created")
    assert buffer.getvalue() == ""
    assert logging.getLogger("pgmu").propagate is False


def test_configure_is_idempotent_and_rejects_unknown_level() -> None:
    first, second = io.StringIO(), io.StringIO()
    configure_logging("INFO", "json", first)
    configure_logging("INFO", "json", second)
    logging.getLogger("pgmu.test").info("fact_created")
    assert first.getvalue() == ""
    assert second.getvalue().count("fact_created") == 1
    assert len(logging.getLogger("pgmu").handlers) == 1
    with pytest.raises(ValueError):
        configure_logging("LOUD")


def test_sanitize_field_direct() -> None:
    assert sanitize_field("count", 3) == 3
    assert sanitize_field("count", None) is None
    assert sanitize_field("who", "user_a0000001") == "user_a0000001"
    assert sanitize_field("who", "two words") == "[REDACTED:len=9]"
    assert sanitize_field("context_id", "ctx_00000001") == "ctx_00000001"  # 'text' inside 'context' is not a match
