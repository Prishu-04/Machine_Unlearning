"""Command-line entry point: ``python -m pgmu smoke | generate | serve``."""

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
from pgmu.db.connection import IN_MEMORY, connect
from pgmu.db.errors import DatabaseError, RepositoryError
from pgmu.db.migrations import LATEST_VERSION, current_version, migrate
from pgmu.generation.synthetic import GenerationError, exposure_histogram, generate_dataset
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
        ("serve", "run the local API on the configured loopback address"),
    ):
        sub = subcommands.add_parser(name, help=help_text)
        sub.add_argument("--config", type=Path, default=None, help="path to a YAML config (default: configs/default.yaml)")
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
    return run_serve(args.config)
