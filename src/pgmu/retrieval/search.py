"""User-scoped brute-force cosine search over vectors stored in SQLite.

There is no separate index: every query reads the current rows, so nothing has
to be rebuilt or purged when rows are removed. The user filter and the status
filters are part of the SQL, so other users' rows are never loaded.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field

from pgmu.db.errors import InvalidInputError
from pgmu.retrieval.embeddings import Embedder, unpack_vector

logger = logging.getLogger(__name__)
RETRIEVAL_VERSION = "1"

_CANDIDATES = """
SELECT e.artifact_id AS embedding_id, e.chunk_artifact_id AS chunk_id, e.vector AS vector, p.content AS content
FROM embeddings e
JOIN artifacts ea ON ea.artifact_id = e.artifact_id AND ea.user_id = e.user_id AND ea.status = 'active'
JOIN artifacts ca ON ca.artifact_id = e.chunk_artifact_id AND ca.user_id = e.user_id AND ca.status = 'active'
JOIN artifact_payloads p ON p.artifact_id = ca.artifact_id AND p.user_id = e.user_id
WHERE e.user_id = ? AND e.model_name = ? AND e.dim = ? AND e.status = 'active'
  AND NOT EXISTS (
      SELECT 1 FROM artifact_sources s JOIN facts f ON f.fact_id = s.source_fact_id AND f.user_id = s.user_id
      WHERE s.artifact_id IN (ca.artifact_id, ea.artifact_id) AND f.status <> 'active')
"""


@dataclass(frozen=True)
class RetrievalHit:
    chunk_id: str
    embedding_id: str
    score: float
    source_fact_ids: tuple[str, ...]
    text: str = field(repr=False)  # sensitive


def retrieve(
    conn: sqlite3.Connection, user_id: str, query: str, embedder: Embedder, top_k: int = 3
) -> list[RetrievalHit]:
    """Best matching chunks of ``user_id`` only. Chunks with a score of 0 or less are dropped."""
    if not query.strip():
        raise InvalidInputError("query must not be empty")
    if top_k < 1:
        raise InvalidInputError("top_k must be at least 1")
    query_vector = embedder.embed([query])[0]
    rows = conn.execute(_CANDIDATES, (user_id, embedder.model_name, len(query_vector))).fetchall()

    scored = []
    for row in rows:
        score = sum(a * b for a, b in zip(query_vector, unpack_vector(row["vector"]), strict=True))
        if score > 0:
            scored.append((score, row))
    scored.sort(key=lambda item: (-item[0], item[1]["chunk_id"]))

    hits = []
    for score, row in scored[:top_k]:
        sources = tuple(
            r[0]
            for r in conn.execute(
                "SELECT source_fact_id FROM artifact_sources WHERE user_id = ? AND artifact_id = ? ORDER BY 1",
                (user_id, row["chunk_id"]),
            )
        )
        hits.append(RetrievalHit(row["chunk_id"], row["embedding_id"], score, sources, row["content"]))
    logger.info("retrieval_done", extra={"user_id": user_id, "candidate_count": len(rows), "hit_count": len(hits)})
    return hits
