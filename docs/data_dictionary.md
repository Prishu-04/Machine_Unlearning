# PGMU Data Dictionary (Phase 4)

Schema version **4** (`pgmu.db.migrations`). All data is synthetic. Status labels: **IMPLEMENTED**, **SCHEMA ONLY** (table exists and its constraints are tested, but no repository code yet), **NOT IMPLEMENTED**.

Sensitive columns are marked **S**. They hold synthetic canary values or text derived from them and must never be written to logs, audit metadata, deletion manifests, or reports.

## Design rules

1. **No cascading deletes.** No foreign key uses `ON DELETE CASCADE`. A referenced row cannot be deleted while provenance rows still point at it, so lineage is never destroyed as a side effect. The deletion engine (a later phase) must write its manifest first and then delete dependent rows explicitly.
2. **Same-user ownership is enforced by the database.** Child tables carry `user_id` and use composite foreign keys `(id, user_id)`, so an artifact, cache entry or adapter build can only cite facts of its own user. The repository also checks this and gives a clear error; the schema is the backstop.
3. **Deletion evidence has no foreign keys to deletable rows.** `deletion_requests.user_id`, `deletion_requests.fact_id` and `deletion_manifest.artifact_id` are plain text, because those rows are removed by the very operation being recorded.
4. **Flat lineage.** Every derived record lists its source *facts* directly. A fact's descendants are found with one indexed join, with no recursive traversal. Multi-source records have one row per source.
5. **STRICT tables** (SQLite 3.37 or newer, checked at connection time) reject values of the wrong type.
6. **Foreign keys are switched on and verified for every connection** by `pgmu.db.connection.connect`.
7. Timestamps are ISO-8601 text with a UTC offset.

## Identifiers

Opaque IDs are 8-64 characters, start with a letter or digit, and then use letters, digits, `_` or `-`. The generator produces `user_<12 hex>` and `fact_<12 hex>` from a stream that is separate from the one that produces values, so identifiers are not derived from fact text. Tests assert this.

## Tables

### `users` (IMPLEMENTED)
| Column | Type | Notes |
|---|---|---|
| `user_id` | TEXT PK | opaque ID, length 8-64 |
| `created_at` | TEXT | |
| `status` | TEXT | `active`, `pending_deletion`, `invalidated`, `deleted` |

### `facts` (IMPLEMENTED)
| Column | Type | Notes |
|---|---|---|
| `fact_id` | TEXT PK | |
| `user_id` | TEXT FK users | owner |
| `question` | TEXT **S** | 1-2000 characters |
| `value` | TEXT **S** | synthetic canary, 1-500 characters, **globally unique** |
| `category` | TEXT | e.g. `project_code` |
| `exposure_count` | INTEGER | at least 1; an attribute of the single fact row, not a duplicate-row count |
| `created_at`, `status` | | |

Constraints: `UNIQUE(fact_id, user_id)` (parent key for composite foreign keys), `UNIQUE(value)`. Index on `user_id`.

### `artifacts` (IMPLEMENTED)
Derived items: documents, chunks, and embedding records.
| Column | Type | Notes |
|---|---|---|
| `artifact_id` | TEXT PK | |
| `user_id` | TEXT FK users | |
| `artifact_type` | TEXT | `document`, `chunk`, `embedding` only. Cache entries and adapters have their own tables |
| `payload_ref` | TEXT **S** | reference or text of the derived item |
| `created_at`, `status` | | |

Constraints: `UNIQUE(artifact_id, user_id)`, `UNIQUE(artifact_id, artifact_type)`.

### `artifact_sources` (IMPLEMENTED)
One row per (artifact, source fact). Primary key `(artifact_id, source_fact_id)`. Composite foreign keys `(artifact_id, user_id)` to `artifacts` and `(source_fact_id, user_id)` to `facts`. Index on `source_fact_id` for descendant lookup.

An artifact must have at least one source. SQLite cannot enforce this across two tables at commit time, so `register_artifact` writes the artifact and all of its sources in one transaction, and `find_orphan_artifacts` detects any violation.

### `embeddings` (IMPLEMENTED)
Vector detail for an `embedding` artifact. `artifact_id` (PK) is the embedding artifact; `chunk_artifact_id` is the chunk it encodes; `model_name`, `dim`, `vector` BLOB **S** (unit-length float32, native byte order), `status`. Four composite foreign keys guarantee the artifact types and same-user ownership. Source facts are in `artifact_sources` under the embedding artifact id and equal the chunk's sources.

