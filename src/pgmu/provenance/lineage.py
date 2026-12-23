"""Artifact registration and lineage queries (specification sections 7.2.B, 8, 8.2).

Lineage model: every artifact lists the facts it derives from **directly** in
``artifact_sources`` (a document from one fact, a chunk from several). A fact's
descendants are therefore all artifacts that cite it, found with one indexed
join; no recursive traversal is needed. Cache entries follow the same pattern in
``cache_sources``. Adapter builds will be resolved in the phase that creates them.

Every function takes a ``user_id`` and filters on it.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from pgmu.core.domain import Artifact, ArtifactType, Fact
from pgmu.db.connection import transaction
from pgmu.db.errors import (
    DuplicateIdError,
    InvalidInputError,
    InvalidStateError,
    NotFoundError,
    OwnershipError,
    RepositoryError,
)
from pgmu.storage.repositories import get_fact, get_user, list_facts

logger = logging.getLogger(__name__)

# Types stored in the ``artifacts`` table. Cache entries and adapters have their own tables.
REGISTRABLE_TYPES = frozenset({ArtifactType.DOCUMENT, ArtifactType.CHUNK, ArtifactType.EMBEDDING})
_BATCH = 500  # stays far below SQLite's bound-variable limit


@dataclass(frozen=True)
class LineageEdge:
    fact_id: str
    artifact_id: str
    artifact_type: ArtifactType


@dataclass(frozen=True)
class UserLineage:
    """Everything one user owns, with the fact-to-artifact edges between them."""

    user_id: str
    facts: tuple[Fact, ...]
    artifacts: tuple[Artifact, ...]
    edges: tuple[LineageEdge, ...]


def register_artifact(conn: sqlite3.Connection, artifact: Artifact) -> None:
    """Register an artifact together with all of its source facts, atomically.

    Raises:
        InvalidInputError: if the artifact type is not stored in ``artifacts``.
        NotFoundError: if the owning user does not exist.
        DuplicateIdError: if the artifact id already exists.
        OwnershipError: if any source fact is missing or belongs to another user.
        InvalidStateError: if any source fact is not active (a fact that is being
            deleted must not gain new derivatives).
    """
    if artifact.artifact_type not in REGISTRABLE_TYPES:
        raise InvalidInputError(f"artifact type '{artifact.artifact_type.value}' is not stored in the artifacts table")

    with transaction(conn):
        if get_user(conn, artifact.user_id) is None:
            raise NotFoundError(f"user {artifact.user_id} not found")
        if conn.execute("SELECT 1 FROM artifacts WHERE artifact_id = ?", (artifact.artifact_id,)).fetchone() is not None:
            raise DuplicateIdError(f"artifact {artifact.artifact_id} already exists")

        statuses = _source_statuses(conn, artifact.user_id, artifact.source_fact_ids)
        missing = [fact_id for fact_id in artifact.source_fact_ids if fact_id not in statuses]
        if missing:
            raise OwnershipError("source fact(s) not found for this user: " + ", ".join(missing))
        inactive = [fact_id for fact_id, status in statuses.items() if status != "active"]
        if inactive:
            raise InvalidStateError("source fact(s) are not active: " + ", ".join(sorted(inactive)))

        try:
            conn.execute(
                "INSERT INTO artifacts (artifact_id, user_id, artifact_type, payload_ref, created_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    artifact.artifact_id,
                    artifact.user_id,
                    artifact.artifact_type.value,
                    artifact.payload_ref,
                    artifact.created_at.isoformat(),
                    artifact.status.value,
                ),
            )
            conn.executemany(
                "INSERT INTO artifact_sources (artifact_id, source_fact_id, user_id) VALUES (?, ?, ?)",
                [(artifact.artifact_id, fact_id, artifact.user_id) for fact_id in artifact.source_fact_ids],
            )
        except sqlite3.IntegrityError as exc:
            raise RepositoryError(f"artifact insert rejected by a database constraint ({type(exc).__name__})") from None
    logger.info(
        "artifact_registered",
        extra={
            "artifact_id": artifact.artifact_id,
            "user_id": artifact.user_id,
            "artifact_type": artifact.artifact_type.value,
            "source_count": len(artifact.source_fact_ids),
        },
    )


def get_artifact(conn: sqlite3.Connection, user_id: str, artifact_id: str) -> Artifact | None:
    """Return the artifact only if it belongs to ``user_id``; otherwise None."""
    found = _artifacts_by_ids(conn, user_id, [artifact_id])
    return found[0] if found else None


def list_artifacts(conn: sqlite3.Connection, user_id: str) -> list[Artifact]:
    """All artifacts of one user, in creation order."""
    ids = [
        row[0]
        for row in conn.execute("SELECT artifact_id FROM artifacts WHERE user_id = ? ORDER BY created_at, artifact_id", (user_id,))
    ]
    return _artifacts_by_ids(conn, user_id, ids)


def find_descendant_artifacts(conn: sqlite3.Connection, user_id: str, fact_id: str) -> list[Artifact]:
    """Every artifact derived from ``fact_id``, including multi-source artifacts.

    A chunk built from facts A and B is returned for A and for B, and its
    ``source_fact_ids`` still lists both.

    Raises:
        NotFoundError: if the fact does not exist for this user.
    """
    if get_fact(conn, user_id, fact_id) is None:
        raise NotFoundError("fact not found for this user")
    ids = [
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT artifact_id FROM artifact_sources WHERE user_id = ? AND source_fact_id = ?",
            (user_id, fact_id),
        )
    ]
    return _artifacts_by_ids(conn, user_id, ids)


def find_dependent_cache_ids(conn: sqlite3.Connection, user_id: str, fact_id: str) -> list[str]:
    """Ids of this user's cache entries that depend on ``fact_id``.

    Raises:
        NotFoundError: if the fact does not exist for this user.
    """
    if get_fact(conn, user_id, fact_id) is None:
        raise NotFoundError("fact not found for this user")
    rows = conn.execute(
        "SELECT cache_id FROM cache_sources WHERE user_id = ? AND source_fact_id = ? ORDER BY cache_id",
        (user_id, fact_id),
    ).fetchall()
    return [row[0] for row in rows]


def list_lineage_edges(conn: sqlite3.Connection, user_id: str) -> list[LineageEdge]:
    """Fact-to-artifact edges for one user only."""
    rows = conn.execute(
        "SELECT s.source_fact_id, s.artifact_id, a.artifact_type "
        "FROM artifact_sources s JOIN artifacts a ON a.artifact_id = s.artifact_id AND a.user_id = s.user_id "
        "WHERE s.user_id = ? ORDER BY s.source_fact_id, a.created_at, s.artifact_id",
        (user_id,),
    ).fetchall()
    return [LineageEdge(row[0], row[1], ArtifactType(row[2])) for row in rows]


def get_user_lineage(conn: sqlite3.Connection, user_id: str) -> UserLineage:
    """One user's facts, artifacts and lineage edges; nothing from other users.

    Raises:
        NotFoundError: if the user does not exist.
    """
    if get_user(conn, user_id) is None:
        raise NotFoundError(f"user {user_id} not found")
    return UserLineage(
        user_id=user_id,
        facts=tuple(list_facts(conn, user_id)),
        artifacts=tuple(list_artifacts(conn, user_id)),
        edges=tuple(list_lineage_edges(conn, user_id)),
    )


def find_orphan_artifacts(conn: sqlite3.Connection, user_id: str) -> list[str]:
    """Ids of artifacts with no registered source fact (an integrity violation)."""
    rows = conn.execute(
        "SELECT a.artifact_id FROM artifacts a LEFT JOIN artifact_sources s ON s.artifact_id = a.artifact_id "
        "WHERE a.user_id = ? AND s.artifact_id IS NULL ORDER BY a.artifact_id",
        (user_id,),
    ).fetchall()
    return [row[0] for row in rows]


def _placeholders(count: int) -> str:
    # Only "?" markers are interpolated; every value is still bound as a parameter.
    return ",".join("?" * count)


def _source_statuses(conn: sqlite3.Connection, user_id: str, fact_ids: Sequence[str]) -> dict[str, str]:
    statuses: dict[str, str] = {}
    for start in range(0, len(fact_ids), _BATCH):
        batch = list(fact_ids[start : start + _BATCH])
        rows = conn.execute(
            f"SELECT fact_id, status FROM facts WHERE user_id = ? AND fact_id IN ({_placeholders(len(batch))})",
            [user_id, *batch],
        )
        statuses.update({row[0]: row[1] for row in rows})
    return statuses


def _artifacts_by_ids(conn: sqlite3.Connection, user_id: str, artifact_ids: Sequence[str]) -> list[Artifact]:
    """Load artifacts (with all of their sources) for one user, ordered by creation time."""
    rows: list[sqlite3.Row] = []
    sources: dict[str, list[str]] = {}
    for start in range(0, len(artifact_ids), _BATCH):
        batch = list(artifact_ids[start : start + _BATCH])
        marks = _placeholders(len(batch))
        rows.extend(
            conn.execute(
                "SELECT artifact_id, user_id, artifact_type, payload_ref, created_at, status "
                f"FROM artifacts WHERE user_id = ? AND artifact_id IN ({marks})",
                [user_id, *batch],
            ).fetchall()
        )
        for source in conn.execute(
            f"SELECT artifact_id, source_fact_id FROM artifact_sources WHERE user_id = ? AND artifact_id IN ({marks}) "
            "ORDER BY source_fact_id",
            [user_id, *batch],
        ):
            sources.setdefault(source[0], []).append(source[1])
    rows.sort(key=lambda row: (row["created_at"], row["artifact_id"]))
    for row in rows:
        if row["artifact_id"] not in sources:
            # Raised here, not as a validation error, so the message cannot echo payload data.
            raise RepositoryError(f"artifact {row['artifact_id']} has no registered source facts")
    return [
        Artifact(
            artifact_id=row["artifact_id"],
            user_id=row["user_id"],
            artifact_type=row["artifact_type"],
            payload_ref=row["payload_ref"],
            source_fact_ids=tuple(sources.get(row["artifact_id"], ())),
            created_at=row["created_at"],
            status=row["status"],
        )
        for row in rows
    ]
