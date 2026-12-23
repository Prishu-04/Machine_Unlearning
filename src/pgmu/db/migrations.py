"""Versioned schema migrations.

Each migration is a tuple of SQL statements applied atomically together with its
bookkeeping row in ``schema_migrations``. Applied migrations are checksummed so
that editing one after the fact is detected instead of silently ignored. Never
edit a released migration; add a new one.

Design rules encoded in the schema (specification sections 5.1, 8.1, 8.2):

* No ``ON DELETE CASCADE`` anywhere. Referenced rows cannot be removed while
  provenance rows still point at them, so provenance evidence is never destroyed
  as a side effect. The deletion engine (a later phase) must write its manifest
  first and then remove rows explicitly.
* Composite foreign keys ``(id, user_id)`` make "a derived record may only cite
  facts of the same user" a database-enforced rule, not only a code convention.
* Deletion requests, manifest rows and audit events have **no** foreign keys to
  user, fact or artifact rows, because those rows are deleted while the evidence
  of the deletion must remain.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from pgmu.db.connection import transaction
from pgmu.db.errors import SchemaError

_STATUS = "('active','pending_deletion','invalidated','deleted')"


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]

    @property
    def checksum(self) -> str:
        return hashlib.sha256("\n".join(self.statements).encode("utf-8")).hexdigest()


_M1_CORE_LINEAGE = Migration(
    1,
    "core_lineage",
    (
        f"""CREATE TABLE users (
    user_id    TEXT NOT NULL PRIMARY KEY CHECK (length(user_id) BETWEEN 8 AND 64),
    created_at TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'active' CHECK (status IN {_STATUS})
) STRICT""",
        f"""CREATE TABLE facts (
    fact_id        TEXT NOT NULL PRIMARY KEY CHECK (length(fact_id) BETWEEN 8 AND 64),
    user_id        TEXT NOT NULL REFERENCES users (user_id),
    question       TEXT NOT NULL CHECK (length(question) BETWEEN 1 AND 2000),
    value          TEXT NOT NULL CHECK (length(value) BETWEEN 1 AND 500),
    category       TEXT NOT NULL,
    exposure_count INTEGER NOT NULL DEFAULT 1 CHECK (exposure_count >= 1),
    created_at     TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN {_STATUS}),
    UNIQUE (fact_id, user_id),
    UNIQUE (value)
) STRICT""",
        "CREATE INDEX idx_facts_user ON facts (user_id)",
        f"""CREATE TABLE artifacts (
    artifact_id   TEXT NOT NULL PRIMARY KEY CHECK (length(artifact_id) BETWEEN 8 AND 64),
    user_id       TEXT NOT NULL REFERENCES users (user_id),
    artifact_type TEXT NOT NULL CHECK (artifact_type IN ('document','chunk','embedding')),
    payload_ref   TEXT NOT NULL CHECK (length(payload_ref) BETWEEN 1 AND 4096),
    created_at    TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN {_STATUS}),
    UNIQUE (artifact_id, user_id),
    UNIQUE (artifact_id, artifact_type)
) STRICT""",
        "CREATE INDEX idx_artifacts_user ON artifacts (user_id)",
        """CREATE TABLE artifact_sources (
    artifact_id    TEXT NOT NULL,
    source_fact_id TEXT NOT NULL,
    user_id        TEXT NOT NULL,
    PRIMARY KEY (artifact_id, source_fact_id),
    FOREIGN KEY (artifact_id, user_id)    REFERENCES artifacts (artifact_id, user_id),
    FOREIGN KEY (source_fact_id, user_id) REFERENCES facts (fact_id, user_id)
) STRICT""",
        "CREATE INDEX idx_artifact_sources_fact ON artifact_sources (source_fact_id)",
        f"""CREATE TABLE embeddings (
    artifact_id         TEXT NOT NULL PRIMARY KEY,
    artifact_type       TEXT NOT NULL DEFAULT 'embedding' CHECK (artifact_type = 'embedding'),
    user_id             TEXT NOT NULL,
    chunk_artifact_id   TEXT NOT NULL,
    chunk_artifact_type TEXT NOT NULL DEFAULT 'chunk' CHECK (chunk_artifact_type = 'chunk'),
    model_name          TEXT NOT NULL CHECK (length(model_name) BETWEEN 1 AND 200),
    dim                 INTEGER NOT NULL CHECK (dim > 0),
    vector              BLOB NOT NULL,
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN {_STATUS}),
    FOREIGN KEY (artifact_id, artifact_type)           REFERENCES artifacts (artifact_id, artifact_type),
    FOREIGN KEY (artifact_id, user_id)                 REFERENCES artifacts (artifact_id, user_id),
    FOREIGN KEY (chunk_artifact_id, chunk_artifact_type) REFERENCES artifacts (artifact_id, artifact_type),
    FOREIGN KEY (chunk_artifact_id, user_id)           REFERENCES artifacts (artifact_id, user_id)
) STRICT""",
        "CREATE INDEX idx_embeddings_chunk ON embeddings (chunk_artifact_id)",
    ),
)

_M2_CACHE_AND_ADAPTERS = Migration(
    2,
    "cache_and_adapters",
    (
        f"""CREATE TABLE cache_entries (
    cache_id         TEXT NOT NULL PRIMARY KEY CHECK (length(cache_id) BETWEEN 8 AND 64),
    user_id          TEXT NOT NULL REFERENCES users (user_id),
    cache_key        TEXT NOT NULL CHECK (length(cache_key) BETWEEN 1 AND 512),
    response_payload TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'active' CHECK (status IN {_STATUS}),
    created_at       TEXT NOT NULL,
    UNIQUE (cache_id, user_id),
    UNIQUE (user_id, cache_key)
) STRICT""",
        """CREATE TABLE cache_sources (
    cache_id       TEXT NOT NULL,
    source_fact_id TEXT NOT NULL,
    user_id        TEXT NOT NULL,
    PRIMARY KEY (cache_id, source_fact_id),
    FOREIGN KEY (cache_id, user_id)       REFERENCES cache_entries (cache_id, user_id),
    FOREIGN KEY (source_fact_id, user_id) REFERENCES facts (fact_id, user_id)
) STRICT""",
        "CREATE INDEX idx_cache_sources_fact ON cache_sources (source_fact_id)",
        """CREATE TABLE adapter_builds (
    adapter_id    TEXT NOT NULL PRIMARY KEY CHECK (length(adapter_id) BETWEEN 8 AND 64),
    user_id       TEXT NOT NULL REFERENCES users (user_id),
    model_id      TEXT NOT NULL CHECK (length(model_id) BETWEEN 1 AND 200),
    path          TEXT NOT NULL CHECK (length(path) BETWEEN 1 AND 4096),
    status        TEXT NOT NULL CHECK (status IN ('building','active','superseded','removed','failed')),
    build_version INTEGER NOT NULL CHECK (build_version >= 1),
    created_at    TEXT NOT NULL,
    UNIQUE (adapter_id, user_id),
    UNIQUE (user_id, build_version)
) STRICT""",
        """CREATE TABLE adapter_training_sources (
    adapter_id TEXT NOT NULL,
    fact_id    TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    PRIMARY KEY (adapter_id, fact_id),
    FOREIGN KEY (adapter_id, user_id) REFERENCES adapter_builds (adapter_id, user_id),
    FOREIGN KEY (fact_id, user_id)    REFERENCES facts (fact_id, user_id)
) STRICT""",
        "CREATE INDEX idx_adapter_training_sources_fact ON adapter_training_sources (fact_id)",
    ),
)

_M3_DELETION_AND_AUDIT = Migration(
    3,
    "deletion_and_audit",
    (
        # user_id and fact_id are plain text on purpose: the referenced rows are
        # deleted by the operation, while this evidence must remain.
        """CREATE TABLE deletion_requests (
    request_id   TEXT NOT NULL PRIMARY KEY CHECK (length(request_id) BETWEEN 8 AND 64),
    user_id      TEXT NOT NULL,
    scope        TEXT NOT NULL CHECK (scope IN ('fact','user')),
    fact_id      TEXT,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending','in_progress','completed','partial_failure','failed')),
    created_at   TEXT NOT NULL,
    completed_at TEXT,
    CHECK ((scope = 'fact' AND fact_id IS NOT NULL) OR (scope = 'user' AND fact_id IS NULL)),
    CHECK ((status IN ('completed','partial_failure','failed')) = (completed_at IS NOT NULL))
) STRICT""",
        # artifact_id is plain text on purpose (no foreign key), see above.
        """CREATE TABLE deletion_manifest (
    request_id    TEXT NOT NULL REFERENCES deletion_requests (request_id),
    artifact_id   TEXT NOT NULL,
    artifact_type TEXT NOT NULL
                  CHECK (artifact_type IN ('fact','document','chunk','embedding','cache_entry','adapter')),
    action        TEXT NOT NULL CHECK (action IN ('delete','invalidate','rebuild','unload_and_delete')),
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','completed','failed','not_applicable')),
    error_code    TEXT,
    PRIMARY KEY (request_id, artifact_id, artifact_type),
    CHECK ((status = 'failed') = (error_code IS NOT NULL))
) STRICT""",
        "CREATE INDEX idx_deletion_manifest_request ON deletion_manifest (request_id)",
        # metadata_json must be value-free; the audit repository (later phase) enforces that.
        """CREATE TABLE audit_events (
    event_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id    TEXT REFERENCES deletion_requests (request_id),
    event_type    TEXT NOT NULL CHECK (length(event_type) BETWEEN 1 AND 64),
    status        TEXT NOT NULL CHECK (length(status) BETWEEN 1 AND 32),
    timestamp     TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
) STRICT""",
        """CREATE TRIGGER audit_events_no_update BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END""",
        """CREATE TRIGGER audit_events_no_delete BEFORE DELETE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END""",
    ),
)

_M4_DATASET_RUNS = Migration(
    4,
    "dataset_runs",
    (
        """CREATE TABLE dataset_runs (
    run_id            TEXT NOT NULL PRIMARY KEY,
    seed              INTEGER NOT NULL,
    generator_version TEXT NOT NULL,
    config_json       TEXT NOT NULL,
    user_count        INTEGER NOT NULL CHECK (user_count >= 0),
    fact_count        INTEGER NOT NULL CHECK (fact_count >= 0)
) STRICT""",
    ),
)

_M5_PAYLOADS = Migration(
    5,
    "payloads_and_cache_key_secret",
    (
        # Text of documents and chunks. Sensitive: it contains fact values.
        """CREATE TABLE artifact_payloads (
    artifact_id TEXT NOT NULL PRIMARY KEY,
    user_id     TEXT NOT NULL,
    content     TEXT NOT NULL CHECK (length(content) >= 1),
    FOREIGN KEY (artifact_id, user_id) REFERENCES artifacts (artifact_id, user_id)
) STRICT""",
        # Random per-database key for HMAC cache keys, so no plain hash of a query is stored.
        """CREATE TABLE cache_key_secret (
    id     INTEGER NOT NULL PRIMARY KEY CHECK (id = 1),
    secret BLOB NOT NULL CHECK (length(secret) = 32)
) STRICT""",
    ),
)

_M6_DELETION_ENGINE = Migration(
    6,
    "deletion_engine",
    (
        # Rebuilt to add the 'user' item type and the 'skipped' state.
        """CREATE TABLE deletion_manifest_new (
    request_id    TEXT NOT NULL REFERENCES deletion_requests (request_id),
    artifact_id   TEXT NOT NULL,
    artifact_type TEXT NOT NULL
                  CHECK (artifact_type IN ('user','fact','document','chunk','embedding','cache_entry','adapter')),
    action        TEXT NOT NULL CHECK (action IN ('delete','invalidate','rebuild','unload_and_delete')),
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','completed','failed','skipped','not_applicable')),
    error_code    TEXT,
    PRIMARY KEY (request_id, artifact_id, artifact_type),
    CHECK ((status = 'failed') = (error_code IS NOT NULL))
) STRICT""",
        "INSERT INTO deletion_manifest_new SELECT * FROM deletion_manifest",
        "DROP TABLE deletion_manifest",
        "ALTER TABLE deletion_manifest_new RENAME TO deletion_manifest",
        "CREATE INDEX idx_deletion_manifest_request ON deletion_manifest (request_id)",
        "CREATE UNIQUE INDEX idx_deletion_requests_target ON deletion_requests (user_id, scope, ifnull(fact_id, ''))",
        """CREATE TABLE deletion_components (
    request_id TEXT NOT NULL REFERENCES deletion_requests (request_id),
    component  TEXT NOT NULL,
    required   INTEGER NOT NULL CHECK (required IN (0, 1)),
    status     TEXT NOT NULL CHECK (status IN ('pending','completed','failed','skipped','not_applicable')),
    error_code TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (request_id, component),
    CHECK ((status = 'failed') = (error_code IS NOT NULL))
) STRICT""",
        # Retained facts that lose a shared chunk and need a clean one (opaque ids only).
        """CREATE TABLE deletion_reindex (
    request_id TEXT NOT NULL REFERENCES deletion_requests (request_id),
    fact_id    TEXT NOT NULL,
    PRIMARY KEY (request_id, fact_id)
) STRICT""",
    ),
)

MIGRATIONS: tuple[Migration, ...] = (
    _M1_CORE_LINEAGE,
    _M2_CACHE_AND_ADAPTERS,
    _M3_DELETION_AND_AUDIT,
    _M4_DATASET_RUNS,
    _M5_PAYLOADS,
    _M6_DELETION_ENGINE,
)
LATEST_VERSION = MIGRATIONS[-1].version

_BOOKKEEPING_DDL = """CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER NOT NULL PRIMARY KEY,
    name       TEXT NOT NULL,
    checksum   TEXT NOT NULL,
    applied_at TEXT NOT NULL
) STRICT"""


def current_version(conn: sqlite3.Connection) -> int:
    """Highest applied migration version, or 0 for a database without migrations."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if exists is None:
        return 0
    row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    return int(row[0]) if row[0] is not None else 0


