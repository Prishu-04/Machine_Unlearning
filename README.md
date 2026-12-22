# PGMU: Provenance-Guided Modular Unlearning

A local, reproducible research prototype that uses **synthetic data only**. It does not claim to delete information from ChatGPT, Claude, or any other provider's infrastructure.

**Status: Phase 2 (data, storage, provenance).** Configuration, safe logging, domain types, a health endpoint, deterministic synthetic data generation, the SQLite schema with migrations, repositories for users/facts/artifacts, and fact-to-descendant lineage exist. Deletion, retrieval, cache and adapter logic, verification and reporting are **NOT IMPLEMENTED**. Cache, adapter and deletion tables exist as **schema only**. See `docs/architecture.md` and `docs/data_dictionary.md`.

## Requirements

- Python 3.11 or newer (the Phase 0 assessment used 3.14 on Windows; tests were also run on 3.13 on Linux).
- No GPU, Docker, database server, or paid service.

## Setup (Windows Command Prompt)

```bat
python -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -e ".[dev]"
```

## Setup (Linux / macOS)

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

All dependency versions are pinned in `pyproject.toml`, the only dependency definition. To record what is installed, run `pip freeze --exclude-editable > requirements.lock.txt`.

## Smoke test and tests

Run from the repository root:

```bat
python -m pgmu smoke
python -m pytest
```

`smoke` loads `configs/default.yaml`, builds the app, checks the health route, prints a JSON report, and exits with 0 on success, 1 on a failed check, 2 on a configuration error. Use `--config path\to\file.yaml` to test another file.

## Generate synthetic data

```bat
python -m pgmu generate --config configs\dataset_small.yaml
```

Creates the SQLite database named in the config (`data/sample.sqlite3`), applies migrations, and stores a deterministic synthetic dataset (same seed, same output). It prints counts only, never fact values, and refuses to run against a database that already holds data (exit 1). `data/` is git-ignored.

## Run the local API

```bat
python -m pgmu serve
```

Then open `http://127.0.0.1:8000/health`. The API binds to loopback only and has no authentication.

## Configuration

`configs/default.yaml` is validated at startup; unknown keys, invalid ports, non-loopback hosts, and absolute or `..` paths are rejected. The `mode` key is required and has no default. The selected mode is **B (provisional)** with adapter training **disabled**, as decided in `docs/environment_assessment.md`.

## Layout

```
configs/default.yaml        validated configuration
configs/dataset_small.yaml  small sample dataset config
docs/architecture.md        module map and specification references
docs/data_dictionary.md     tables, columns, sensitivity, IDs
docs/environment_assessment.md   Phase 0 findings and mode decision
src/pgmu/core/              config, safe_logging, domain types
src/pgmu/db/                connection, migrations, errors
src/pgmu/storage/           repositories, dataset storage
src/pgmu/provenance/        artifact registration, descendant lookup
src/pgmu/generation/        deterministic synthetic data
src/pgmu/api/               FastAPI app (health only)
src/pgmu/cli.py             `python -m pgmu smoke | generate | serve`
tests/unit, tests/integration
```

## Logging safety

Logs are structured JSON on stderr. Fact values, prompts and exception messages are never written. Callers must still never log fact values; see `docs/architecture.md` for the limits of the safeguards.
