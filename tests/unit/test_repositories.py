from __future__ import annotations

import io
import logging
import sqlite3
from datetime import UTC, datetime

import pytest

from pgmu.core.domain import Fact, User
from pgmu.core.safe_logging import configure_logging
from pgmu.db.errors import DuplicateIdError, DuplicateValueError, NotFoundError
from pgmu.generation.synthetic import SyntheticDataset
from pgmu.storage.dataset import store_dataset
from pgmu.storage.repositories import add_fact, add_user, count_facts, count_users, get_fact, get_user, list_facts

NOW = datetime(2026, 1, 2, tzinfo=UTC)


def make_user(user_id: str) -> User:
    return User(user_id=user_id, created_at=NOW)


def make_fact(fact_id: str, user_id: str, value: str, question: str = "What is the synthetic code?") -> Fact:
    return Fact(fact_id=fact_id, user_id=user_id, question=question, value=value, category="project_code", created_at=NOW)


def test_create_users_and_facts(db: sqlite3.Connection) -> None:
    add_user(db, make_user("user_00000001"))
    add_user(db, make_user("user_00000002"))
    add_fact(db, make_fact("fact_00000001", "user_00000001", "CNRY-AAA-1"))
    add_fact(db, make_fact("fact_00000002", "user_00000001", "CNRY-AAA-2"))
    add_fact(db, make_fact("fact_00000003", "user_00000002", "CNRY-AAA-3"))
    assert count_users(db) == 2
    assert count_facts(db) == 3
    assert get_user(db, "user_00000001") == make_user("user_00000001")
    assert get_user(db, "user_missing1") is None
    fact = get_fact(db, "user_00000001", "fact_00000001")
    assert fact is not None and fact.value == "CNRY-AAA-1"


def test_exposure_count_and_status_round_trip(db: sqlite3.Connection) -> None:
    add_user(db, make_user("user_00000001"))
    fact = make_fact("fact_00000001", "user_00000001", "CNRY-AAA-1").model_copy(update={"exposure_count": 5})
    add_fact(db, fact)
    stored = get_fact(db, "user_00000001", "fact_00000001")
    assert stored == fact
    assert stored.exposure_count == 5


def test_duplicate_user_id_is_rejected(db: sqlite3.Connection) -> None:
    add_user(db, make_user("user_00000001"))
    with pytest.raises(DuplicateIdError):
        add_user(db, make_user("user_00000001"))
    assert count_users(db) == 1


def test_duplicate_fact_id_and_duplicate_value_are_rejected(db: sqlite3.Connection) -> None:
    add_user(db, make_user("user_00000001"))
    add_user(db, make_user("user_00000002"))
    add_fact(db, make_fact("fact_00000001", "user_00000001", "CNRY-AAA-1"))
    with pytest.raises(DuplicateIdError):
        add_fact(db, make_fact("fact_00000001", "user_00000002", "CNRY-AAA-9"))  # same id, other user
    with pytest.raises(DuplicateValueError) as excinfo:
        add_fact(db, make_fact("fact_00000009", "user_00000002", "CNRY-AAA-1"))  # same value, other user
    assert "CNRY-AAA-1" not in str(excinfo.value)
    assert count_facts(db) == 1


def test_fact_for_unknown_user_is_rejected(db: sqlite3.Connection) -> None:
    with pytest.raises(NotFoundError):
        add_fact(db, make_fact("fact_00000001", "user_missing1", "CNRY-AAA-1"))
    assert count_facts(db) == 0


def test_user_scoped_queries_never_return_other_users_facts(loaded_db: sqlite3.Connection, dataset: SyntheticDataset) -> None:
    owner, other = dataset.users[0], dataset.users[1]
    owner_fact_ids = {f.fact_id for f in dataset.facts if f.user_id == owner.user_id}
    other_fact = next(f for f in dataset.facts if f.user_id == other.user_id)

    listed = list_facts(loaded_db, owner.user_id)
    assert {f.fact_id for f in listed} == owner_fact_ids
    assert all(f.user_id == owner.user_id for f in listed)
    assert get_fact(loaded_db, owner.user_id, other_fact.fact_id) is None  # exists, but not theirs
    assert get_fact(loaded_db, owner.user_id, "fact_missing01") is None  # looks identical to a missing fact
    assert list_facts(loaded_db, "user_missing1") == []


def test_store_dataset_persists_everything_and_records_the_run(loaded_db: sqlite3.Connection, dataset: SyntheticDataset) -> None:
    assert count_users(loaded_db) == len(dataset.users)
    assert count_facts(loaded_db) == len(dataset.facts)
    row = loaded_db.execute("SELECT seed, user_count, fact_count FROM dataset_runs").fetchone()
    assert (row[0], row[1], row[2]) == (dataset.seed, len(dataset.users), len(dataset.facts))
    for fact in dataset.facts:
        assert get_fact(loaded_db, fact.user_id, fact.fact_id) == fact


def test_store_dataset_twice_is_rejected_and_changes_nothing(loaded_db: sqlite3.Connection, dataset: SyntheticDataset) -> None:
    with pytest.raises(DuplicateIdError):
        store_dataset(loaded_db, dataset)
    assert count_users(loaded_db) == len(dataset.users)
    assert loaded_db.execute("SELECT COUNT(*) FROM dataset_runs").fetchone()[0] == 1


def test_failed_store_rolls_back_all_rows(db: sqlite3.Connection, dataset: SyntheticDataset) -> None:
    clash = dataset.facts[-1].model_copy(update={"value": dataset.facts[0].value})  # duplicate value, last row
    broken = SyntheticDataset(
        seed=dataset.seed, generator_version=dataset.generator_version, config=dataset.config,
        users=dataset.users, facts=(*dataset.facts[:-1], clash),
    )
    with pytest.raises(DuplicateValueError):
        store_dataset(db, broken)
    assert count_users(db) == 0 and count_facts(db) == 0
    assert db.execute("SELECT COUNT(*) FROM dataset_runs").fetchone()[0] == 0


def test_repository_logs_contain_ids_but_never_values_or_questions(db: sqlite3.Connection, dataset: SyntheticDataset) -> None:
    buffer = io.StringIO()
    configure_logging("DEBUG", "json", buffer)
    store_dataset(db, dataset)
    output = buffer.getvalue()
    assert "fact_added" in output and "dataset_stored" in output
    for fact in dataset.facts:
        assert fact.value not in output
        assert fact.question not in output
    assert logging.getLogger("pgmu").propagate is False


def test_sql_injection_attempts_are_treated_as_data(db: sqlite3.Connection) -> None:
    add_user(db, make_user("user_00000001"))
    hostile = "x'); DROP TABLE facts; --"
    add_fact(db, make_fact("fact_00000001", "user_00000001", hostile, question=hostile))
    assert get_fact(db, "user_00000001", "fact_00000001").value == hostile
    assert get_fact(db, hostile, "fact_00000001") is None
    assert count_facts(db) == 1