def migrate(conn: sqlite3.Connection, migrations: Sequence[Migration] = MIGRATIONS) -> list[int]:
    """Apply every pending migration in order. Returns the versions applied now.

    Raises:
        SchemaError: if the migration list is malformed, the database is newer
            than this code, has gaps, or a recorded migration was modified.
    """
    ordered = sorted(migrations, key=lambda m: m.version)
    if [m.version for m in ordered] != list(range(1, len(ordered) + 1)):
        raise SchemaError("migration versions must be 1..n without gaps or duplicates")
    known = {m.version: m for m in ordered}

    conn.execute(_BOOKKEEPING_DDL)
    applied: dict[int, str] = {
        version: checksum
        for version, checksum in conn.execute("SELECT version, checksum FROM schema_migrations ORDER BY version")
    }
    if sorted(applied) != list(range(1, len(applied) + 1)):
        raise SchemaError("recorded migration history has gaps")
    for version, checksum in applied.items():
        migration = known.get(version)
        if migration is None:
            raise SchemaError(f"database schema version {version} is newer than this code (latest known: {len(ordered)})")
        if migration.checksum != checksum:
            raise SchemaError(f"migration {version} ({migration.name}) was modified after it was applied")

    newly_applied: list[int] = []
    for migration in ordered:
        if migration.version in applied:
            continue
        with transaction(conn):
            for statement in migration.statements:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, checksum, applied_at) VALUES (?, ?, ?, ?)",
                (migration.version, migration.name, migration.checksum, datetime.now(UTC).isoformat()),
            )
        newly_applied.append(migration.version)
    return newly_applied
