"""User-scoped response cache.

Every entry records the facts it depends on, so a later deletion can find it.
Keys are HMAC-SHA-256 (random per-database key) over the user id, the query and
the retrieval/version fields. The HMAC avoids storing a plain hash of query
text; it gives no protection against someone who can read the whole database.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import sqlite3
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from pgmu.db.connection import transaction
from pgmu.db.errors import DuplicateValueError, InvalidInputError, InvalidStateError, OwnershipError
from pgmu.retrieval.embeddings import Embedder
from pgmu.retrieval.search import RETRIEVAL_VERSION, retrieve

logger = logging.getLogger(__name__)
CACHE_FORMAT_VERSION = "1"
RESPONDER_ID = "extractive-top-chunk-v1"  # returns retrieved text; no language model is involved


@dataclass(frozen=True)
class CacheContext:
    """Configuration and version fields that are part of every cache key."""

    embedding_model: str
    top_k: int
    responder: str = RESPONDER_ID
    retrieval_version: str = RETRIEVAL_VERSION
    cache_format_version: str = CACHE_FORMAT_VERSION


@dataclass(frozen=True)
class CacheHit:
    cache_id: str
    source_fact_ids: tuple[str, ...]
    response: str = field(repr=False)  # sensitive


@dataclass(frozen=True)
class Answer:
    from_cache: bool
    cache_id: str
    source_fact_ids: tuple[str, ...]
    response: str = field(repr=False)


def make_cache_key(conn: sqlite3.Connection, user_id: str, query: str, context: CacheContext) -> str:
    message = json.dumps([user_id, " ".join(query.split()), asdict(context)], sort_keys=True)
    return hmac.new(_secret(conn), message.encode("utf-8"), hashlib.sha256).hexdigest()


def _secret(conn: sqlite3.Connection) -> bytes:
    row = conn.execute("SELECT secret FROM cache_key_secret WHERE id = 1").fetchone()
    if row is None:
        conn.execute("INSERT OR IGNORE INTO cache_key_secret (id, secret) VALUES (1, ?)", (secrets.token_bytes(32),))
        row = conn.execute("SELECT secret FROM cache_key_secret WHERE id = 1").fetchone()
    return row[0]


def store_response(
    conn: sqlite3.Connection,
    user_id: str,
    query: str,
    context: CacheContext,
    response: str,
    source_fact_ids: Sequence[str],
) -> str:
    """Cache a response together with the facts it depends on; return the cache id.

    Raises:
        InvalidInputError: if no source is given, or the response contains the
            value of a fact that is not declared as a source.
        OwnershipError: if a source is missing or belongs to another user.
        InvalidStateError: if a source is not active.
        DuplicateValueError: if this user already has an entry for the key.
    """
    sources = sorted(set(source_fact_ids))
    if not sources:
        raise InvalidInputError("a cache entry needs at least one source fact")

    with transaction(conn):
        for fact_id in sources:
            row = conn.execute("SELECT status FROM facts WHERE user_id = ? AND fact_id = ?", (user_id, fact_id)).fetchone()
            if row is None:
                raise OwnershipError("source fact not found for this user")
            if row[0] != "active":
                raise InvalidStateError("source fact is not active")
        # Exact-match guard against under-declared dependencies (any user's values).
        for row in conn.execute("SELECT fact_id FROM facts WHERE instr(?, value) > 0", (response,)):
            if row[0] not in sources:
                raise InvalidInputError("response contains a fact value that is not declared as a source")

        key = make_cache_key(conn, user_id, query, context)
        if conn.execute("SELECT 1 FROM cache_entries WHERE user_id = ? AND cache_key = ?", (user_id, key)).fetchone():
            raise DuplicateValueError("a cache entry for this key already exists")
        cache_id = f"cch_{secrets.token_hex(8)}"
        conn.execute(
            "INSERT INTO cache_entries (cache_id, user_id, cache_key, response_payload, created_at) VALUES (?, ?, ?, ?, ?)",
            (cache_id, user_id, key, response, datetime.now(UTC).isoformat()),
        )
        conn.executemany(
            "INSERT INTO cache_sources (cache_id, source_fact_id, user_id) VALUES (?, ?, ?)",
            [(cache_id, fact_id, user_id) for fact_id in sources],
        )
    logger.info("cache_stored", extra={"user_id": user_id, "cache_id": cache_id, "source_count": len(sources)})
    return cache_id


def lookup_response(conn: sqlite3.Connection, user_id: str, query: str, context: CacheContext) -> CacheHit | None:
    """Return this user's active entry whose sources are all still active, else None."""
    row = conn.execute(
        "SELECT cache_id, response_payload FROM cache_entries c "
        "WHERE c.user_id = ? AND c.cache_key = ? AND c.status = 'active' "
        "AND EXISTS (SELECT 1 FROM cache_sources s WHERE s.cache_id = c.cache_id AND s.user_id = c.user_id) "
        "AND NOT EXISTS (SELECT 1 FROM cache_sources s JOIN facts f ON f.fact_id = s.source_fact_id "
        "AND f.user_id = s.user_id WHERE s.cache_id = c.cache_id AND f.status <> 'active')",
        (user_id, make_cache_key(conn, user_id, query, context)),
    ).fetchone()
    if row is None:
        return None
    sources = tuple(
        r[0]
        for r in conn.execute(
            "SELECT source_fact_id FROM cache_sources WHERE user_id = ? AND cache_id = ? ORDER BY 1",
            (user_id, row["cache_id"]),
        )
    )
    return CacheHit(row["cache_id"], sources, row["response_payload"])


def answer_query(
    conn: sqlite3.Connection, user_id: str, query: str, embedder: Embedder, top_k: int = 3
) -> Answer | None:
    """Serve from this user's cache, else retrieve, cache the top chunk and return it."""
    context = CacheContext(embedding_model=embedder.model_name, top_k=top_k)
    hit = lookup_response(conn, user_id, query, context)
    if hit is not None:
        return Answer(True, hit.cache_id, hit.source_fact_ids, hit.response)
    hits = retrieve(conn, user_id, query, embedder, top_k)
    if not hits:
        return None
    best = hits[0]
    cache_id = store_response(conn, user_id, query, context, best.text, best.source_fact_ids)
    return Answer(False, cache_id, best.source_fact_ids, best.text)
