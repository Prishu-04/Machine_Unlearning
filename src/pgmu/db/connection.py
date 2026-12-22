"""SQLite connections with foreign keys enforced, and a small transaction helper."""

from __future__ import annotations

import itertools
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pgmu.db.errors import DatabaseError

# STRICT tables (used by the schema) need SQLite 3.37 or newer.
MIN_SQLITE_VERSION = (3, 37, 0)
IN_MEMORY = ":memory:"
_savepoint_ids = itertools.count(1)


def connect(path: str | Path) -> sqlite3.Connection:
    """Open a connection with foreign-key enforcement switched on and verified.

    Foreign keys are off by default in SQLite and must be enabled on every
    connection. The connection is in autocommit mode; use ``transaction()`` for
    multi-statement changes.
    """
    if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
        required = ".".join(str(part) for part in MIN_SQLITE_VERSION)
        raise DatabaseError(f"SQLite {sqlite3.sqlite_version} is older than the required {required}")

    target = str(path)
    if target != IN_MEMORY:
        Path(target).expanduser().parent.mkdir(parents=True, exist_ok=True)
    try:
        conn = sqlite3.connect(target, isolation_level=None)
    except sqlite3.Error as exc:
        raise DatabaseError(f"cannot open database: {type(exc).__name__}") from None

    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    enabled = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    if enabled != 1:
        conn.close()
        raise DatabaseError("this SQLite build cannot enforce foreign keys")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a block atomically. Commits on success and rolls back on any exception.

    If a transaction is already open, a savepoint is used so that the inner block
    can fail without discarding the outer one.
    """
    if conn.in_transaction:
        name = f"pgmu_sp_{next(_savepoint_ids)}"  # generated from a counter, never from input
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield conn
        except BaseException:
            conn.execute(f"ROLLBACK TO {name}")
            conn.execute(f"RELEASE {name}")
            raise
        else:
            conn.execute(f"RELEASE {name}")
    else:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")
