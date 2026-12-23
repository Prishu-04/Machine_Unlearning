from __future__ import annotations

import json
import pkgutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import pgmu
from pgmu.api.app import COMPONENT_STATUS, create_app
from pgmu.core.config import load_settings


def _module_names() -> list[str]:
    names = ["pgmu"]
    names += [m.name for m in pkgutil.walk_packages(pgmu.__path__, prefix="pgmu.")]
    return sorted(names)


def test_app_starts_and_health_endpoint_reports_status(default_config: Path) -> None:
    settings = load_settings(default_config)
    with TestClient(create_app(settings)) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == pgmu.__version__
    assert body["mode"] == "B"
    assert body["adapter_training_enabled"] is False
    assert body["components"] == COMPONENT_STATUS
    assert body["components"]["deletion"].startswith("PARTIAL")


def test_unknown_route_returns_404(default_config: Path) -> None:
    with TestClient(create_app(load_settings(default_config))) as client:
        assert client.get("/facts").status_code == 404


def test_smoke_command_succeeds_with_default_config(repo_root: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "pgmu", "smoke"], cwd=repo_root, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["status"] == "ok"
    assert all(report["checks"].values())
    assert set(report["checks"]) == {
        "config_loaded", "logging_configured", "app_created", "health_route_registered", "health_status_ok",
        "schema_migrates_in_memory",
    }
    assert report["database"]["schema_version"] >= 4
    assert report["health"]["components"]["verification"] == "NOT IMPLEMENTED"


def test_smoke_command_reports_invalid_configuration_without_traceback(write_config, repo_root: Path) -> None:
    config = write_config("mode: C\napi:\n  port: 99999\n")
    done = subprocess.run(
        [sys.executable, "-m", "pgmu", "smoke", "--config", str(config)],
        cwd=repo_root, capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 2
    report = json.loads(done.stdout)
    assert report["status"] == "error"
    assert report["failed_check"] == "config_loaded"
    assert "api.port" in report["error"]
    assert "Traceback" not in done.stderr


def test_smoke_command_reports_missing_config(tmp_path: Path, repo_root: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "pgmu", "smoke", "--config", str(tmp_path / "missing.yaml")],
        cwd=repo_root, capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 2
    assert "not found" in json.loads(done.stdout)["error"]


def test_unknown_command_is_rejected(repo_root: Path) -> None:
    done = subprocess.run([sys.executable, "-m", "pgmu", "bogus"], cwd=repo_root, capture_output=True, text=True, timeout=60)
    assert done.returncode == 2


@pytest.mark.parametrize("module", _module_names())
def test_every_module_imports_in_a_fresh_interpreter(module: str) -> None:
    """Importing each module alone catches circular imports that depend on import order."""
    done = subprocess.run([sys.executable, "-E", "-P", "-c", f"import {module}"], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_serve_command_starts_and_answers_health(write_config, repo_root: Path) -> None:
    port = _free_port()
    config = write_config(f"mode: C\napi:\n  host: 127.0.0.1\n  port: {port}\n")
    proc = subprocess.Popen(
        [sys.executable, "-m", "pgmu", "serve", "--config", str(config)],
        cwd=repo_root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        body = None
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and body is None:
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
                    body = json.loads(resp.read())
            except (urllib.error.URLError, ConnectionError, OSError):
                time.sleep(0.3)
        assert body is not None, "server did not answer /health (exit code: %r)" % proc.poll()
        assert body["status"] == "ok"
        assert body["mode"] == "C"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()
