"""Users and facts repositories.

All SQL is parameterized; no statement is built from caller-supplied strings.
Reads that return fact data require a ``user_id`` and filter on it, so another
user's records cannot be returned by construction. A fact that exists but
belongs to someone else is reported exactly like a missing one.
"""

from __future__ import annotations

import logging
import sqlite3

from pgmu.core.domain import Fact, User
from pgmu.db.connection import transaction
from pgmu.db.errors import DuplicateIdError, DuplicateValueError, InvalidStateError, NotFoundError, RepositoryError

logger = logging.getLogger(__name__)


def _user_from_row(row: sqlite3.Row) -> User:
    return User(user_id=row["user_id"], created_at=row["created_at"], status=row["status"])


def _fact_from_row(row: sqlite3.Row) -> Fact:
    return Fact(
        fact_id=row["fact_id"],
        user_id=row["user_id"],
        question=row["question"],
        value=row["value"],
        category=row["category"],
        exposure_count=row["exposure_count"],
        created_at=row["created_at"],
        status=row["status"],
    )


def add_user(conn: sqlite3.Connection, user: User) -> None:
    """Insert a user.

    Raises:
        DuplicateIdError: if the user id already exists.
    """
    with transaction(conn):
        if conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user.user_id,)).fetchone() is not None:
            raise DuplicateIdError(f"user {user.user_id} already exists")
        try:
            conn.execute(
                "INSERT INTO users (user_id, created_at, status) VALUES (?, ?, ?)",
                (user.user_id, user.created_at.isoformat(), user.status.value),
            )
        except sqlite3.IntegrityError as exc:
            raise RepositoryError(f"user insert rejected by a database constraint ({type(exc).__name__})") from None
    logger.info("user_added", extra={"user_id": user.user_id})


def get_user(conn: sqlite3.Connection, user_id: str) -> User | None:
    row = conn.execute("SELECT user_id, created_at, status FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return _user_from_row(row) if row is not None else None


def count_users(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def add_fact(conn: sqlite3.Connection, fact: Fact) -> None:
    """Insert a fact for an existing user.

    Raises:
        NotFoundError: if the owning user does not exist.
        DuplicateIdError: if the fact id already exists.
        DuplicateValueError: if another fact already has the same value
            (synthetic canary values must be unique).
    """
    with transaction(conn):
        owner = conn.execute("SELECT status FROM users WHERE user_id = ?", (fact.user_id,)).fetchone()
        if owner is None:
            raise NotFoundError(f"user {fact.user_id} not found")
        if owner[0] != "active":
            raise InvalidStateError("user is not active")
        if conn.execute("SELECT 1 FROM facts WHERE fact_id = ?", (fact.fact_id,)).fetchone() is not None:
            raise DuplicateIdError(f"fact {fact.fact_id} already exists")
        if conn.execute("SELECT 1 FROM facts WHERE value = ?", (fact.value,)).fetchone() is not None:
            raise DuplicateValueError("a fact with the same value already exists")
        try:
            conn.execute(
                "INSERT INTO facts (fact_id, user_id, question, value, category, exposure_count, created_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    fact.fact_id,
                    fact.user_id,
                    fact.question,
                    fact.value,
                    fact.category,
                    fact.exposure_count,
                    fact.created_at.isoformat(),
                    fact.status.value,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise RepositoryError(f"fact insert rejected by a database constraint ({type(exc).__name__})") from None
    logger.info("fact_added", extra={"fact_id": fact.fact_id, "user_id": fact.user_id})


def get_fact(conn: sqlite3.Connection, user_id: str, fact_id: str) -> Fact | None:
    """Return the fact only if it belongs to ``user_id``; otherwise None."""
    row = conn.execute(
        "SELECT fact_id, user_id, question, value, category, exposure_count, created_at, status "
        "FROM facts WHERE user_id = ? AND fact_id = ?",
        (user_id, fact_id),
    ).fetchone()
    return _fact_from_row(row) if row is not None else None


def list_facts(conn: sqlite3.Connection, user_id: str) -> list[Fact]:
    """All facts of one user, in creation order."""
    rows = conn.execute(
        "SELECT fact_id, user_id, question, value, category, exposure_count, created_at, status "
        "FROM facts WHERE user_id = ? ORDER BY created_at, fact_id",
        (user_id,),
    ).fetchall()
    return [_fact_from_row(row) for row in rows]


def count_facts(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0])
