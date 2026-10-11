"""Behavioral tests for the n8n-to-quote-core control bridge."""

from __future__ import annotations

from pathlib import Path
import http.client
import json
import sys
import threading

import pytest

from orchestrator.bridge import (
    BridgeConfig,
    JobManager,
    RequestValidationError,
    build_command,
    load_config,
    make_server,
    run,
)


def test_build_command_allowlists_operations_and_bounds_inputs(tmp_path: Path):
    assert build_command(
        "cycle", {"settleMinutes": 12.5}, repo=tmp_path, python="/python"
    ) == [
        "/python",
        str(tmp_path / "worker" / "live_watch.py"),
        "--cycle-once",
        "--settle",
        "12.5",
    ]
    assert build_command("force-deliver", {}, repo=tmp_path, python="/python") == [
        "/python",
        str(tmp_path / "worker" / "live_watch.py"),
        "--deliver-now",
    ]
    assert build_command("coverage", {}, repo=tmp_path, python="/python") == [
        "/python",
        str(tmp_path / "worker" / "live_watch.py"),
        "--coverage",
    ]

    with pytest.raises(RequestValidationError):
        build_command("../../bin/sh", {}, repo=tmp_path, python="/python")
    with pytest.raises(RequestValidationError):
        build_command("cycle", {"settleMinutes": -1}, repo=tmp_path, python="/python")
    with pytest.raises(RequestValidationError):
        build_command("cycle", {"settleMinutes": True}, repo=tmp_path, python="/python")
    with pytest.raises(RequestValidationError):
        build_command("force-deliver", {"unexpected": "value"}, repo=tmp_path, python="/python")


def test_submit_is_idempotent_and_refuses_overlapping_state_mutation(tmp_path: Path):
    manager = JobManager(
        database=tmp_path / "jobs.sqlite3",
        logs=tmp_path / "logs",
        repo=tmp_path,
        python="/python",
        start_jobs=False,
    )

    first = manager.submit("cycle", {}, "cycle:2026-09-14T23:25Z")
    replay = manager.submit("cycle", {}, "cycle:2026-09-14T23:25Z")
    overlap = manager.submit("force-deliver", {}, "manual:second")

    assert first["accepted"] is True
    assert first["idempotent"] is False
    assert replay["accepted"] is True
    assert replay["idempotent"] is True
    assert replay["job"]["id"] == first["job"]["id"]
    assert overlap == {
        "accepted": False,
        "idempotent": False,
        "reason": "busy",
        "activeJob": first["job"],
    }


def test_idempotency_key_reuse_with_different_request_is_rejected(tmp_path: Path):
    manager = JobManager(
        database=tmp_path / "jobs.sqlite3",
        logs=tmp_path / "logs",
        repo=tmp_path,
        python="/python",
        start_jobs=False,
    )
    manager.submit("cycle", {"settleMinutes": 20}, "cycle:same-key")

    with pytest.raises(RequestValidationError, match="idempotency conflict"):
        manager.submit("cycle", {"settleMinutes": 21}, "cycle:same-key")


def test_runner_records_exit_status_and_bounded_output(tmp_path: Path):
    worker = tmp_path / "worker"
    worker.mkdir()
    (worker / "live_watch.py").write_text(
        "print('cycle-complete')\n", encoding="utf-8"
    )
    manager = JobManager(
        database=tmp_path / "jobs.sqlite3",
        logs=tmp_path / "logs",
        repo=tmp_path,
        python=sys.executable,
    )

    submitted = manager.submit("cycle", {"settleMinutes": 0}, "cycle:test-run")
    finished = manager.wait(submitted["job"]["id"], timeout=5)

    assert finished["status"] == "succeeded"
    assert finished["exitCode"] == 0
    assert finished["pid"] > 0
    assert finished["outputTail"].strip() == "cycle-complete"


def test_startup_marks_abandoned_jobs_interrupted(tmp_path: Path):
    first = JobManager(
        database=tmp_path / "jobs.sqlite3",
        logs=tmp_path / "logs",
        repo=tmp_path,
        start_jobs=False,
    )
    submitted = first.submit("cycle", {}, "cycle:abandoned")

    restarted = JobManager(
        database=tmp_path / "jobs.sqlite3",
        logs=tmp_path / "logs",
        repo=tmp_path,
        start_jobs=False,
    )

    recovered = restarted.get(submitted["job"]["id"])
    assert recovered["status"] == "interrupted"
    assert recovered["finishedAt"] is not None
    assert recovered["error"] == "bridge restarted before job completion"


