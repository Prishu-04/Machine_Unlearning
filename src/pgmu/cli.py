"""Command-line entry point: ``python -m pgmu smoke | generate | ingest | inspect | demo | delete-fact |
delete-user | deletion-status | serve``."""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pgmu.api.app import build_health, create_app
from pgmu.core.config import ConfigError, load_settings
from pgmu.core.safe_logging import configure_logging
from pgmu.db.connection import IN_MEMORY, connect, transaction
from pgmu.db.errors import DatabaseError, RepositoryError
from pgmu.deletion.records import build_report
from pgmu.deletion.service import DeletionRejected, delete_one_fact, delete_user
from pgmu.demo import ingest_all, run_demo
from pgmu.db.migrations import LATEST_VERSION, current_version, migrate
from pgmu.generation.synthetic import GenerationError, exposure_histogram, generate_dataset
from pgmu.provenance.inspect import inspect_database
from pgmu.retrieval.embeddings import EmbeddingUnavailableError, build_embedder
from pgmu.storage.dataset import store_dataset
from pgmu.storage.repositories import count_users

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_CHECK_FAILED = 1
EXIT_CONFIG_ERROR = 2


def run_smoke(config_path: Path | None) -> tuple[int, dict[str, Any]]:
    """Run the startup smoke checks. Returns (exit_code, JSON-serializable report)."""
    checks: dict[str, bool] = {}
    try:
        settings = load_settings(config_path)
    except ConfigError as exc:
        return EXIT_CONFIG_ERROR, {"status": "error", "failed_check": "config_loaded", "error": str(exc)}
    checks["config_loaded"] = True

    pgmu_logger = configure_logging(settings.logging.level, settings.logging.format)
    checks["logging_configured"] = bool(pgmu_logger.handlers) and not pgmu_logger.propagate
    logger.info("smoke_started", extra={"mode": settings.mode})

    try:
        app = create_app(settings)
        checks["app_created"] = True
        checks["health_route_registered"] = any(getattr(r, "path", None) == "/health" for r in app.routes)
        health = build_health(settings)
        checks["health_status_ok"] = health.status == "ok"

        # Proves this machine's SQLite supports the schema (foreign keys, STRICT tables).
        conn = connect(IN_MEMORY)
        try:
            migrate(conn)
            checks["schema_migrates_in_memory"] = current_version(conn) == LATEST_VERSION
        finally:
            conn.close()
    except Exception as exc:  # report the type only; messages may echo input values
        report = {"status": "error", "checks": checks, "error_type": type(exc).__name__}
        return EXIT_CHECK_FAILED, report

    ok = all(checks.values())
    logger.info("smoke_finished", extra={"ok": ok})
    report = {
        "status": "ok" if ok else "error",
        "checks": checks,
        "database": {"sqlite_version": sqlite3.sqlite_version, "schema_version": LATEST_VERSION},
        "health": health.model_dump(),
    }
    return (EXIT_OK if ok else EXIT_CHECK_FAILED), report


def run_generate(config_path: Path | None) -> tuple[int, dict[str, Any]]:
    """Migrate the configured database and fill it with a deterministic synthetic dataset.

    Refuses to write into a database that already contains users. The report holds counts only,
    never fact values.
    """
    try:
        settings = load_settings(config_path)
    except ConfigError as exc:
        return EXIT_CONFIG_ERROR, {"status": "error", "failed_check": "config_loaded", "error": str(exc)}
    configure_logging(settings.logging.level, settings.logging.format)

    try:
        conn = connect(settings.paths.db_path)
    except DatabaseError as exc:
        return EXIT_CHECK_FAILED, {"status": "error", "error": str(exc)}
    try:
        migrate(conn)
        if count_users(conn) > 0:
            return EXIT_CHECK_FAILED, {
                "status": "error",
                "error": "database already contains users; choose another db_path or remove the file yourself",
                "database": str(settings.paths.db_path),
            }
        dataset = generate_dataset(settings.generator, settings.seed)
        run = store_dataset(conn, dataset)
        report: dict[str, Any] = {
            "status": "ok",
            "database": str(settings.paths.db_path),
            "schema_version": current_version(conn),
            "seed": run.seed,
            "run_id": run.run_id,
            "users": run.user_count,
            "facts": run.fact_count,
            "exposure_count_histogram": {str(k): v for k, v in exposure_histogram(dataset).items()},
        }
        return EXIT_OK, report
    except (GenerationError, RepositoryError, DatabaseError) as exc:
        return EXIT_CHECK_FAILED, {"status": "error", "error": str(exc)}
    except sqlite3.Error as exc:
        return EXIT_CHECK_FAILED, {"status": "error", "error_type": type(exc).__name__}
    finally:
        conn.close()


