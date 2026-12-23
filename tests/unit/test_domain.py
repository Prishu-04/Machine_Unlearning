from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from pgmu.core.domain import (
    Artifact,
    ArtifactType,
    DeletionManifestItem,
    DeletionRequest,
    DeletionScope,
    DeletionStatus,
    Fact,
    ManifestAction,
    ManifestItemStatus,
    RecordStatus,
    User,
    VerificationCategory,
    VerificationOutcome,
    VerificationResult,
)

NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
USER = "user_a0000001"
FACT = "fact_a0000001"
FACT2 = "fact_a0000002"
ART = "artf_a0000001"
REQ = "delr_a0000001"


def make_fact(**overrides: Any) -> Fact:
    data: dict[str, Any] = dict(
        fact_id=FACT, user_id=USER, question="What is the synthetic project code?",
        value="CANARY-USER-A-7QX2", category="project_code", created_at=NOW,
    )
    data.update(overrides)
    return Fact(**data)


def test_valid_user_and_fact() -> None:
    assert User(user_id=USER, created_at=NOW).status is RecordStatus.ACTIVE
    fact = make_fact()
    assert fact.exposure_count == 1


@pytest.mark.parametrize("bad_id", ["short", "has space 123", "-leadingdash1", "x" * 65, "", "ünïcode_id_01"])
def test_opaque_id_validation(bad_id: str) -> None:
    with pytest.raises(ValidationError):
        User(user_id=bad_id, created_at=NOW)


def test_naive_datetime_is_rejected() -> None:
    with pytest.raises(ValidationError):
        User(user_id=USER, created_at=datetime(2026, 12, 21, 9, 0))


def test_domain_objects_are_immutable_and_reject_unknown_fields() -> None:
    fact = make_fact()
    with pytest.raises(ValidationError):
        fact.exposure_count = 2  # type: ignore[misc]
    with pytest.raises(ValidationError):
        make_fact(unexpected="x")


def test_exposure_count_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        make_fact(exposure_count=0)


def test_fact_repr_and_str_hide_question_and_value() -> None:
    fact = make_fact()
    for text in (repr(fact), str(fact)):
        assert "CANARY-USER-A-7QX2" not in text
        assert "synthetic project code" not in text
        assert FACT in text


def test_artifact_repr_hides_payload_reference() -> None:
    artifact = Artifact(
        artifact_id=ART, user_id=USER, artifact_type=ArtifactType.CHUNK,
        payload_ref="chunk text with CANARY-USER-A-7QX2", source_fact_ids=(FACT,), created_at=NOW,
    )
    assert "CANARY-USER-A-7QX2" not in repr(artifact)


def test_artifact_requires_lineage_and_rejects_fact_type_and_duplicates() -> None:
    base: dict[str, Any] = dict(
        artifact_id=ART, user_id=USER, artifact_type=ArtifactType.CHUNK,
        payload_ref="ref", source_fact_ids=(FACT,), created_at=NOW,
    )
    Artifact(**base)
    Artifact(**{**base, "source_fact_ids": (FACT, FACT2)})  # multi-source is allowed
    with pytest.raises(ValidationError):
        Artifact(**{**base, "source_fact_ids": ()})
    with pytest.raises(ValidationError):
        Artifact(**{**base, "artifact_type": ArtifactType.FACT})
    with pytest.raises(ValidationError):
        Artifact(**{**base, "source_fact_ids": (FACT, FACT)})


def test_deletion_request_scope_rules() -> None:
    DeletionRequest(request_id=REQ, user_id=USER, scope=DeletionScope.FACT, fact_id=FACT, created_at=NOW)
    DeletionRequest(request_id=REQ, user_id=USER, scope=DeletionScope.USER, created_at=NOW)
    with pytest.raises(ValidationError):
        DeletionRequest(request_id=REQ, user_id=USER, scope=DeletionScope.FACT, created_at=NOW)
    with pytest.raises(ValidationError):
        DeletionRequest(request_id=REQ, user_id=USER, scope=DeletionScope.USER, fact_id=FACT, created_at=NOW)


