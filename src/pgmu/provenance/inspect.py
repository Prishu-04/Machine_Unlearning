"""Value-free view of what is registered: ids, types, statuses and source ids only."""

from __future__ import annotations

import sqlite3
from typing import Any


def inspect_database(conn: sqlite3.Connection, user_id: str | None = None) -> dict[str, Any]:
    """Never selects questions, values, text, vectors, cache keys or responses."""
    where, params = ("WHERE user_id = ?", (user_id,)) if user_id else ("", ())
    users = [r[0] for r in conn.execute(f"SELECT user_id FROM users {where} ORDER BY user_id", params)]
    report = []
    for uid in users:
        artifacts = [
            {
                "artifact_id": row["artifact_id"],
                "type": row["artifact_type"],
                "status": row["status"],
                "source_fact_ids": [
                    r[0]
                    for r in conn.execute(
                        "SELECT source_fact_id FROM artifact_sources WHERE artifact_id = ? AND user_id = ? ORDER BY 1",
                        (row["artifact_id"], uid),
                    )
                ],
            }
            for row in conn.execute(
                "SELECT artifact_id, artifact_type, status FROM artifacts WHERE user_id = ? "
                "ORDER BY artifact_type, created_at, artifact_id",
                (uid,),
            ).fetchall()
        ]
        cache = [
            {
                "cache_id": row["cache_id"],
                "status": row["status"],
                "source_fact_ids": [
                    r[0]
                    for r in conn.execute(
                        "SELECT source_fact_id FROM cache_sources WHERE cache_id = ? AND user_id = ? ORDER BY 1",
                        (row["cache_id"], uid),
                    )
                ],
            }
            for row in conn.execute(
                "SELECT cache_id, status FROM cache_entries WHERE user_id = ? ORDER BY created_at, cache_id", (uid,)
            ).fetchall()
        ]
        report.append(
            {
                "user_id": uid,
                "fact_ids": [r[0] for r in conn.execute("SELECT fact_id FROM facts WHERE user_id = ? ORDER BY 1", (uid,))],
                "artifacts": artifacts,
                "cache_entries": cache,
            }
        )
    return {"users": report}