def run_ingest(config_path: Path | None) -> tuple[int, dict[str, Any]]:
    """Create documents, chunks and embeddings for the users in the configured database."""
    try:
        settings = load_settings(config_path)
    except ConfigError as exc:
        return EXIT_CONFIG_ERROR, {"status": "error", "error": str(exc)}
    configure_logging(settings.logging.level, settings.logging.format)
    if not settings.paths.db_path.is_file():
        return EXIT_CHECK_FAILED, {"status": "error", "error": "database not found; run 'generate' first"}
    conn = None
    try:
        conn = connect(settings.paths.db_path)
        migrate(conn)
        if count_users(conn) == 0:
            return EXIT_CHECK_FAILED, {"status": "error", "error": "database has no users; run 'generate' first"}
        if conn.execute("SELECT 1 FROM artifacts LIMIT 1").fetchone() is not None:
            return EXIT_CHECK_FAILED, {"status": "error", "error": "database already has artifacts"}
        embedder = build_embedder(settings)
        with transaction(conn):
            chunks = ingest_all(conn, embedder, settings.retrieval.facts_per_chunk)
        return EXIT_OK, {"status": "ok", "embedding_backend": embedder.model_name, "chunks": chunks}
    except (EmbeddingUnavailableError, RepositoryError, DatabaseError) as exc:
        return EXIT_CHECK_FAILED, {"status": "error", "error": str(exc)}
    except sqlite3.Error as exc:
        return EXIT_CHECK_FAILED, {"status": "error", "error_type": type(exc).__name__}
    finally:
        if conn is not None:
            conn.close()


def run_inspect(config_path: Path | None, user_id: str | None) -> tuple[int, dict[str, Any]]:
    """Ids, types and source ids only. Upgrades an older schema, but never creates a database."""
    try:
        settings = load_settings(config_path)
    except ConfigError as exc:
        return EXIT_CONFIG_ERROR, {"status": "error", "error": str(exc)}
    configure_logging(settings.logging.level, settings.logging.format)
    if not settings.paths.db_path.is_file():
        return EXIT_CHECK_FAILED, {"status": "error", "error": "database not found"}
    conn = None
    try:
        conn = connect(settings.paths.db_path)
        if current_version(conn) == 0:
            return EXIT_CHECK_FAILED, {"status": "error", "error": "not a PGMU database; run 'generate' first"}
        migrate(conn)  # no-op when current
        return EXIT_OK, {"status": "ok", **inspect_database(conn, user_id)}
    except (DatabaseError, sqlite3.Error) as exc:
        return EXIT_CHECK_FAILED, {"status": "error", "error_type": type(exc).__name__}
    finally:
        if conn is not None:
            conn.close()


def run_demo_command(config_path: Path | None) -> tuple[int, dict[str, Any]]:
    try:
        settings = load_settings(config_path)
    except ConfigError as exc:
        return EXIT_CONFIG_ERROR, {"status": "error", "error": str(exc)}
    configure_logging(settings.logging.level, settings.logging.format)
    try:
        return EXIT_OK, run_demo(settings)
    except (EmbeddingUnavailableError, GenerationError, RepositoryError, DatabaseError) as exc:
        return EXIT_CHECK_FAILED, {"status": "error", "error": str(exc)}


