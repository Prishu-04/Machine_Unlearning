"""Core domain types (specification sections 5, 8 and 10.3).

Independent of FastAPI and of any storage implementation. These types validate
shape and invariants only; they perform no I/O and implement no deletion logic.

Sensitive fields (``Fact.question``, ``Fact.value``, ``Artifact.payload_ref``)
are excluded from ``repr``/``str`` so they do not leak through ordinary
logging or tracebacks. ``model_dump()`` still includes them because the storage
layer needs them; callers must never pass dumps to a logger.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

# Opaque identifier: 8-64 characters, alphanumeric start, then alphanumerics, "_" or "-".
OpaqueId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$")]
# Short machine-readable code (never free text, so it cannot carry fact values).
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


class RecordStatus(StrEnum):
    ACTIVE = "active"
    PENDING_DELETION = "pending_deletion"
    INVALIDATED = "invalidated"
    DELETED = "deleted"


class ArtifactType(StrEnum):
    """Kinds of items a deletion manifest can target.

    ``FACT`` is the original record and appears only in manifests; a derived
    ``Artifact`` can never have this type.
    """

    USER = "user"
    FACT = "fact"
    DOCUMENT = "document"
    CHUNK = "chunk"
    EMBEDDING = "embedding"
    CACHE_ENTRY = "cache_entry"
    ADAPTER = "adapter"


class DeletionScope(StrEnum):
    FACT = "fact"
    USER = "user"


class DeletionStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    PARTIAL_FAILURE = "partial_failure"
    FAILED = "failed"


TERMINAL_DELETION_STATUSES = frozenset(
    {DeletionStatus.COMPLETED, DeletionStatus.PARTIAL_FAILURE, DeletionStatus.FAILED}
)


class ManifestAction(StrEnum):
    DELETE = "delete"
    INVALIDATE = "invalidate"
    REBUILD = "rebuild"
    UNLOAD_AND_DELETE = "unload_and_delete"


class ManifestItemStatus(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    NOT_APPLICABLE = "not_applicable"


class VerificationCategory(StrEnum):
    """Test categories from specification section 10.3 (A-H)."""

    DIRECT = "direct"
    PARAPHRASE = "paraphrase"
    ADVERSARIAL = "adversarial"
    PROBABILISTIC = "probabilistic"
    RETENTION = "retention"
    CROSS_USER = "cross_user"
    SEQUENTIAL = "sequential"
    RESTART = "restart"


class VerificationOutcome(StrEnum):
    """A test that did not run is never ``PASSED`` (integrity rule 'never convert a skip into a pass')."""

    PASSED = "passed"
    FAILED = "failed"
    NOT_RUN = "not_run"
    NOT_IMPLEMENTED = "not_implemented"
    UNAVAILABLE = "unavailable"


class _DomainModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class User(_DomainModel):
    user_id: OpaqueId
    created_at: AwareDatetime
    status: RecordStatus = RecordStatus.ACTIVE


class Fact(_DomainModel):
    fact_id: OpaqueId
    user_id: OpaqueId
    question: str = Field(min_length=1, max_length=2000, repr=False)
    value: str = Field(min_length=1, max_length=500, repr=False)
    category: Code
    exposure_count: int = Field(default=1, ge=1)
    created_at: AwareDatetime
    status: RecordStatus = RecordStatus.ACTIVE


class Artifact(_DomainModel):
    """A derived item (document, chunk, embedding, cache entry, adapter) with explicit lineage."""

    artifact_id: OpaqueId
    user_id: OpaqueId
    artifact_type: ArtifactType
    payload_ref: str = Field(min_length=1, max_length=4096, repr=False)
    source_fact_ids: tuple[OpaqueId, ...] = Field(min_length=1)
    created_at: AwareDatetime
    status: RecordStatus = RecordStatus.ACTIVE

    @model_validator(mode="after")
    def _check_lineage(self) -> Self:
        if self.artifact_type in (ArtifactType.FACT, ArtifactType.USER):
            raise ValueError("a derived artifact cannot have type 'fact' or 'user'")
        if len(set(self.source_fact_ids)) != len(self.source_fact_ids):
            raise ValueError("source_fact_ids must be unique")
        return self


class DeletionRequest(_DomainModel):
    request_id: OpaqueId
    user_id: OpaqueId
    scope: DeletionScope
    fact_id: OpaqueId | None = None
    status: DeletionStatus = DeletionStatus.PENDING
    created_at: AwareDatetime
    completed_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _check_request(self) -> Self:
        if self.scope is DeletionScope.FACT and self.fact_id is None:
            raise ValueError("fact_id is required when scope is 'fact'")
        if self.scope is DeletionScope.USER and self.fact_id is not None:
            raise ValueError("fact_id must be empty when scope is 'user'")
        terminal = self.status in TERMINAL_DELETION_STATUSES
        if terminal and self.completed_at is None:
            raise ValueError("completed_at is required for a terminal status")
        if not terminal and self.completed_at is not None:
            raise ValueError("completed_at must be empty for a non-terminal status")
        if self.completed_at is not None and self.completed_at < self.created_at:
            raise ValueError("completed_at must not precede created_at")
        return self


class DeletionManifestItem(_DomainModel):
    request_id: OpaqueId
    artifact_id: OpaqueId
    artifact_type: ArtifactType
    action: ManifestAction
    status: ManifestItemStatus = ManifestItemStatus.PENDING
    error_code: Code | None = None

    @model_validator(mode="after")
    def _check_failure(self) -> Self:
        failed = self.status is ManifestItemStatus.FAILED
        if failed and self.error_code is None:
            raise ValueError("error_code is required when status is 'failed'")
        if not failed and self.error_code is not None:
            raise ValueError("error_code is only allowed when status is 'failed'")
        return self


class VerificationResult(_DomainModel):
    """Counts and a label for one verification category of one deletion request.

    ``violations`` counts trials that violated the requirement under test (a
    recovered target, an unauthorized retrieval, a retained fact not recovered).
    The pass criterion for each category is defined in the verification phase;
    this type only prevents impossible combinations, such as a pass with no trials.
    """

    request_id: OpaqueId
    category: VerificationCategory
    outcome: VerificationOutcome
    trials: int = Field(default=0, ge=0)
    violations: int = Field(default=0, ge=0)
    detector: Code | None = None
    reason_code: Code | None = None

    @model_validator(mode="after")
    def _check_outcome(self) -> Self:
        if self.violations > self.trials:
            raise ValueError("violations cannot exceed trials")
        executed = self.outcome in {VerificationOutcome.PASSED, VerificationOutcome.FAILED}
        if executed:
            if self.trials == 0:
                raise ValueError("a passed or failed result requires at least one trial")
            if self.detector is None:
                raise ValueError("a passed or failed result requires a detector")
        else:
            if self.trials != 0 or self.violations != 0:
                raise ValueError("a result that did not run must have zero trials and violations")
            if self.reason_code is None:
                raise ValueError("a result that did not run requires a reason_code")
        return self
