"""Build document, chunk and embedding artifacts from facts, with provenance.

The text is generated here from the facts themselves, so the registered source
ids are exact by construction: a chunk lists precisely the facts whose lines it
contains. Embeddings inherit their chunk's sources. Everything for one document
is written in one transaction.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from pgmu.core.domain import Artifact, ArtifactType, Fact
from pgmu.db.connection import transaction
from pgmu.db.errors import InvalidInputError, InvalidStateError, OwnershipError
from pgmu.provenance.lineage import register_artifact
from pgmu.retrieval.embeddings import Embedder, pack_vector
from pgmu.storage.repositories import get_fact

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IngestedDocument:
    document_id: str
    chunk_ids: tuple[str, ...]
    embedding_ids: tuple[str, ...]


def fact_line(fact: Fact) -> str:
    return f"{fact.question} Answer: {fact.value}."


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def ingest_document(
    conn: sqlite3.Connection,
    user_id: str,
    fact_ids: Sequence[str],
    embedder: Embedder,
    facts_per_chunk: int = 2,
) -> IngestedDocument:
    """Create one document from the facts, split it into chunks and embed each chunk.

    Raises:
        InvalidInputError: for an empty or repeated fact list or a bad chunk size.
        OwnershipError: if a fact is missing or belongs to another user.
        InvalidStateError: if a fact is not active.
    """
    if not fact_ids or len(set(fact_ids)) != len(fact_ids):
        raise InvalidInputError("fact_ids must be a non-empty list without repeats")
    if facts_per_chunk < 1:
        raise InvalidInputError("facts_per_chunk must be at least 1")

    with transaction(conn):
        facts: list[Fact] = []
        for fact_id in fact_ids:
            fact = get_fact(conn, user_id, fact_id)
            if fact is None:
                raise OwnershipError("source fact not found for this user")
            if fact.status.value != "active":
                raise InvalidStateError("source fact is not active")
            facts.append(fact)

        groups = [facts[i : i + facts_per_chunk] for i in range(0, len(facts), facts_per_chunk)]
        chunk_texts = ["\n".join(fact_line(f) for f in group) for group in groups]
        vectors = embedder.embed(chunk_texts)

        document_id = new_id("doc")
        _add_text_artifact(conn, document_id, user_id, ArtifactType.DOCUMENT, facts, "\n".join(chunk_texts))
        chunk_ids: list[str] = []
        embedding_ids: list[str] = []
        for group, text, vector in zip(groups, chunk_texts, vectors, strict=True):
            chunk_id = new_id("chk")
            _add_text_artifact(conn, chunk_id, user_id, ArtifactType.CHUNK, group, text)
            embedding_id = new_id("emb")
            register_artifact(conn, _artifact(embedding_id, user_id, ArtifactType.EMBEDDING, group, "sqlite:embeddings"))
            conn.execute(
                "INSERT INTO embeddings (artifact_id, user_id, chunk_artifact_id, model_name, dim, vector) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (embedding_id, user_id, chunk_id, embedder.model_name, len(vector), pack_vector(vector)),
            )
            chunk_ids.append(chunk_id)
            embedding_ids.append(embedding_id)

    logger.info("document_ingested", extra={"user_id": user_id, "artifact_id": document_id, "chunk_count": len(chunk_ids)})
    return IngestedDocument(document_id, tuple(chunk_ids), tuple(embedding_ids))


def _artifact(artifact_id: str, user_id: str, kind: ArtifactType, facts: Sequence[Fact], ref: str) -> Artifact:
    return Artifact(
        artifact_id=artifact_id,
        user_id=user_id,
        artifact_type=kind,
        payload_ref=ref,
        source_fact_ids=tuple(f.fact_id for f in facts),
        created_at=datetime.now(UTC),
    )


def _add_text_artifact(
    conn: sqlite3.Connection, artifact_id: str, user_id: str, kind: ArtifactType, facts: Sequence[Fact], text: str
) -> None:
    register_artifact(conn, _artifact(artifact_id, user_id, kind, facts, "sqlite:artifact_payloads"))
    conn.execute(
        "INSERT INTO artifact_payloads (artifact_id, user_id, content) VALUES (?, ?, ?)", (artifact_id, user_id, text)
    )
