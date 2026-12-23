from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pgmu.db.connection import IN_MEMORY, connect, transaction
from pgmu.db.errors import SchemaError
from pgmu.db.migrations import LATEST_VERSION, MIGRATIONS, Migration, current_version, migrate

EXPECTED_TABLES = {
    "users", "facts", "artifacts", "artifact_sources", "embeddings",
    "cache_entries", "cache_sources", "adapter_builds", "adapter_training_sources",
    "deletion_requests", "deletion_manifest", "audit_events", "dataset_runs", "schema_migrations",
}


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_every_connection_enforces_foreign_keys(tmp_path: Path) -> None:
    for target in (IN_MEMORY, tmp_path / "a.sqlite3", tmp_path / "a.sqlite3"):  # new connection each time
        conn = connect(target)
        try:
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        finally:
            conn.close()


def test_connect_creates_missing_parent_directory(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "dir" / "pgmu.sqlite3"
    connect(target).close()
    assert target.exists()


def test_migrate_creates_all_required_tables_and_records_versions() -> None:
    conn = connect(IN_MEMORY)
    assert current_version(conn) == 0
    assert migrate(conn) == [m.version for m in MIGRATIONS]
    assert current_version(conn) == LATEST_VERSION
    assert EXPECTED_TABLES <= _tables(conn)
    rows = conn.execute("SELECT version, name FROM schema_migrations ORDER BY version").fetchall()
    assert [(r[0], r[1]) for r in rows] == [(m.version, m.name) for m in MIGRATIONS]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_migrate_is_idempotent() -> None:
    conn = connect(IN_MEMORY)
    migrate(conn)
    assert migrate(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == len(MIGRATIONS)


def test_migrate_upgrades_a_database_that_is_one_version_behind() -> None:
    conn = connect(IN_MEMORY)
    assert migrate(conn, MIGRATIONS[:2]) == [1, 2]
    assert migrate(conn) == [3, 4, 5, 6]
    assert current_version(conn) == LATEST_VERSION


def test_modified_migration_is_detected() -> None:
    conn = connect(IN_MEMORY)
    migrate(conn)
    conn.execute("UPDATE schema_migrations SET checksum = 'tampered' WHERE version = 1")
    with pytest.raises(SchemaError, match="modified after it was applied"):
        migrate(conn)


def test_database_newer_than_code_is_rejected() -> None:
    conn = connect(IN_MEMORY)
    migrate(conn)
    conn.execute("INSERT INTO schema_migrations VALUES (?, 'future', 'x', 'now')", (LATEST_VERSION + 1,))
    with pytest.raises(SchemaError, match="newer than this code"):
        migrate(conn)


def test_gap_in_recorded_history_is_rejected() -> None:
    conn = connect(IN_MEMORY)
    migrate(conn)
    conn.execute("DELETE FROM schema_migrations WHERE version = 2")
    with pytest.raises(SchemaError, match="gaps"):
        migrate(conn)


def test_malformed_migration_list_is_rejected() -> None:
    conn = connect(IN_MEMORY)
    with pytest.raises(SchemaError, match="without gaps"):
        migrate(conn, (Migration(2, "second_only", ("CREATE TABLE t (x INTEGER) STRICT",)),))


def test_failed_migration_is_rolled_back_completely() -> None:
    conn = connect(IN_MEMORY)
    broken = (
        MIGRATIONS[0],
        Migration(2, "broken", ("CREATE TABLE half_done (x INTEGER) STRICT", "THIS IS NOT SQL")),
    )
    with pytest.raises(sqlite3.Error):
        migrate(conn, broken)
    assert current_version(conn) == 1
    assert "half_done" not in _tables(conn)


def test_transaction_commits_and_rolls_back() -> None:
    conn = connect(IN_MEMORY)
    conn.execute("CREATE TABLE t (x INTEGER) STRICT")
    with transaction(conn):
        conn.execute("INSERT INTO t VALUES (1)")
    with pytest.raises(RuntimeError):
        with transaction(conn):
            conn.execute("INSERT INTO t VALUES (2)")
            raise RuntimeError("boom")
    assert [r[0] for r in conn.execute("SELECT x FROM t")] == [1]
    assert not conn.in_transaction


def test_nested_transaction_failure_keeps_the_outer_work() -> None:
    conn = connect(IN_MEMORY)
    conn.execute("CREATE TABLE t (x INTEGER) STRICT")
    with transaction(conn):
        conn.execute("INSERT INTO t VALUES (1)")
        with pytest.raises(RuntimeError):
            with transaction(conn):
                conn.execute("INSERT INTO t VALUES (2)")
                raise RuntimeError("inner")
        conn.execute("INSERT INTO t VALUES (3)")
    assert [r[0] for r in conn.execute("SELECT x FROM t ORDER BY x")] == [1, 3]
