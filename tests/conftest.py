from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pgmu.core.config import GeneratorConfig
from pgmu.core.domain import Artifact, ArtifactType
from pgmu.core.safe_logging import LOGGER_NAME, install_default_handler
from pgmu.db.connection import connect
from pgmu.db.migrations import migrate
from pgmu.generation.synthetic import SyntheticDataset, generate_dataset
from pgmu.storage.dataset import store_dataset

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = REPO_ROOT / "configs" / "default.yaml"
SAMPLE_SEED = 12345
ARTIFACT_TIME = datetime(2026, 1, 2, tzinfo=UTC)


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def default_config() -> Path:
    return DEFAULT_CONFIG


@pytest.fixture
def write_config(tmp_path: Path) -> Callable[[str], Path]:
    def _write(text: str) -> Path:
        path = tmp_path / "config.yaml"
        path.write_text(text, encoding="utf-8")
        return path

    return _write


@pytest.fixture(autouse=True)
def _restore_pgmu_logger() -> Iterator[None]:
    """configure_logging() mutates a global logger; put the safe default back after each test."""
    yield
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    install_default_handler()


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """A migrated, empty database in a temporary file (foreign keys enforced)."""
    conn = connect(tmp_path / "test.sqlite3")
    migrate(conn)
    yield conn
    conn.close()


@pytest.fixture
def small_config() -> GeneratorConfig:
    return GeneratorConfig(users=3, facts_per_user=6, exposure_counts=(1, 3, 5))


@pytest.fixture
def dataset(small_config: GeneratorConfig) -> SyntheticDataset:
    """Three deterministic synthetic users with six facts each."""
    return generate_dataset(small_config, seed=SAMPLE_SEED)


@pytest.fixture
def loaded_db(db: sqlite3.Connection, dataset: SyntheticDataset) -> sqlite3.Connection:
    store_dataset(db, dataset)
    return db


@pytest.fixture
def make_artifact() -> Callable[..., Artifact]:
    def _make(
        artifact_id: str,
        user_id: str,
        source_fact_ids: tuple[str, ...],
        artifact_type: ArtifactType = ArtifactType.DOCUMENT,
        payload_ref: str = "synthetic-ref",
    ) -> Artifact:
        return Artifact(
            artifact_id=artifact_id,
            user_id=user_id,
            artifact_type=artifact_type,
            payload_ref=payload_ref,
            source_fact_ids=source_fact_ids,
            created_at=ARTIFACT_TIME,
        )

    return _make
