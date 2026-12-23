# PGMU Architecture (Phase 4: deletion)

This document maps the code to `PGMU_Research_Vision_and_Implementation_Spec.md` and says what exists and what does not. Status labels: **IMPLEMENTED**, **NOT IMPLEMENTED**.

## Scope

Phase 1 delivered the skeleton and Phase 2 the schema, repositories, synthetic data and lineage. **Phase 3 adds document/chunk ingestion, embeddings, user-scoped retrieval, a response cache with source dependencies, and value-free inspection.** **Phase 4 adds the deletion engine** (`pgmu/deletion/`, `docs/deletion_semantics.md`). There is still **no adapter, verification or reporting code**, and no language model. Nothing here supports a claim about unlearning. Column-level detail is in `docs/data_dictionary.md`.

Data flow: `facts → ingest_document → document + chunks + embeddings (each with source fact ids) → retrieve(user_id, query) → answer_query → cache entry (with source fact ids)`.

## Phase 3 design decisions

- **No separate vector index.** Cosine search is brute force over SQLite rows (pure Python; no NumPy or FAISS), so there is nothing to rebuild after rows are removed. It scales linearly per user.
- **User filter in SQL.** Candidate rows are selected with `WHERE e.user_id = ?`; chunks or embeddings with a non-active source are excluded in the same statement.
- **Embedding backends.** Default `pgmu-test-hashing-v1` is a deterministic TEST backend (shared words only). `sentence_transformers` loads a local model only (`local_files_only=True`); it is NOT RUN.
- **Sources are exact by construction:** chunk text is generated from precisely the facts registered as its sources.
- **The cached "response" is the top retrieved chunk** (extractive); no model generates it. All facts in that chunk become cache dependencies.
- **A cache entry is not refreshed when new documents are added.** Deletion removes dependent entries.

## Selected mode

Mode **B (provisional)**, from `docs/environment_assessment.md` section 6. Mode B is not confirmed until the gate G1-G5 passes; if it fails the project falls back to Mode C. `configs/default.yaml` sets `mode: B` and `adapter.training_enabled: false`. Phase 1 does not change the mode. The `mode` key has no default in code so the mode can never be selected silently, and the configuration rejects `adapter.training_enabled: true` in mode C or without a generator model id.

## Module map

| Module | Status | Specification reference | Purpose |
|---|---|---|---|
| `pgmu/core/config.py` | IMPLEMENTED | 9.3 (modes), 16 (configs) | Typed, validated settings loaded from YAML; rejects unknown keys, absolute paths, `..`, non-loopback hosts |
| `pgmu/core/safe_logging.py` | IMPLEMENTED | 7.2.H, 5 (no values in logs), integrity rule 12 | Structured logging that redacts values, prompts and exception messages |
| `pgmu/core/domain.py` | IMPLEMENTED | 8 (data model), 5.1 (operations), 10.3 (test categories) | `User`, `Fact`, `Artifact`, `DeletionRequest`, `DeletionManifestItem`, `VerificationResult` and their enums |
| `pgmu/api/app.py` | IMPLEMENTED (health only) | 9.1 (FastAPI) | App factory and `/health`; reports per-component status honestly |
| `pgmu/cli.py`, `pgmu/__main__.py` | IMPLEMENTED | 14 (demo/smoke) | `python -m pgmu smoke`, `generate`, `serve` |
| `pgmu/db/errors.py`, `connection.py` | IMPLEMENTED | 8.1 | Connection with foreign keys enforced and verified; transaction helper with savepoints; error types |
| `pgmu/db/migrations.py` | IMPLEMENTED | 8, 8.1 | Four checksummed, atomic migrations covering every required table |
| `pgmu/storage/repositories.py`, `dataset.py` | IMPLEMENTED (users, facts, dataset runs) | 7.2.C | Parameterized, user-scoped repositories; transactional dataset storage |
| `pgmu/provenance/lineage.py` | IMPLEMENTED (artifacts) | 7.2.B, 8.2 | Artifact registration with one or more sources; descendant lookup; user-scoped lineage queries |
| `pgmu/generation/synthetic.py` | IMPLEMENTED | 7.2.A, 10.1 | Deterministic seeded users, facts and canaries with collision checks |

Planned modules, created only in the phase that has a first consumer for them:

| Planned module | Specification reference | Status |
|---|---|---|
| repository for adapters | 7.2.F | SCHEMA ONLY |
| `pgmu/ingestion/`, `pgmu/retrieval/` | 7.2.C, 7.2.D | IMPLEMENTED (test embedder by default) |
| `pgmu/cache/` | 7.2.E | IMPLEMENTED |
| `pgmu/adapters/` | 7.2.F, 9.3 | NOT IMPLEMENTED |
| `pgmu/deletion/` | 5.1 | IMPLEMENTED except adapter removal/rebuild |
| `pgmu/verification/`, `pgmu/evaluation/` | 7.2.G, 10, 11 | NOT IMPLEMENTED |
| `pgmu/reporting/` | 7.2.H | NOT IMPLEMENTED |

## Dependency direction (no cycles)

```
pgmu/__init__         ->  core.safe_logging
core.config           ->  (pydantic, yaml)
core.domain           ->  (pydantic only)
db.errors             ->  (nothing)
db.connection         ->  db.errors
db.migrations         ->  db.connection, db.errors
storage.repositories  ->  core.domain, db.connection, db.errors
provenance.lineage    ->  core.domain, db.*, storage.repositories
generation.synthetic  ->  core.config, core.domain
storage.dataset       ->  generation.synthetic, storage.repositories, db.*
api.app               ->  pgmu (version), core.config
retrieval.embeddings  ->  core.config
retrieval.search      ->  retrieval.embeddings, db.errors
ingestion.documents   ->  core.domain, db.*, provenance, retrieval.embeddings, storage
cache.responses       ->  db.*, retrieval
provenance.inspect    ->  (sqlite3 only)
deletion.records      ->  (sqlite3 only)
deletion.service      ->  deletion.records, ingestion, retrieval.embeddings, db.*
demo                  ->  cache, ingestion, retrieval, generation, storage, db.*
cli                   ->  api.app, core.*, db.*, generation, storage, provenance, retrieval, demo
```