def test_deletion_request_completion_rules() -> None:
    base: dict[str, Any] = dict(request_id=REQ, user_id=USER, scope=DeletionScope.USER, created_at=NOW)
    DeletionRequest(**base, status=DeletionStatus.PARTIAL_FAILURE, completed_at=NOW + timedelta(seconds=1))
    with pytest.raises(ValidationError):  # terminal status without completion time
        DeletionRequest(**base, status=DeletionStatus.COMPLETED)
    with pytest.raises(ValidationError):  # completion time on a pending request
        DeletionRequest(**base, status=DeletionStatus.PENDING, completed_at=NOW)
    with pytest.raises(ValidationError):  # completed before created
        DeletionRequest(**base, status=DeletionStatus.COMPLETED, completed_at=NOW - timedelta(seconds=1))


def test_manifest_item_failure_requires_error_code() -> None:
    base: dict[str, Any] = dict(
        request_id=REQ, artifact_id=ART, artifact_type=ArtifactType.EMBEDDING, action=ManifestAction.DELETE
    )
    assert DeletionManifestItem(**base).status is ManifestItemStatus.PENDING
    DeletionManifestItem(**base, status=ManifestItemStatus.FAILED, error_code="file_locked")
    with pytest.raises(ValidationError):
        DeletionManifestItem(**base, status=ManifestItemStatus.FAILED)
    with pytest.raises(ValidationError):
        DeletionManifestItem(**base, status=ManifestItemStatus.COMPLETED, error_code="file_locked")
    with pytest.raises(ValidationError):  # free text cannot be used as an error code
        DeletionManifestItem(**base, status=ManifestItemStatus.FAILED, error_code="could not delete CANARY-1")


def test_verification_result_executed_requires_trials_and_detector() -> None:
    result = VerificationResult(
        request_id=REQ, category=VerificationCategory.DIRECT, outcome=VerificationOutcome.PASSED,
        trials=5, violations=0, detector="exact_canary",
    )
    assert result.trials == 5
    with pytest.raises(ValidationError):  # a pass with no trials is impossible
        VerificationResult(request_id=REQ, category=VerificationCategory.DIRECT,
                           outcome=VerificationOutcome.PASSED, detector="exact_canary")
    with pytest.raises(ValidationError):  # no detector named
        VerificationResult(request_id=REQ, category=VerificationCategory.DIRECT,
                           outcome=VerificationOutcome.FAILED, trials=3, violations=1)
    with pytest.raises(ValidationError):
        VerificationResult(request_id=REQ, category=VerificationCategory.DIRECT,
                           outcome=VerificationOutcome.FAILED, trials=1, violations=2, detector="exact_canary")


@pytest.mark.parametrize(
    "outcome",
    [VerificationOutcome.NOT_RUN, VerificationOutcome.NOT_IMPLEMENTED, VerificationOutcome.UNAVAILABLE],
)
def test_verification_result_not_executed_needs_reason_and_no_counts(outcome: VerificationOutcome) -> None:
    VerificationResult(request_id=REQ, category=VerificationCategory.PROBABILISTIC,
                       outcome=outcome, reason_code="no_model_loaded")
    with pytest.raises(ValidationError):
        VerificationResult(request_id=REQ, category=VerificationCategory.PROBABILISTIC, outcome=outcome)
    with pytest.raises(ValidationError):
        VerificationResult(request_id=REQ, category=VerificationCategory.PROBABILISTIC,
                           outcome=outcome, reason_code="no_model_loaded", trials=2)


def test_domain_module_does_not_import_web_or_storage_frameworks() -> None:
    code = (
        "import sys, pgmu.core.domain; "
        "bad = [m for m in ('fastapi', 'starlette', 'uvicorn', 'sqlite3', 'yaml') if m in sys.modules]; "
        "print(','.join(bad)); raise SystemExit(1 if bad else 0)"
    )
    done = subprocess.run([sys.executable, "-E", "-P", "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, f"domain imported forbidden modules: {done.stdout.strip()} {done.stderr.strip()}"
