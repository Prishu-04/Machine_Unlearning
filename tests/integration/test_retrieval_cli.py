from __future__ import annotations

import json

from pgmu.cli import main

CONFIG = """mode: B
seed: 7
generator: {users: 2, facts_per_user: 3}
"""


def _run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr().out
    return code, json.loads(out), out


def test_generate_ingest_inspect(write_config, tmp_path, monkeypatch, capsys):
    path = str(write_config(CONFIG))
    monkeypatch.chdir(tmp_path)
    assert _run(capsys, "inspect", "--config", path)[0] == 1
    assert not (tmp_path / "data").exists()  # inspect creates nothing
    assert _run(capsys, "ingest", "--config", path)[0] == 1
    assert _run(capsys, "generate", "--config", path)[0] == 0
    code, report, _ = _run(capsys, "ingest", "--config", path)
    assert code == 0 and report["chunks"] == 4
    assert _run(capsys, "ingest", "--config", path)[0] == 1
    code, report, out = _run(capsys, "inspect", "--config", path)
    assert code == 0 and len(report["users"]) == 2
    assert "CNRY-" not in out and "synthetic user" not in out


def test_demo_prints_counts_and_no_values(default_config, capsys):
    code, report, out = _run(capsys, "demo", "--config", str(default_config))
    assert code == 0
    assert report["own_fact_in_top1"] == "24/24" and report["cross_user_retrievals"] == "0/72"
    assert report["cache"]["second_call_from_cache"] is True
    assert "CNRY-" not in out


def test_real_backend_requires_a_model_id(write_config, capsys):
    path = str(write_config("mode: B\nretrieval: {backend: sentence_transformers}\n"))
    assert _run(capsys, "demo", "--config", path)[0] == 2


def test_inspect_upgrades_an_older_database(write_config, tmp_path, monkeypatch, capsys):
    from pgmu.db.connection import connect
    from pgmu.db.migrations import LATEST_VERSION, MIGRATIONS, current_version, migrate

    path = str(write_config(CONFIG))
    monkeypatch.chdir(tmp_path)
    conn = connect("data/pgmu.sqlite3")
    migrate(conn, MIGRATIONS[:4])
    conn.close()
    assert _run(capsys, "inspect", "--config", path)[0] == 0
    conn = connect("data/pgmu.sqlite3")
    assert current_version(conn) == LATEST_VERSION
    conn.close()
