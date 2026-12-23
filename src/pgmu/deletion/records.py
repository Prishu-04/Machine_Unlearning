"""Deletion evidence: requests, manifest, component states, audit events, reports.

Only opaque ids, types, counts, timestamps and fixed status codes are written.
Callers of :func:`audit` pass integers or snake_case codes; anything else is rejected.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from typing import Any

_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

# Components outside what this prototype controls or checks.
NOT_COVERED = (
    "any external AI provider, service or copy made outside this application",
    "backups, filesystem snapshots, rollback-journal disk blocks, SSD remapped blocks",
    "operating-system memory, swap and hibernation files; other running processes",
    "terminal scrollback, shell history and files you exported yourself",
    "adapter files and model weights (no adapter manager is implemented)",
    "synthetic generator: its seed and configuration can regenerate the same values",
    "transformed or paraphrased copies (the residual check is exact-match only)",
)


def now() -> str:
    return datetime.now(UTC).isoformat()


def audit(conn: sqlite3.Connection, request_id: str | None, event_type: str, status: str, **metadata: int | str) -> None:
    for code in (event_type, status, *(v for v in metadata.values() if not isinstance(v, int))):
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            raise ValueError("audit fields must be integers or short codes")
    conn.execute(
        "INSERT INTO audit_events (request_id, event_type, status, timestamp, metadata_json) VALUES (?, ?, ?, ?, ?)",
        (request_id, event_type, status, now(), json.dumps(metadata, sort_keys=True)),
    )


def set_component(
    conn: sqlite3.Connection, request_id: str, component: str, status: str,
    error_code: str | None = None, required: bool = True,
) -> None:
    conn.execute(
        "INSERT INTO deletion_components (request_id, component, required, status, error_code, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (request_id, component) DO UPDATE SET "
        "status = excluded.status, error_code = excluded.error_code, updated_at = excluded.updated_at",
        (request_id, component, int(required), status, error_code, now()),
    )


def build_report(conn: sqlite3.Connection, request_id: str, already_completed: bool = False) -> dict[str, Any] | None:
    """Value-free status report, or None for an unknown request id."""
    request = conn.execute(
        "SELECT request_id, user_id, scope, fact_id, status, created_at, completed_at "
        "FROM deletion_requests WHERE request_id = ?",
        (request_id,),
    ).fetchone()
    if request is None:
        return None
    manifest = [
        dict(row)
        for row in conn.execute(
            "SELECT artifact_id, artifact_type, action, status, error_code FROM deletion_manifest "
            "WHERE request_id = ? ORDER BY artifact_type, artifact_id",
            (request_id,),
        )
    ]
    counts: dict[str, dict[str, int]] = {}
    for item in manifest:
        by_status = counts.setdefault(item["artifact_type"], {})
        by_status[item["status"]] = by_status.get(item["status"], 0) + 1
    components = [
        {**dict(row), "required": bool(row["required"])}
        for row in conn.execute(
            "SELECT component, required, status, error_code FROM deletion_components "
            "WHERE request_id = ? ORDER BY component",
            (request_id,),
        )
    ]
    return {
        **dict(request),
        "already_completed": already_completed,
        "manifest_counts": counts,
        "components": components,
        "manifest": manifest,
        "not_covered": list(NOT_COVERED),
    }
