"""The deletion engine (specification sections 5.1, 7.2, 8.1).

Sequence for one request:

1. **Plan** (one transaction): check ownership, create the request, write the
   manifest, and mark targets ``pending_deletion`` so retrieval, cache lookup and
   new derivations stop using them.
2. **Delete** (one transaction): remove every target row, then check that no
   remaining text holds a deleted value. Any failure rolls the whole step back.
3. **Re-index** retained facts that shared a chunk with a deleted one (optional).
4. **Compact** the database file (``VACUUM``), then record the final status.

``user_id`` is treated as the authenticated caller; this prototype has no
authentication of its own. A fact that is missing and one owned by someone else
are rejected identically.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
from typing import Any

from pgmu.db.connection import transaction
from pgmu.db.errors import DatabaseError, InvalidStateError
from pgmu.deletion.records import audit, build_report, now, set_component
from pgmu.ingestion.documents import ingest_document
from pgmu.retrieval.embeddings import Embedder

logger = logging.getLogger(__name__)

_DATA_COMPONENTS = {
    "cache_entries": "cache_entry",
    "embeddings": "embedding",
    "chunks": "chunk",
    "documents": "document",
    "facts": "fact",
    "user_record": "user",
}


class DeletionRejected(Exception):
    """The target does not exist for this user. Nothing was changed."""


class _ResidualValueFound(Exception):
    pass


def delete_one_fact(
    conn: sqlite3.Connection, user_id: str, fact_id: str,
    embedder: Embedder | None = None, facts_per_chunk: int = 2,
) -> dict[str, Any]:
    """Delete one fact and every registered descendant. Safe to call again."""
    return _run(conn, user_id, "fact", fact_id, embedder, facts_per_chunk)


def delete_user(conn: sqlite3.Connection, user_id: str) -> dict[str, Any]:
    """Delete every registered record and artifact of one user. Safe to call again."""
    return _run(conn, user_id, "user", None, None, 2)


def _run(
    conn: sqlite3.Connection, user_id: str, scope: str, fact_id: str | None,
    embedder: Embedder | None, facts_per_chunk: int,
) -> dict[str, Any]:
    if conn.in_transaction:
        # The manifest must be committed before anything is removed.
        raise InvalidStateError("deletion cannot run inside an open transaction")
    conn.execute("PRAGMA secure_delete = ON")

    row = conn.execute(
        "SELECT request_id, status FROM deletion_requests WHERE user_id = ? AND scope = ? AND ifnull(fact_id, '') = ?",
        (user_id, scope, fact_id or ""),
    ).fetchone()
    if row is not None and row["status"] == "completed":
        request_id = row["request_id"]
        _reindex(conn, request_id, user_id, embedder, facts_per_chunk)
        return build_report(conn, request_id, already_completed=True)

    if row is None:
        request_id = _plan(conn, user_id, scope, fact_id)
    else:
        request_id = row["request_id"]
        with transaction(conn):
            conn.execute(
                "UPDATE deletion_requests SET status = 'in_progress', completed_at = NULL WHERE request_id = ?",
                (request_id,),
            )
            audit(conn, request_id, "retry_started", "in_progress")

    try:
        with transaction(conn):
            _delete_rows(conn, request_id, user_id, scope, fact_id)
    except (sqlite3.Error, DatabaseError, _ResidualValueFound) as exc:
        code = "residual_value_found" if isinstance(exc, _ResidualValueFound) else "database_error"
        _record_failure(conn, request_id, code)
        return build_report(conn, request_id)

    _reindex(conn, request_id, user_id, embedder, facts_per_chunk)
    try:
        _compact(conn)
        outcome, error = "completed", None
    except sqlite3.Error:
        outcome, error = "failed", "compaction_failed"
    with transaction(conn):
        set_component(conn, request_id, "storage_compaction", outcome, error)
        _finalize(conn, request_id)
    return build_report(conn, request_id)


def _closure(conn: sqlite3.Connection, user_id: str, scope: str, fact_id: str | None) -> list[tuple[str, str]]:
    """Every (id, type) that the request targets, from the current registrations."""
    items: set[tuple[str, str]] = set()
    if scope == "user":
        queries = (
            ("SELECT user_id, 'user' FROM users WHERE user_id = :u"),
            ("SELECT fact_id, 'fact' FROM facts WHERE user_id = :u"),
            ("SELECT artifact_id, artifact_type FROM artifacts WHERE user_id = :u"),
            ("SELECT cache_id, 'cache_entry' FROM cache_entries WHERE user_id = :u"),
            ("SELECT adapter_id, 'adapter' FROM adapter_builds WHERE user_id = :u AND status <> 'removed'"),
        )
    else:
        cited = "SELECT artifact_id FROM artifact_sources WHERE user_id = :u AND source_fact_id = :f"
        queries = (
            ("SELECT fact_id, 'fact' FROM facts WHERE user_id = :u AND fact_id = :f"),
            (f"SELECT artifact_id, artifact_type FROM artifacts WHERE user_id = :u AND artifact_id IN ({cited})"),
            # An embedding of an affected chunk goes too, even if its own lineage row is missing.
            (f"SELECT artifact_id, 'embedding' FROM embeddings WHERE user_id = :u AND chunk_artifact_id IN ({cited})"),
            ("SELECT cache_id, 'cache_entry' FROM cache_sources WHERE user_id = :u AND source_fact_id = :f"),
            ("SELECT adapter_id, 'adapter' FROM adapter_training_sources WHERE user_id = :u AND fact_id = :f"),
        )
    for query in queries:
        items.update((row[0], row[1]) for row in conn.execute(query, {"u": user_id, "f": fact_id}))
    return sorted(items)


def _write_manifest(conn: sqlite3.Connection, request_id: str, items: list[tuple[str, str]]) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO deletion_manifest (request_id, artifact_id, artifact_type, action) VALUES (?, ?, ?, ?)",
        [
            (request_id, item_id, kind, "unload_and_delete" if kind == "adapter" else "delete")
            for item_id, kind in items
        ],
    )


def _plan(conn: sqlite3.Connection, user_id: str, scope: str, fact_id: str | None) -> str:
    request_id = f"del_{secrets.token_hex(8)}"
    with transaction(conn):
        if scope == "fact":
            found = conn.execute("SELECT 1 FROM facts WHERE user_id = ? AND fact_id = ?", (user_id, fact_id)).fetchone()
        else:
            found = conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if found is None:
            # Caller-supplied ids are not stored: they could contain anything.
            audit(conn, None, "deletion_rejected", "rejected")
        else:
            conn.execute(
                "INSERT INTO deletion_requests (request_id, user_id, scope, fact_id, status, created_at) "
                "VALUES (?, ?, ?, ?, 'in_progress', ?)",
                (request_id, user_id, scope, fact_id, now()),
            )
            items = _closure(conn, user_id, scope, fact_id)
            _write_manifest(conn, request_id, items)
            if scope == "fact":
                conn.execute(
                    "INSERT INTO deletion_reindex (request_id, fact_id) "
                    "SELECT DISTINCT ?, other.source_fact_id FROM artifact_sources mine "
                    "JOIN artifacts a ON a.artifact_id = mine.artifact_id AND a.artifact_type = 'chunk' "
                    "JOIN artifact_sources other ON other.artifact_id = mine.artifact_id "
                    "WHERE mine.user_id = ? AND mine.source_fact_id = ? AND other.source_fact_id <> mine.source_fact_id",
                    (request_id, user_id, fact_id),
                )
                conn.execute(
                    "UPDATE facts SET status = 'pending_deletion' WHERE user_id = ? AND fact_id = ?", (user_id, fact_id)
                )
            else:
                conn.execute("UPDATE users SET status = 'pending_deletion' WHERE user_id = ?", (user_id,))
                conn.execute("UPDATE facts SET status = 'pending_deletion' WHERE user_id = ?", (user_id,))
            for component in (*_DATA_COMPONENTS, "residual_scan", "vector_index", "adapters", "storage_compaction"):
                set_component(conn, request_id, component, "pending")
            set_component(conn, request_id, "retained_reindex", "pending", required=False)
            audit(conn, request_id, "manifest_created", "in_progress", items=len(items))
    if found is None:
        logger.warning("deletion_rejected")
        raise DeletionRejected("target not found for this user")
    logger.info("deletion_planned", extra={"request_id": request_id, "scope": scope})
    return request_id


def _delete_rows(conn: sqlite3.Connection, request_id: str, user_id: str, scope: str, fact_id: str | None) -> None:
    items = _closure(conn, user_id, scope, fact_id)
    _write_manifest(conn, request_id, items)  # anything registered since planning
    values = [
        row[0]
        for row in conn.execute(
            "SELECT value FROM facts WHERE user_id = ? AND (? = 'user' OR fact_id = ?)", (user_id, scope, fact_id)
        )
    ]
    ids: dict[str, list[tuple[str, str]]] = {}
    for item_id, kind in items:
        ids.setdefault(kind, []).append((item_id, user_id))
    artifacts = [pair for kind in ("document", "chunk", "embedding") for pair in ids.get(kind, [])]

    conn.executemany("DELETE FROM cache_sources WHERE cache_id = ? AND user_id = ?", ids.get("cache_entry", []))
    conn.executemany("DELETE FROM cache_entries WHERE cache_id = ? AND user_id = ?", ids.get("cache_entry", []))
    conn.executemany("DELETE FROM embeddings WHERE artifact_id = ? AND user_id = ?", ids.get("embedding", []))
    for table in ("artifact_payloads", "artifact_sources", "artifacts"):
        conn.executemany(f"DELETE FROM {table} WHERE artifact_id = ? AND user_id = ?", artifacts)

    # Adapters cannot be removed or rebuilt yet: record that honestly instead of claiming success.
    adapter_pending = conn.execute(
        "SELECT COUNT(*) FROM deletion_manifest WHERE request_id = ? AND artifact_type = 'adapter'", (request_id,)
    ).fetchone()[0]
    if scope == "fact":
        conn.executemany(
            "UPDATE adapter_builds SET status = 'superseded' WHERE adapter_id = ? AND user_id = ?",
            ids.get("adapter", []),
        )
        conn.execute("DELETE FROM adapter_training_sources WHERE user_id = ? AND fact_id = ?", (user_id, fact_id))
        conn.execute("DELETE FROM facts WHERE user_id = ? AND fact_id = ?", (user_id, fact_id))
    else:
        conn.execute("DELETE FROM adapter_training_sources WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM facts WHERE user_id = ?", (user_id,))
        if not adapter_pending:  # adapter metadata still references the user row
            conn.execute("DELETE FROM users WHERE user_id = ?", (user_id,))

    _scan_residual(conn, values)

    conn.execute(
        "UPDATE deletion_manifest SET status = 'completed', error_code = NULL "
        "WHERE request_id = ? AND artifact_type NOT IN ('adapter')",
        (request_id,),
    )
    if adapter_pending:
        conn.execute(
            "UPDATE deletion_manifest SET status = 'failed', error_code = 'adapter_handling_not_implemented' "
            "WHERE request_id = ? AND artifact_type = 'adapter'",
            (request_id,),
        )
        set_component(conn, request_id, "adapters", "failed", "adapter_handling_not_implemented")
        if scope == "user":
            conn.execute(
                "UPDATE deletion_manifest SET status = 'skipped' WHERE request_id = ? AND artifact_type = 'user'",
                (request_id,),
            )
    else:
        set_component(conn, request_id, "adapters", "not_applicable")

    for component, kind in _DATA_COMPONENTS.items():
        statuses = {
            row[0]
            for row in conn.execute(
                "SELECT status FROM deletion_manifest WHERE request_id = ? AND artifact_type = ?", (request_id, kind)
            )
        }
        state = "skipped" if "skipped" in statuses else "completed" if statuses else "not_applicable"
        set_component(conn, request_id, component, state)
    set_component(conn, request_id, "residual_scan", "completed")
    set_component(conn, request_id, "vector_index", "not_applicable")  # no separate index exists
    audit(conn, request_id, "records_removed", "completed", items=len(items))


def _scan_residual(conn: sqlite3.Connection, values: list[str]) -> None:
    """Exact-match check that no remaining application text holds a deleted value."""
    for value in values:
        found = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM artifact_payloads WHERE instr(content, :v) > 0) "
            "OR EXISTS (SELECT 1 FROM cache_entries WHERE instr(response_payload, :v) > 0) "
            "OR EXISTS (SELECT 1 FROM artifacts WHERE instr(payload_ref, :v) > 0) "
            "OR EXISTS (SELECT 1 FROM facts WHERE instr(value, :v) > 0 OR instr(question, :v) > 0)",
            {"v": value},
        ).fetchone()[0]
        if found:
            raise _ResidualValueFound


def _reindex(
    conn: sqlite3.Connection, request_id: str, user_id: str, embedder: Embedder | None, facts_per_chunk: int
) -> None:
    """Build fresh chunks, from the fact records, for retained facts that lost a shared chunk."""
    pending = [
        row[0]
        for row in conn.execute(
            "SELECT r.fact_id FROM deletion_reindex r JOIN facts f ON f.fact_id = r.fact_id AND f.status = 'active' "
            "WHERE r.request_id = ? AND f.user_id = ? AND NOT EXISTS ("
            "  SELECT 1 FROM artifact_sources s JOIN artifacts a ON a.artifact_id = s.artifact_id "
            "  WHERE s.source_fact_id = r.fact_id AND a.artifact_type = 'chunk') ORDER BY r.fact_id",
            (request_id, user_id),
        )
    ]
    state, error = "not_applicable", None
    if pending and embedder is None:
        state = "skipped"
    elif pending:
        try:
            ingest_document(conn, user_id, pending, embedder, facts_per_chunk)
            state = "completed"
        except Exception as exc:  # optional step: record the failure, never its message
            logger.warning("reindex_failed", extra={"request_id": request_id, "error_type": type(exc).__name__})
            state, error = "failed", "reindex_failed"
    elif conn.execute(
        "SELECT 1 FROM deletion_components WHERE request_id = ? AND component = 'retained_reindex' "
        "AND status = 'completed'",
        (request_id,),
    ).fetchone():
        return
    with transaction(conn):
        set_component(conn, request_id, "retained_reindex", state, error, required=False)


def _compact(conn: sqlite3.Connection) -> None:
    conn.execute("VACUUM")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _finalize(conn: sqlite3.Connection, request_id: str) -> None:
    unfinished = conn.execute(
        "SELECT COUNT(*) FROM deletion_components WHERE request_id = ? AND required = 1 "
        "AND status NOT IN ('completed', 'not_applicable')",
        (request_id,),
    ).fetchone()[0]
    status = "partial_failure" if unfinished else "completed"
    conn.execute(
        "UPDATE deletion_requests SET status = ?, completed_at = ? WHERE request_id = ?", (status, now(), request_id)
    )
    audit(conn, request_id, "request_finished", status, unfinished=unfinished)
    logger.info("deletion_finished", extra={"request_id": request_id, "status": status})


def _record_failure(conn: sqlite3.Connection, request_id: str, code: str) -> None:
    """The delete step rolled back: nothing was removed, targets stay hidden."""
    with transaction(conn):
        conn.execute(
            "UPDATE deletion_manifest SET status = 'failed', error_code = ? WHERE request_id = ?", (code, request_id)
        )
        for component in (*_DATA_COMPONENTS, "residual_scan", "vector_index", "adapters"):
            set_component(conn, request_id, component, "failed", code)
        set_component(conn, request_id, "storage_compaction", "skipped")
        set_component(conn, request_id, "retained_reindex", "skipped", required=False)
        conn.execute(
            "UPDATE deletion_requests SET status = 'failed', completed_at = ? WHERE request_id = ?", (now(), request_id)
        )
        audit(conn, request_id, "request_finished", "failed", error_code=code)
    logger.warning("deletion_failed", extra={"request_id": request_id, "error_code": code})