def run_deletion(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    """delete-fact, delete-user and deletion-status. Exit code 0 only for a completed request."""
    try:
        settings = load_settings(args.config)
    except ConfigError as exc:
        return EXIT_CONFIG_ERROR, {"status": "error", "error": str(exc)}
    configure_logging(settings.logging.level, settings.logging.format)
    if not settings.paths.db_path.is_file():
        return EXIT_CHECK_FAILED, {"status": "error", "error": "database not found"}
    conn = None
    try:
        conn = connect(settings.paths.db_path)
        migrate(conn)
        if args.command == "delete-fact":
            try:
                embedder = build_embedder(settings)
            except EmbeddingUnavailableError:
                embedder = None  # deletion must not depend on a model; re-indexing is reported as skipped
            report = delete_one_fact(conn, args.user, args.fact, embedder, settings.retrieval.facts_per_chunk)
        elif args.command == "delete-user":
            report = delete_user(conn, args.user)
        else:
            report = build_report(conn, args.request)
            if report is None:
                return EXIT_CHECK_FAILED, {"status": "error", "error": "unknown request id"}
        return (EXIT_OK if report["status"] == "completed" else EXIT_CHECK_FAILED), report
    except DeletionRejected as exc:
        return EXIT_CHECK_FAILED, {"status": "rejected", "error": str(exc)}
    except (RepositoryError, DatabaseError) as exc:
        return EXIT_CHECK_FAILED, {"status": "error", "error": str(exc)}
    except sqlite3.Error as exc:
        return EXIT_CHECK_FAILED, {"status": "error", "error_type": type(exc).__name__}
    finally:
        if conn is not None:
            conn.close()


def run_serve(config_path: Path | None) -> int:
    try:
        settings = load_settings(config_path)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    configure_logging(settings.logging.level, settings.logging.format)

    import uvicorn  # imported lazily so `smoke` stays light

    app = create_app(settings)
    # access_log is off: request lines can contain query strings with sensitive text.
    uvicorn.run(app, host=settings.api.host, port=settings.api.port, log_config=None, access_log=False)
    return EXIT_OK


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pgmu", description="PGMU research prototype (synthetic data only).")
    subcommands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("smoke", "load configuration, build the app, check health and schema; print a JSON report"),
        ("generate", "create the SQLite database and fill it with a deterministic synthetic dataset"),
        ("ingest", "create documents, chunks and embeddings for the generated users"),
        ("inspect", "list artifact and cache ids, types and source ids (no payloads)"),
        ("demo", "synthetic retrieval demonstration in a temporary database"),
        ("delete-fact", "delete one fact and everything derived from it"),
        ("delete-user", "delete everything registered for one user"),
        ("deletion-status", "show the value-free report of a deletion request"),
        ("serve", "run the local API on the configured loopback address"),
    ):
        sub = subcommands.add_parser(name, help=help_text)
        sub.add_argument("--config", type=Path, default=None, help="path to a YAML config (default: configs/default.yaml)")
        if name == "inspect":
            sub.add_argument("--user", default=None, help="show only this user id")
        if name in ("delete-fact", "delete-user"):
            sub.add_argument("--user", required=True, help="id of the requesting user")
        if name == "delete-fact":
            sub.add_argument("--fact", required=True, help="id of the fact to delete")
        if name == "deletion-status":
            sub.add_argument("--request", required=True, help="deletion request id")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "smoke":
        code, report = run_smoke(args.config)
        print(json.dumps(report, indent=2))
        return code
    if args.command == "generate":
        code, report = run_generate(args.config)
        print(json.dumps(report, indent=2))
        return code
    if args.command in ("delete-fact", "delete-user", "deletion-status"):
        code, report = run_deletion(args)
        print(json.dumps(report, indent=2))
        return code
    if args.command in ("ingest", "inspect", "demo"):
        if args.command == "ingest":
            code, report = run_ingest(args.config)
        elif args.command == "inspect":
            code, report = run_inspect(args.config, args.user)
        else:
            code, report = run_demo_command(args.config)
        print(json.dumps(report, indent=2))
        return code
    return run_serve(args.config)
