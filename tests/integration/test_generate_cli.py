from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from pgmu.db.connection import connect
from pgmu.db.migrations import LATEST_VERSION, current_version
from pgmu.storage.repositories import count_facts, count_users

SMALL_CONFIG = """\
mode: C
seed: 7
paths:
  db_path: data/cli_test.sqlite3
generator:
  users: 2
  facts_per_user: 3
  exposure_counts: [1, 3, 5]
"""


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "pgmu", *args], cwd=cwd, capture_output=True, text=True, timeout=120)


def test_generate_creates_database_with_expected_counts_and_no_values_in_output(write_config, tmp_path: Path) -> None:
    config = write_config(SMALL_CONFIG)
    workdir = tmp_path / "work"
    workdir.mkdir()
    done = _run(["generate", "--config", str(config)], workdir)
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["status"] == "ok"
    assert (report["users"], report["facts"], report["seed"]) == (2, 6, 7)
    assert report["schema_version"] == LATEST_VERSION
    assert report["exposure_count_histogram"] == {"1": 2, "3": 2, "5": 2}

    database = workdir / "data" / "cli_test.sqlite3"
    assert database.is_file()
    conn = connect(database)
    try:
        assert current_version(conn) == LATEST_VERSION
        assert (count_users(conn), count_facts(conn)) == (2, 6)
        values = [row[0] for row in conn.execute("SELECT value FROM facts")]
        questions = [row[0] for row in conn.execute("SELECT question FROM facts")]
    finally:
        conn.close()
    assert len(values) == 6
    for text in (done.stdout, done.stderr):  # neither the report nor the logs may contain fact data
        assert not any(value in text for value in values)
        assert not any(question in text for question in questions)


def test_generate_is_reproducible_across_runs_with_the_same_seed(write_config, tmp_path: Path) -> None:
    config = write_config(SMALL_CONFIG)
    values_by_run: list[list[str]] = []
    for name in ("run_a", "run_b"):
        workdir = tmp_path / name
        workdir.mkdir()
        assert _run(["generate", "--config", str(config)], workdir).returncode == 0
        conn = connect(workdir / "data" / "cli_test.sqlite3")
        try:
            values_by_run.append([row[0] for row in conn.execute("SELECT value FROM facts ORDER BY fact_id")])
        finally:
            conn.close()
    assert values_by_run[0] == values_by_run[1]


def test_generate_refuses_to_write_into_a_populated_database(write_config, tmp_path: Path) -> None:
    config = write_config(SMALL_CONFIG)
    workdir = tmp_path / "work"
    workdir.mkdir()
    assert _run(["generate", "--config", str(config)], workdir).returncode == 0
    second = _run(["generate", "--config", str(config)], workdir)
    assert second.returncode == 1
    assert "already contains users" in json.loads(second.stdout)["error"]
    conn = connect(workdir / "data" / "cli_test.sqlite3")
    try:
        assert count_users(conn) == 2  # unchanged
    finally:
        conn.close()


def test_generate_reports_invalid_configuration(write_config, tmp_path: Path) -> None:
    config = write_config("mode: C\ngenerator:\n  users: 0\n")
    done = _run(["generate", "--config", str(config)], tmp_path)
    assert done.returncode == 2
    assert "generator.users" in json.loads(done.stdout)["error"]
    assert not (tmp_path / "data").exists()  # nothing was created


def test_sample_config_in_the_repository_is_valid(repo_root: Path, tmp_path: Path) -> None:
    done = _run(["generate", "--config", str(repo_root / "configs" / "dataset_small.yaml")], tmp_path)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["facts"] == 6
