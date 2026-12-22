"""Constraints enforced by the schema itself, exercised with raw parameterized SQL.

These bypass the repository layer on purpose: they prove the database, not only
the Python code, rejects invalid data.
"""

from __future__ import annotations

import sqlite3

import pytest

NOW = "2026-01-02T00:00:00+00:00"
U1, U2 = "user_00000001", "user_00000002"
F1, F2 = "fact_00000001", "fact_00000002"
A1, A2 = "artf_00000001", "artf_00000002"


def _user(conn: sqlite3.Connection, user_id: str) -> None:
    conn.execute("INSERT INTO users (user_id, created_at) VALUES (?, ?)", (user_id, NOW))


def _fact(conn: sqlite3.Connection, fact_id: str, user_id: str, value: str) -> None:
    conn.execute(
        "INSERT INTO facts (fact_id, user_id, question, value, category, created_at) VALUES (?, ?, 'q', ?, 'c', ?)",
        (fact_id, user_id, value, NOW),
    )


def _artifact(conn: sqlite3.Connection, artifact_id: str, user_id: str, kind: str = "chunk") -> None:
    conn.execute(
        "INSERT INTO artifacts (artifact_id, user_id, artifact_type, payload_ref, created_at) VALUES (?, ?, ?, 'ref', ?)",
        (artifact_id, user_id, kind, NOW),
    )


@pytest.fixture
def two_users(db: sqlite3.Connection) -> sqlite3.Connection:
    _user(db, U1)
    _user(db, U2)
    _fact(db, F1, U1, "VALUE-ONE")
    _fact(db, F2, U2, "VALUE-TWO")
    return db


def test_fact_with_unknown_user_is_rejected(db: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        _fact(db, F1, "user_missing1", "VALUE-ONE")


def test_artifact_with_unknown_user_is_rejected(db: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        _artifact(db, A1, "user_missing1")


def test_source_with_unknown_fact_is_rejected(two_users: sqlite3.Connection) -> None:
    _artifact(two_users, A1, U1)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        two_users.execute("INSERT INTO artifact_sources VALUES (?, 'fact_missing1', ?)", (A1, U1))


def test_source_fact_of_another_user_is_rejected_by_the_database(two_users: sqlite3.Connection) -> None:
    _artifact(two_users, A1, U1)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        two_users.execute("INSERT INTO artifact_sources VALUES (?, ?, ?)", (A1, F2, U1))  # F2 belongs to U2


def test_duplicate_primary_keys_and_values_are_rejected(two_users: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _user(two_users, U1)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _fact(two_users, F1, U1, "OTHER-VALUE")
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _fact(two_users, "fact_00000003", U1, "VALUE-ONE")  # canary values are globally unique


def test_no_cascade_referenced_rows_cannot_be_deleted(two_users: sqlite3.Connection) -> None:
    """Provenance evidence must not vanish as a side effect of deleting a fact or user."""
    _artifact(two_users, A1, U1)
    two_users.execute("INSERT INTO artifact_sources VALUES (?, ?, ?)", (A1, F1, U1))
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        two_users.execute("DELETE FROM facts WHERE fact_id = ?", (F1,))
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        two_users.execute("DELETE FROM artifacts WHERE artifact_id = ?", (A1,))
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        two_users.execute("DELETE FROM users WHERE user_id = ?", (U1,))
    assert two_users.execute("SELECT COUNT(*) FROM artifact_sources").fetchone()[0] == 1


def test_value_checks(two_users: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        two_users.execute("UPDATE facts SET exposure_count = 0 WHERE fact_id = ?", (F1,))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        two_users.execute("UPDATE facts SET status = 'gone' WHERE fact_id = ?", (F1,))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _artifact(two_users, A1, U1, kind="cache_entry")  # caches have their own table


def test_strict_tables_reject_wrong_types(two_users: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        two_users.execute("UPDATE facts SET exposure_count = 'many' WHERE fact_id = ?", (F1,))


def test_embedding_must_be_an_embedding_artifact_pointing_at_a_chunk_of_the_same_user(
    two_users: sqlite3.Connection,
) -> None:
    _artifact(two_users, A1, U1, "chunk")
    _artifact(two_users, A2, U1, "embedding")
    sql = (
        "INSERT INTO embeddings (artifact_id, user_id, chunk_artifact_id, model_name, dim, vector) "
        "VALUES (?, ?, ?, 'm', 2, x'0000')"
    )
    two_users.execute(sql, (A2, U1, A1))  # valid: embedding artifact -> chunk, same user
    two_users.execute("DELETE FROM embeddings")
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        two_users.execute(sql, (A1, U1, A1))  # artifact A1 is a chunk, not an embedding
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        two_users.execute(sql, (A2, U1, A2))  # target A2 is an embedding, not a chunk
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        two_users.execute(sql, (A2, U2, A1))  # user does not own the artifacts


def test_cache_sources_enforce_same_user_ownership(two_users: sqlite3.Connection) -> None:
    two_users.execute(
        "INSERT INTO cache_entries (cache_id, user_id, cache_key, response_payload, created_at) "
        "VALUES ('cache_00001', ?, 'k', 'p', ?)",
        (U1, NOW),
    )
    two_users.execute("INSERT INTO cache_sources VALUES ('cache_00001', ?, ?)", (F1, U1))
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        two_users.execute("INSERT INTO cache_sources VALUES ('cache_00001', ?, ?)", (F2, U1))


def test_adapter_training_sources_enforce_same_user_ownership(two_users: sqlite3.Connection) -> None:
    two_users.execute(
        "INSERT INTO adapter_builds (adapter_id, user_id, model_id, path, status, build_version, created_at) "
        "VALUES ('adapt_00001', ?, 'org/model', 'p', 'building', 1, ?)",
        (U1, NOW),
    )
    two_users.execute("INSERT INTO adapter_training_sources VALUES ('adapt_00001', ?, ?)", (F1, U1))
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        two_users.execute("INSERT INTO adapter_training_sources VALUES ('adapt_00001', ?, ?)", (F2, U1))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):  # one build_version per user
        two_users.execute(
            "INSERT INTO adapter_builds (adapter_id, user_id, model_id, path, status, build_version, created_at) "
            "VALUES ('adapt_00002', ?, 'org/model', 'p', 'building', 1, ?)",
            (U1, NOW),
        )


def test_deletion_request_rules(db: sqlite3.Connection) -> None:
    sql = "INSERT INTO deletion_requests (request_id, user_id, scope, fact_id, status, created_at, completed_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
    db.execute(sql, ("delr_0000001", U1, "fact", F1, "pending", NOW, None))
    db.execute(sql, ("delr_0000002", U1, "user", None, "completed", NOW, NOW))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):  # fact scope needs a fact id
        db.execute(sql, ("delr_0000003", U1, "fact", None, "pending", NOW, None))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):  # user scope forbids one
        db.execute(sql, ("delr_0000004", U1, "user", F1, "pending", NOW, None))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):  # terminal status needs completion time
        db.execute(sql, ("delr_0000005", U1, "user", None, "partial_failure", NOW, None))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):  # pending cannot have completion time
        db.execute(sql, ("delr_0000006", U1, "user", None, "pending", NOW, NOW))


