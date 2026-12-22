"""Persist a generated dataset and record how it was generated."""

from __future__ import annotations

import logging
import sqlite3

from pgmu.db.connection import transaction
from pgmu.db.errors import DuplicateIdError
from pgmu.generation.synthetic import DatasetRun, SyntheticDataset, build_run_record
from pgmu.storage.repositories import add_fact, add_user

logger = logging.getLogger(__name__)


def store_dataset(conn: sqlite3.Connection, dataset: SyntheticDataset) -> DatasetRun:
    """Insert all users, facts and the run record in a single transaction.

    Either everything is stored or nothing is.

    Raises:
        DuplicateIdError: if this exact run (same seed, version and config) was already stored,
            or if any identifier already exists.
    """
    run = build_run_record(dataset)
    with transaction(conn):
        if conn.execute("SELECT 1 FROM dataset_runs WHERE run_id = ?", (run.run_id,)).fetchone() is not None:
            raise DuplicateIdError(f"dataset run {run.run_id} was already stored")
        for user in dataset.users:
            add_user(conn, user)
        for fact in dataset.facts:
            add_fact(conn, fact)
        conn.execute(
            "INSERT INTO dataset_runs (run_id, seed, generator_version, config_json, user_count, fact_count) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (run.run_id, run.seed, run.generator_version, run.config_json, run.user_count, run.fact_count),
        )
    logger.info(
        "dataset_stored",
        extra={"run_id": run.run_id, "seed": run.seed, "user_count": run.user_count, "fact_count": run.fact_count},
    )
    return run