`core.domain` imports no web, YAML, or storage module; a test enforces this. Every module is also imported alone in a fresh interpreter by a test, which would expose an order-dependent import cycle.

## Phase 2 design decisions

- **Flat lineage.** Each artifact lists its source facts directly, so finding a fact's descendants is one indexed join and multi-source artifacts need no special handling. Cache entries and adapter builds follow the same pattern. This departs from nothing in the specification, which allows several sources per artifact; it chooses not to model artifact-to-artifact parent links, because an artifact is only ever removed when one of its source facts is.
- **No cascading deletes.** Provenance evidence cannot disappear before a deletion manifest exists; the deletion engine must delete explicitly. A test confirms deleting a referenced fact, artifact or user fails.
- **Evidence tables stand alone.** Deletion requests, manifest rows and audit events have no foreign keys to rows that deletion removes. Audit events are append-only through triggers.
- **Two layers of ownership checking.** Repositories raise clear errors; composite foreign keys make the same rule a database guarantee. Mutation tests show each layer is exercised separately.
- **User scoping in the storage layer.** Every read takes a `user_id` and filters on it. Another user's record is reported exactly like a missing one.
- **Only what has a consumer got a repository.** Adapter, deletion and audit repositories arrive with the phases that use them.
- **Deterministic generation without wall-clock time.** Timestamps count from a fixed epoch; identifiers and values come from per-item SHA-256-seeded streams.

## Domain model decisions

- Identifiers are opaque: 8-64 characters, alphanumeric start, then alphanumerics, `_` or `-`. They never encode values.
- Timestamps must be timezone-aware.
- Types are immutable and reject unknown fields.
- `Fact.question`, `Fact.value` and `Artifact.payload_ref` are excluded from `repr` and `str`. `model_dump()` still includes them because storage needs them; dumps must never be logged.
- An `Artifact` must name at least one unique source fact (spec 8.2, "every derived artifact has explicit source lineage"). `ArtifactType.FACT` exists only for manifest items that target the original record.
- `DeletionRequest` enforces scope rules (fact scope needs a `fact_id`, user scope forbids one) and that a terminal status carries `completed_at`. `PARTIAL_FAILURE` is a distinct terminal status, so a partial deletion cannot be represented as `COMPLETED`.
- A failed `DeletionManifestItem` requires a machine-readable `error_code`, never free text.
- `VerificationResult` separates `PASSED`/`FAILED` from `NOT_RUN`/`NOT_IMPLEMENTED`/`UNAVAILABLE`. A pass needs at least one trial and a named detector; a result that did not run must have zero trials and a reason. The pass criterion for each category is **not** defined here; it belongs to the verification phase, so no metric definition is changed.

## Logging safeguards and their limits

Enforced at format time for the `pgmu` logger tree: snake_case event names only (free text and message arguments are dropped); structured fields limited to bool/int/float/None or short identifier-like strings; sensitive field names always redacted; exceptions reduced to the type name. The API runs with uvicorn access logging off because request lines can carry query text.

Limits: canary values look like identifiers, so a canary stored under an innocuous field name would pass the shape rule. The only reliable rule is that callers never log fact values. Third-party loggers are not covered. The `pgmu` logger owns its handlers and does not propagate.

## Deviations from the specification's layout (and why)

| Specification | What was done | Reason |
|---|---|---|
| Root folder `pgmu/` | The existing repository root `Machine_Unlearning` is the root | The repository already exists |
| All package directories under `src/pgmu/` | Only `core/` and `api/` exist | Empty packages would be unused placeholders; the module map above records the plan |
| `.env.example` | Not created | No setting uses an environment variable, so an example file would be dead configuration |
| `configs/experiment.yaml` | Not created | No experiment consumer yet |
| `docs/threat_model.md`, `data_dictionary.md`, `experiment_protocol.md`, `limitations.md` | Not created | Written when the corresponding behavior exists |
| `scripts/`, `data/`, `artifacts/`, `results/` | Not created | Created by the phases that produce them; ignored paths are listed in `.gitignore` |
| Model and adapter interfaces | Not created | No consumer yet. An `Embedder` protocol was added in Phase 3 |
| `scripts/initialize_db.py`, `generate_dataset.py` | `python -m pgmu generate` | One entry point instead of loose scripts; same behaviour |
| Domain types in a separate location | `core/domain.py` | The specification has `core/` and no separate domain package |
| `logging.py` module name | `safe_logging.py` | Avoids shadowing the standard library module name |

## Dependency definition

`pyproject.toml` is the only source of dependency definitions. Runtime: fastapi, uvicorn, pydantic, PyYAML (SQLite is in the Python standard library; Phase 2 added no new dependency). `dev` extra: pytest, httpx. `model` extra: the Mode B stack, declared but not installed in Phase 1. numpy and scikit-learn are added in the phase that first uses them. `requirements.lock.txt`, if kept, is generated output (`pip freeze --exclude-editable`), not an input.

## Known issue

Starlette 1.11.2 prints a `StarletteDeprecationWarning` when its test client is used with `httpx`, and recommends `httpx2`. The tests pass with the approved `httpx==0.29.0`. Whether to switch the `dev` extra to `httpx2` is left to the user.