def test_deletion_evidence_has_no_foreign_keys_to_deletable_rows(db: sqlite3.Connection) -> None:
    """Requests, manifest rows and audit events must outlive the user/fact/artifact rows they name."""
    db.execute(
        "INSERT INTO deletion_requests (request_id, user_id, scope, status, created_at) "
        "VALUES ('delr_0000001', 'user_neverexist', 'user', 'pending', ?)",
        (NOW,),
    )
    db.execute(
        "INSERT INTO deletion_manifest (request_id, artifact_id, artifact_type, action) "
        "VALUES ('delr_0000001', 'artf_neverexist', 'chunk', 'delete')"
    )
    db.execute("INSERT INTO audit_events (request_id, event_type, status, timestamp) VALUES ('delr_0000001', 'created', 'ok', ?)", (NOW,))
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):  # but the request itself must exist
        db.execute(
            "INSERT INTO deletion_manifest (request_id, artifact_id, artifact_type, action) "
            "VALUES ('delr_unknown1', 'artf_neverexist', 'chunk', 'delete')"
        )


def test_manifest_failure_requires_error_code(db: sqlite3.Connection) -> None:
    db.execute(
        "INSERT INTO deletion_requests (request_id, user_id, scope, status, created_at) "
        "VALUES ('delr_0000001', ?, 'user', 'pending', ?)",
        (U1, NOW),
    )
    sql = "INSERT INTO deletion_manifest (request_id, artifact_id, artifact_type, action, status, error_code) VALUES ('delr_0000001', ?, 'chunk', 'delete', ?, ?)"
    db.execute(sql, ("artf_00000001", "failed", "file_locked"))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        db.execute(sql, ("artf_00000002", "failed", None))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        db.execute(sql, ("artf_00000003", "completed", "file_locked"))


def test_audit_events_are_append_only(db: sqlite3.Connection) -> None:
    db.execute("INSERT INTO audit_events (event_type, status, timestamp) VALUES ('created', 'ok', ?)", (NOW,))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE audit_events SET status = 'changed'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM audit_events")
    assert db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0] == 1