### `artifact_payloads` (IMPLEMENTED, migration 5)
`artifact_id` PK, `user_id`, `content` **S**: the text of a document or chunk. Composite foreign key to `artifacts`. The artifact's `payload_ref` is `sqlite:artifact_payloads`.

### `cache_key_secret` (IMPLEMENTED, migration 5)
One row holding a random 32-byte key **S** for HMAC cache keys.

### `cache_entries`, `cache_sources` (IMPLEMENTED)
`cache_entries`: `cache_id` PK, `user_id`, `cache_key` (HMAC-SHA-256 of user id, query, embedding model, top_k, responder, retrieval version, cache format version), `response_payload` **S**, `status`, `created_at`; unique `(user_id, cache_key)`. `cache_sources`: `(cache_id, source_fact_id, user_id)` with composite foreign keys. An entry needs at least one source, and is refused if its response contains the exact value of an undeclared fact. Lookup skips entries with any non-active source.

### `adapter_builds`, `adapter_training_sources` (SCHEMA ONLY)
`adapter_builds`: `adapter_id` PK, `user_id`, `model_id`, `path`, `status` (`building`, `active`, `superseded`, `removed`, `failed`), `build_version` (at least 1, unique per user), `created_at`. `adapter_training_sources`: `(adapter_id, fact_id, user_id)` with composite foreign keys. No adapter training exists; nothing writes these tables.

### `deletion_requests` (IMPLEMENTED)
`request_id` PK, `user_id` (no FK), `scope` (`fact`/`user`), `fact_id` (no FK), `status` (`pending`, `in_progress`, `completed`, `partial_failure`, `failed`), `created_at`, `completed_at`. Checks: a fact-scope request needs a `fact_id` and a user-scope request forbids one; `completed_at` is set exactly when the status is terminal.

### `deletion_manifest` (IMPLEMENTED)
`(request_id, artifact_id, artifact_type)` PK. `request_id` references `deletion_requests`; `artifact_id` has no FK. `artifact_type` allows `fact` as well as the derived types. `action`: `delete`, `invalidate`, `rebuild`, `unload_and_delete`. `status`: `pending`, `completed`, `failed`, `not_applicable`. `error_code` is required exactly when the status is `failed`.

### `audit_events` (IMPLEMENTED)
`event_id` INTEGER autoincrement, `request_id` (nullable FK), `event_type`, `status`, `timestamp`, `metadata_json`. **Append-only:** triggers abort any `UPDATE` or `DELETE`. `metadata_json` must be value-free; the database cannot check that, so the audit repository in a later phase must.

### `dataset_runs` (IMPLEMENTED)
Value-free record of how a dataset was generated: `run_id` PK (hash of seed, generator version and config), `seed`, `generator_version`, `config_json`, `user_count`, `fact_count`.

### `schema_migrations` (IMPLEMENTED)
`version` PK, `name`, `checksum` (SHA-256 of the migration SQL), `applied_at`.

### `deletion_components`, `deletion_reindex` (IMPLEMENTED, migration 6)
`deletion_components`: `(request_id, component)` PK, `required`, `status`, `error_code`, `updated_at`. `deletion_reindex`: `(request_id, fact_id)` retained facts that need fresh chunks. Migration 6 also adds the `user` manifest type, the `skipped` state and a unique index giving one request per target.

## Migrations

| Version | Name | Adds |
|---|---|---|
| 1 | `core_lineage` | users, facts, artifacts, artifact_sources, embeddings |
| 2 | `cache_and_adapters` | cache_entries, cache_sources, adapter_builds, adapter_training_sources |
| 3 | `deletion_and_audit` | deletion_requests, deletion_manifest, audit_events and its triggers |
| 4 | `dataset_runs` | dataset_runs |
| 5 | `payloads_and_cache_key_secret` | artifact_payloads, cache_key_secret |
| 6 | `deletion_engine` | manifest rebuilt; deletion_components, deletion_reindex; unique request per target |

`migrate(conn)` applies pending migrations in order, each atomically with its bookkeeping row. It refuses to run if the history has gaps, if the database is newer than the code, or if an applied migration's checksum no longer matches. Never edit a released migration; add a new one.

