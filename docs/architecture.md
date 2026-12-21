# PGMU Architecture (Phase 1: foundation)

This document maps the code to `PGMU_Research_Vision_and_Implementation_Spec.md` and says what exists and what does not. Status labels: **IMPLEMENTED**, **NOT IMPLEMENTED**.

## Scope of Phase 1

Phase 1 delivers a runnable skeleton: typed configuration, value-safe logging, core domain types, a health endpoint, a command-line entry point, and tests. **No database, provenance, retrieval, cache, deletion, adapter, verification, or reporting code exists yet.** Nothing here supports any claim about deletion or unlearning.

## Selected mode

Mode **B (provisional)**, from `docs/environment_assessment.md` section 6. Mode B is not confirmed until the gate G1-G5 passes; if it fails the project falls back to Mode C. `configs/default.yaml` sets `mode: B` and `adapter.training_enabled: false`. Phase 1 does not change the mode. The `mode` key has no default in code so the mode can never be selected silently, and the configuration rejects `adapter.training_enabled: true` in mode C or without a generator model id.

## Module map

| Module | Status | Specification reference | Purpose |
|---|---|---|---|
| `pgmu/core/config.py` | IMPLEMENTED | 9.3 (modes), 16 (configs) | Typed, validated settings loaded from YAML; rejects unknown keys, absolute paths, `..`, non-loopback hosts |
| `pgmu/core/safe_logging.py` | IMPLEMENTED | 7.2.H, 5 (no values in logs), integrity rule 12 | Structured logging that redacts values, prompts and exception messages |
| `pgmu/core/domain.py` | IMPLEMENTED | 8 (data model), 5.1 (operations), 10.3 (test categories) | `User`, `Fact`, `Artifact`, `DeletionRequest`, `DeletionManifestItem`, `VerificationResult` and their enums |
| `pgmu/api/app.py` | IMPLEMENTED (health only) | 9.1 (FastAPI) | App factory and `/health`; reports per-component status honestly |
| `pgmu/cli.py`, `pgmu/__main__.py` | IMPLEMENTED | 14 (demo/smoke) | `python -m pgmu smoke` and `python -m pgmu serve` |

Planned modules, created only in the phase that has a first consumer for them:

| Planned module | Specification reference | Status |
|---|---|---|
| `pgmu/db/`, `pgmu/storage/` | 7.2.C, 8 | NOT IMPLEMENTED |
| `pgmu/provenance/` | 7.2.B, 8.2 | NOT IMPLEMENTED |
| `pgmu/retrieval/` | 7.2.D | NOT IMPLEMENTED |
| `pgmu/cache/` | 7.2.E | NOT IMPLEMENTED |
| `pgmu/adapters/` | 7.2.F, 9.3 | NOT IMPLEMENTED |
| `pgmu/deletion/` | 5.1 | NOT IMPLEMENTED |
| `pgmu/verification/`, `pgmu/evaluation/` | 7.2.G, 10, 11 | NOT IMPLEMENTED |
| `pgmu/reporting/` | 7.2.H | NOT IMPLEMENTED |

## Dependency direction (no cycles)

```
pgmu/__init__  ->  core.safe_logging
core.config    ->  (pydantic, yaml)
core.domain    ->  (pydantic only)
api.app        ->  pgmu (version), core.config
cli            ->  api.app, core.config, core.safe_logging
```

`core.domain` imports no web, YAML, or storage module; a test enforces this. Every module is also imported alone in a fresh interpreter by a test, which would expose an order-dependent import cycle.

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
| Model, adapter, embedder interfaces | Not created as Python interfaces | The instruction to keep these optional "behind explicit interfaces" conflicts with "no abstractions without a current consumer". Phase 1 uses explicit config switches (`models.*_id` null, `adapter.training_enabled` false) and the health report's `NOT IMPLEMENTED` status. A judgment call, easy to reverse if you prefer the interfaces now |
| Domain types in a separate location | `core/domain.py` | The specification has `core/` and no separate domain package |
| `logging.py` module name | `safe_logging.py` | Avoids shadowing the standard library module name |

## Dependency definition

`pyproject.toml` is the only source of dependency definitions. Runtime: fastapi, uvicorn, pydantic, PyYAML. `dev` extra: pytest, httpx. `model` extra: the Mode B stack, declared but not installed in Phase 1. numpy and scikit-learn are added in the phase that first uses them. `requirements.lock.txt`, if kept, is generated output (`pip freeze --exclude-editable`), not an input.

## Known issue

Starlette 1.11.2 prints a `StarletteDeprecationWarning` when its test client is used with `httpx`, and recommends `httpx2`. The tests pass with the approved `httpx==0.29.0`. Whether to switch the `dev` extra to `httpx2` is left to the user.