def test_http_api_requires_bearer_auth_and_accepts_valid_job(tmp_path: Path):
    manager = JobManager(
        database=tmp_path / "jobs.sqlite3",
        logs=tmp_path / "logs",
        repo=tmp_path,
        start_jobs=False,
    )
    token = "t" * 48
    server = make_server(manager, token=token, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address

    try:
        body = json.dumps(
            {
                "operation": "cycle",
                "args": {"settleMinutes": 0},
                "idempotencyKey": "cycle:http-test",
            }
        )
        unauthorized = http.client.HTTPConnection(host, port, timeout=2)
        unauthorized.request(
            "POST", "/v1/jobs", body=body, headers={"Content-Type": "application/json"}
        )
        denied = unauthorized.getresponse()
        denied_payload = json.loads(denied.read())
        unauthorized.close()

        authorized = http.client.HTTPConnection(host, port, timeout=2)
        authorized.request(
            "POST",
            "/v1/jobs",
            body=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        accepted = authorized.getresponse()
        accepted_payload = json.loads(accepted.read())
        authorized.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert denied.status == 401
    assert denied_payload == {"error": "unauthorized"}
    assert accepted.status == 202
    assert accepted_payload["accepted"] is True
    assert accepted_payload["job"]["operation"] == "cycle"


def test_health_endpoint_is_public_and_reports_active_job_count(tmp_path: Path):
    manager = JobManager(
        database=tmp_path / "jobs.sqlite3",
        logs=tmp_path / "logs",
        repo=tmp_path,
        start_jobs=False,
    )
    manager.submit("cycle", {}, "cycle:health-test")
    server = make_server(manager, token="h" * 48, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        connection = http.client.HTTPConnection(host, port, timeout=2)
        connection.request("GET", "/healthz")
        response = connection.getresponse()
        payload = json.loads(response.read())
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status == 200
    assert payload == {"activeJobs": 1, "service": "quote-core", "status": "ok"}


def test_job_status_endpoint_is_private_and_returns_the_exact_job(tmp_path: Path):
    manager = JobManager(
        database=tmp_path / "jobs.sqlite3",
        logs=tmp_path / "logs",
        repo=tmp_path,
        start_jobs=False,
    )
    submitted = manager.submit("coverage", {}, "coverage:status-test")
    job_id = submitted["job"]["id"]
    token = "s" * 48
    server = make_server(manager, token=token, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        denied_connection = http.client.HTTPConnection(host, port, timeout=2)
        denied_connection.request("GET", f"/v1/jobs/{job_id}")
        denied = denied_connection.getresponse()
        denied.read()
        denied_connection.close()

        connection = http.client.HTTPConnection(host, port, timeout=2)
        connection.request(
            "GET",
            f"/v1/jobs/{job_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        response = connection.getresponse()
        payload = json.loads(response.read())
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert denied.status == 401
    assert response.status == 200
    assert payload["id"] == job_id
    assert payload["operation"] == "coverage"
    assert payload["status"] == "queued"


def test_job_list_endpoint_is_private_and_bounded(tmp_path: Path):
    manager = JobManager(
        database=tmp_path / "jobs.sqlite3",
        logs=tmp_path / "logs",
        repo=tmp_path,
        start_jobs=False,
    )
    submitted = manager.submit("cycle", {}, "cycle:list-test")
    token = "l" * 48
    server = make_server(manager, token=token, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        connection = http.client.HTTPConnection(host, port, timeout=2)
        connection.request(
            "GET",
            "/v1/jobs?limit=1",
            headers={"Authorization": f"Bearer {token}"},
        )
        response = connection.getresponse()
        payload = json.loads(response.read())
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert response.status == 200
    assert payload == {"jobs": [submitted["job"]]}


def test_load_config_requires_a_long_secret_and_uses_the_data_volume(
    tmp_path: Path, monkeypatch
):
    monkeypatch.delenv("QUOTE_CORE_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="QUOTE_CORE_TOKEN"):
        load_config()

    monkeypatch.setenv("QUOTE_CORE_TOKEN", "c" * 48)
    monkeypatch.setenv("VQD_DATA_DIR", str(tmp_path / "vqd-data"))
    monkeypatch.setenv("QUOTE_CORE_HOST", "127.0.0.1")
    monkeypatch.setenv("QUOTE_CORE_PORT", "9182")
    config = load_config()

    assert config.host == "127.0.0.1"
    assert config.port == 9182
    assert config.database == tmp_path / "vqd-data" / "orchestrator" / "jobs.sqlite3"
    assert config.logs == tmp_path / "vqd-data" / "orchestrator" / "logs"
    assert "c" * 48 not in repr(config)


def test_run_serves_then_closes_the_server_and_job_manager(tmp_path: Path):
    events = []

    class FakeManager:
        def shutdown(self):
            events.append("manager-shutdown")

    class FakeServer:
        def serve_forever(self):
            events.append("serve")

        def server_close(self):
            events.append("server-close")

    def manager_factory(**kwargs):
        assert kwargs["database"] == tmp_path / "jobs.sqlite3"
        assert kwargs["logs"] == tmp_path / "logs"
        return FakeManager()

    def server_factory(manager, **kwargs):
        assert isinstance(manager, FakeManager)
        assert kwargs == {"token": "r" * 48, "host": "127.0.0.1", "port": 9010}
        return FakeServer()

    config = BridgeConfig(
        token="r" * 48,
        host="127.0.0.1",
        port=9010,
        repo=tmp_path,
        database=tmp_path / "jobs.sqlite3",
        logs=tmp_path / "logs",
        python=sys.executable,
    )

    assert run(config, manager_factory=manager_factory, server_factory=server_factory) == 0
    assert events == ["serve", "manager-shutdown", "server-close"]