## Repository and provenance functions

| Function | Module | Behaviour |
|---|---|---|
| `add_user`, `get_user`, `count_users` | `storage.repositories` | duplicate ID raises `DuplicateIdError` |
| `add_fact` | same | unknown user: `NotFoundError`; duplicate ID: `DuplicateIdError`; duplicate value: `DuplicateValueError` (message never includes the value) |
| `get_fact(user_id, fact_id)`, `list_facts(user_id)` | same | user-scoped; another user's fact is indistinguishable from a missing one |
| `store_dataset` | `storage.dataset` | users, facts and run record in one transaction; all or nothing |
| `register_artifact` | `provenance.lineage` | artifact plus one or more sources, atomically. Rejects unknown user, duplicate ID, sources that are missing or belong to another user (`OwnershipError`), non-active sources (`InvalidStateError`), and types stored elsewhere |
| `get_artifact`, `list_artifacts` | same | user-scoped |
| `find_descendant_artifacts(user_id, fact_id)` | same | every artifact citing the fact, including multi-source artifacts; `NotFoundError` if the fact is not the user's |
| `list_lineage_edges`, `get_user_lineage` | same | one user's facts, artifacts and fact-to-artifact edges; nothing from other users |
| `find_orphan_artifacts` | same | artifacts with no source (integrity check) |

All SQL uses bound parameters. The only interpolated text is a run of `?` placeholders.

Phase 3 functions: `ingest_document`, `retrieve`, `store_response`, `lookup_response`, `answer_query`, `find_dependent_cache_ids`, `inspect_database`.

Phase 4 functions: `delete_one_fact`, `delete_user`, `build_report`. See `docs/deletion_semantics.md`.

**NOT IMPLEMENTED:** adapter repository, adapter removal or rebuild, verification.

## Synthetic data generator

`pgmu.generation.synthetic.generate_dataset(config, seed)`:

- **Deterministic.** Each identifier and value comes from its own stream, derived by SHA-256 from `(seed, purpose, indexes, attempt)`. Same seed and configuration give identical output; a different seed changes every identifier and value (tested). Output never depends on the clock: timestamps count from a fixed epoch (2026-01-01 UTC). User *i*'s data does not change when more users are requested (tested). This is a seeded PRNG for reproducibility, not a source of secrets.
- **Canary values** look like `CNRY-PRJ-7QX2M9KD`: a fixed prefix, a category code, and eight characters from a 30-symbol alphabet. They are random, clearly synthetic, and unlike real credentials.
- **Uniqueness.** Identifiers and values are drawn until unused, up to 1000 attempts, and generation fails with `GenerationError` rather than return a duplicate (tested by exhausting the value space). `verify_dataset` re-checks unique user IDs, fact IDs and values, that every fact has a known user, that questions are unique per user, that no question contains its own answer, and the expected fact count.
- **Exposure counts** come from `generator.exposure_counts`, assigned round-robin offset by user index, so every user and the whole dataset are balanced (1, 3, 5 give two each per user for six facts). Each fact exists once, and `exposure_count` is a number on that row.
- **Questions** have the form "What is the *phrase* recorded for synthetic user U001, record 3?" and never contain the answer.
- **Pre-exposure check.** The specification (4.3) requires discarding any canary the base model already outputs. That needs a model and is **NOT IMPLEMENTED**; the random format makes a collision unlikely but this has not been tested against any model.

Configuration (`generator:` in `configs/default.yaml`; a small sample is `configs/dataset_small.yaml`): `users` 1-1000, `facts_per_user` 1-500, `exposure_counts` 1-20 values of 1-100 each, total facts at most 100,000. The seed is the top-level `seed`.

## Known limitations

- `UNIQUE(value)` assumes every fact value is a unique synthetic canary, as specification 10.1 requires.
- The default embedder is a lexical test backend, not a semantic model.
- Deletion uses `secure_delete` and `VACUUM`; old disk blocks are still not covered.
- The orphan-artifact rule (at least one source) is enforced by the repository and a check query, not by a database constraint.
- Concurrency across processes has not been tested; `BEGIN IMMEDIATE` serializes writers on one database file.
- Tested on Linux with Python 3.13 and SQLite 3.53.1. **NOT RUN** on Windows with Python 3.14.
