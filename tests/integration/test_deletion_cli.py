"""Deletion through the CLI, each step in a new process (restart check)."""

from __future__ import annotations

import json
import subprocess
import sys

CONFIG = "mode: B\nseed: 7\ngenerator: {users: 2, facts_per_user: 3}\n"


def test_delete_then_restart(write_config, tmp_path):
    config = str(write_config(CONFIG))

    def run(*args):
        done = subprocess.run(
            [sys.executable, "-m", "pgmu", *args, "--config", config],
            cwd=tmp_path, capture_output=True, text=True, timeout=120,
        )
        assert "CNRY-" not in done.stdout + done.stderr
        return done.returncode, json.loads(done.stdout)

    assert run("generate")[0] == 0 and run("ingest")[0] == 0
    first, second = run("inspect")[1]["users"]
    uid, fact_id = first["user_id"], first["fact_ids"][0]

    assert run("delete-fact", "--user", second["user_id"], "--fact", fact_id)[1]["status"] == "rejected"
    code, report = run("delete-fact", "--user", uid, "--fact", fact_id)
    assert code == 0 and report["status"] == "completed"
    after = run("inspect")[1]["users"]
    assert fact_id not in json.dumps(after)
    assert next(u for u in after if u["user_id"] == second["user_id"]) == second
    assert run("deletion-status", "--request", report["request_id"])[1]["status"] == "completed"
    assert run("delete-user", "--user", uid)[0] == 0
    assert [u["user_id"] for u in run("inspect")[1]["users"]] == [second["user_id"]]
