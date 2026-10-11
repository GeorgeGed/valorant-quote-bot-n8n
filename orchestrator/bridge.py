"""Authenticated, allowlisted control surface used by n8n.

The quote engine remains the authority for attribution, editorial filtering,
rendering, publication, notifications, and process cleanup. This module only
turns a closed set of orchestration requests into argv arrays; it never accepts
shell fragments.
"""

from __future__ import annotations

import hmac
import json
import math
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit


class RequestValidationError(ValueError):
    """A control request was malformed or outside the allowed contract."""


@dataclass(frozen=True)
class BridgeConfig:
    token: str = field(repr=False)
    host: str = "0.0.0.0"
    port: int = 8090
    repo: Path = Path(__file__).resolve().parents[1]
    database: Path = Path("/data/vqd-data/orchestrator/jobs.sqlite3")
    logs: Path = Path("/data/vqd-data/orchestrator/logs")
    python: str = sys.executable


def load_config() -> BridgeConfig:
    token = os.environ.get("QUOTE_CORE_TOKEN", "")
    if len(token) < 32:
        raise RuntimeError("QUOTE_CORE_TOKEN must be at least 32 characters")
    host = os.environ.get("QUOTE_CORE_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("QUOTE_CORE_PORT", "8090"))
    except ValueError as exc:
        raise RuntimeError("QUOTE_CORE_PORT must be an integer") from exc
    if not 1 <= port <= 65535:
        raise RuntimeError("QUOTE_CORE_PORT must be between 1 and 65535")
    data = Path(os.environ.get("VQD_DATA_DIR", "/data/vqd-data")).expanduser().resolve()
    repo = Path(
        os.environ.get("VQD_REPO_DIR", str(Path(__file__).resolve().parents[1]))
    ).expanduser().resolve()
    return BridgeConfig(
        token=token,
        host=host,
        port=port,
        repo=repo,
        database=data / "orchestrator" / "jobs.sqlite3",
        logs=data / "orchestrator" / "logs",
        python=os.environ.get("VQD_PYTHON", sys.executable),
    )


def _require_no_args(args: dict[str, Any]) -> None:
    if args:
        raise RequestValidationError("this operation accepts no arguments")


def build_command(
    operation: str,
    args: dict[str, Any] | None,
    *,
    repo: Path,
    python: str = sys.executable,
) -> list[str]:
    """Build an argv-only command for an allowlisted quote operation."""
    if not isinstance(operation, str) or not isinstance(args or {}, dict):
        raise RequestValidationError("operation and args must be objects")
    values = args or {}
    watcher = str(repo / "worker" / "live_watch.py")

    if operation == "cycle":
        unexpected = set(values) - {"settleMinutes"}
        if unexpected:
            raise RequestValidationError("unexpected cycle arguments")
        settle = values.get("settleMinutes", 20)
        if (
            isinstance(settle, bool)
            or not isinstance(settle, (int, float))
            or not math.isfinite(float(settle))
            or not 0 <= float(settle) <= 120
        ):
            raise RequestValidationError("settleMinutes must be between 0 and 120")
        rendered = str(int(settle)) if float(settle).is_integer() else str(float(settle))
        return [python, watcher, "--cycle-once", "--settle", rendered]

    if operation == "force-deliver":
        _require_no_args(values)
        return [python, watcher, "--deliver-now"]

    if operation == "coverage":
        _require_no_args(values)
        return [python, watcher, "--coverage"]

    raise RequestValidationError("operation is not allowlisted")


_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{7,159}$")
_ACTIVE_STATUSES = ("queued", "running")


class JobManager:
    """Durable single-flight job ledger for n8n submissions."""

    def __init__(
        self,
        *,
        database: Path,
        logs: Path,
        repo: Path,
        python: str = sys.executable,
        start_jobs: bool = True,
    ) -> None:
        self.database = database
        self.logs = logs
        self.repo = repo
        self.python = python
        self.start_jobs = start_jobs
        self._lock = threading.Lock()
        self._threads: dict[str, threading.Thread] = {}
        self._processes: dict[str, subprocess.Popen[bytes]] = {}
        self._shutdown = False
        database.parent.mkdir(parents=True, exist_ok=True)
        logs.mkdir(parents=True, exist_ok=True)
        self._initialize()
        self._recover_abandoned()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    operation TEXT NOT NULL,
                    args_json TEXT NOT NULL,
                    command_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN ('queued', 'running', 'succeeded', 'failed', 'interrupted')
                    ),
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    exit_code INTEGER,
                    pid INTEGER,
                    log_path TEXT NOT NULL,
                    error TEXT
                )
                """
            )

    def _recover_abandoned(self) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE jobs SET status = 'interrupted', finished_at = ?, "
                "error = 'bridge restarted before job completion' "
                "WHERE status IN ('queued', 'running')",
                (datetime.now(timezone.utc).isoformat(),),
            )

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "idempotencyKey": row["idempotency_key"],
            "operation": row["operation"],
            "args": json.loads(row["args_json"]),
            "status": row["status"],
            "createdAt": row["created_at"],
            "startedAt": row["started_at"],
            "finishedAt": row["finished_at"],
            "exitCode": row["exit_code"],
            "pid": row["pid"],
            "logPath": row["log_path"],
            "error": row["error"],
        }

    def submit(
        self,
        operation: str,
        args: dict[str, Any] | None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY_RE.fullmatch(
            idempotency_key
        ):
            raise RequestValidationError("invalid idempotencyKey")
        values = args or {}
        command = build_command(
            operation, values, repo=self.repo, python=self.python
        )
        args_json = json.dumps(values, sort_keys=True, separators=(",", ":"))
        created_at = datetime.now(timezone.utc).isoformat()
        job_id = uuid.uuid4().hex
        log_path = str(self.logs / f"{job_id}.log")

        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM jobs WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                if (
                    existing["operation"] != operation
                    or existing["args_json"] != args_json
                ):
                    raise RequestValidationError("idempotency conflict")
                return {
                    "accepted": True,
                    "idempotent": True,
                    "job": self._row(existing),
                }
            active = connection.execute(
                "SELECT * FROM jobs WHERE status IN (?, ?) "
                "ORDER BY created_at LIMIT 1",
                _ACTIVE_STATUSES,
            ).fetchone()
            if active is not None:
                return {
                    "accepted": False,
                    "idempotent": False,
                    "reason": "busy",
                    "activeJob": self._row(active),
                }
            connection.execute(
                """
                INSERT INTO jobs (
                    id, idempotency_key, operation, args_json, command_json,
                    status, created_at, log_path
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (
                    job_id,
                    idempotency_key,
                    operation,
                    args_json,
                    json.dumps(command, separators=(",", ":")),
                    created_at,
                    log_path,
                ),
            )
            row = connection.execute(
                "SELECT * FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()

        job = self._row(row)
        if self.start_jobs:
            self._start(job_id)
        return {"accepted": True, "idempotent": False, "job": job}

    def _start(self, job_id: str) -> None:
        thread = threading.Thread(
            target=self._run,
            args=(job_id,),
            name=f"quote-job-{job_id[:8]}",
            daemon=False,
        )
        with self._lock:
            if self._shutdown:
                raise RuntimeError("job manager is shutting down")
            self._threads[job_id] = thread
        thread.start()

    def _run(self, job_id: str) -> None:
        process: subprocess.Popen[bytes] | None = None
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT command_json, log_path FROM jobs WHERE id = ?", (job_id,)
                ).fetchone()
            if row is None:
                return
            command = json.loads(row["command_json"])
            log_path = Path(row["log_path"])
            log_path.parent.mkdir(parents=True, exist_ok=True)
            started_at = datetime.now(timezone.utc).isoformat()
            with log_path.open("wb") as output:
                process = subprocess.Popen(
                    command,
                    cwd=self.repo,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    env=os.environ.copy(),
                    start_new_session=True,
                )
                with self._lock:
                    self._processes[job_id] = process
                with self._connect() as connection:
                    connection.execute(
                        "UPDATE jobs SET status = 'running', started_at = ?, pid = ? "
                        "WHERE id = ? AND status = 'queued'",
                        (started_at, process.pid, job_id),
                    )
                exit_code = process.wait()
            status = "succeeded" if exit_code == 0 else "failed"
            with self._connect() as connection:
                connection.execute(
                    "UPDATE jobs SET status = ?, finished_at = ?, exit_code = ? "
                    "WHERE id = ?",
                    (
                        status,
                        datetime.now(timezone.utc).isoformat(),
                        exit_code,
                        job_id,
                    ),
                )
        except BaseException as exc:  # a failed runner must become visible
            if process is not None and process.poll() is None:
                self._terminate_process(process)
            with self._connect() as connection:
                connection.execute(
                    "UPDATE jobs SET status = 'failed', finished_at = ?, error = ? "
                    "WHERE id = ?",
                    (
                        datetime.now(timezone.utc).isoformat(),
                        f"{type(exc).__name__}: {exc}"[:1000],
                        job_id,
                    ),
                )
        finally:
            with self._lock:
                self._processes.pop(job_id, None)
                self._threads.pop(job_id, None)

    @staticmethod
    def _terminate_process(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)

    def get(self, job_id: str, *, output_bytes: int = 16384) -> dict[str, Any]:
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise RequestValidationError("invalid job id")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        job = self._row(row)
        log_path = Path(row["log_path"])
        tail = b""
        if log_path.is_file():
            size = log_path.stat().st_size
            with log_path.open("rb") as handle:
                handle.seek(max(0, size - max(1, min(output_bytes, 65536))))
                tail = handle.read()
        job["outputTail"] = tail.decode("utf-8", errors="replace")
        return job

    def wait(self, job_id: str, *, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + max(0, timeout)
        while True:
            job = self.get(job_id)
            if job["status"] not in _ACTIVE_STATUSES:
                return job
            if time.monotonic() >= deadline:
                raise TimeoutError(job_id)
            time.sleep(0.01)

    def list_jobs(self, *, limit: int = 20) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise RequestValidationError("limit must be between 1 and 100")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row(row) for row in rows]

    def active_count(self) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM jobs WHERE status IN (?, ?)",
                _ACTIVE_STATUSES,
            ).fetchone()
        return int(row["count"])

    def shutdown(self) -> None:
        with self._lock:
            self._shutdown = True
            processes = list(self._processes.values())
            threads = list(self._threads.values())
        for process in processes:
            self._terminate_process(process)
        for thread in threads:
            thread.join(timeout=15)


def make_server(
    manager: JobManager,
    *,
    token: str,
    host: str = "0.0.0.0",
    port: int = 8090,
) -> ThreadingHTTPServer:
    """Create the private, bearer-authenticated bridge HTTP server."""
    if not isinstance(token, str) or len(token) < 32:
        raise ValueError("QUOTE_CORE_TOKEN must be at least 32 characters")

    class ControlHandler(BaseHTTPRequestHandler):
        server_version = "QuoteCore"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:
            # Request paths and status codes are useful; headers/bodies are never logged.
            sys.stderr.write("quote-core: " + (format % args) + "\n")

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            encoded = json.dumps(
                payload, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(encoded)

        def _authorized(self) -> bool:
            expected = f"Bearer {token}"
            supplied = self.headers.get("Authorization", "")
            return hmac.compare_digest(supplied.encode(), expected.encode())

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            parsed = urlsplit(self.path)
            if parsed.path == "/healthz" and not parsed.query:
                self._send_json(
                    200,
                    {
                        "activeJobs": manager.active_count(),
                        "service": "quote-core",
                        "status": "ok",
                    },
                )
                return
            if parsed.path == "/v1/jobs":
                if not self._authorized():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                try:
                    query = parse_qs(parsed.query, strict_parsing=True) if parsed.query else {}
                    if set(query) - {"limit"} or any(len(values) != 1 for values in query.values()):
                        raise RequestValidationError("invalid jobs query")
                    limit = int(query.get("limit", ["20"])[0])
                    jobs = manager.list_jobs(limit=limit)
                except (RequestValidationError, ValueError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self._send_json(200, {"jobs": jobs})
                return
            if parsed.path.startswith("/v1/jobs/") and not parsed.query:
                if not self._authorized():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                job_id = parsed.path.removeprefix("/v1/jobs/")
                try:
                    job = manager.get(job_id)
                except RequestValidationError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except KeyError:
                    self._send_json(404, {"error": "job not found"})
                    return
                self._send_json(200, job)
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            if self.path != "/v1/jobs":
                self._send_json(404, {"error": "not found"})
                return
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            try:
                length_text = self.headers.get("Content-Length")
                if length_text is None:
                    raise RequestValidationError("Content-Length is required")
                length = int(length_text)
                if length < 0 or length > 65536:
                    raise RequestValidationError("request body is too large")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict) or set(payload) != {
                    "operation",
                    "args",
                    "idempotencyKey",
                }:
                    raise RequestValidationError("invalid job request")
                result = manager.submit(
                    payload["operation"],
                    payload["args"],
                    payload["idempotencyKey"],
                )
            except (RequestValidationError, ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": str(exc)})
                return
            self._send_json(202 if result["accepted"] else 409, result)

    return ThreadingHTTPServer((host, port), ControlHandler)


def run(
    config: BridgeConfig,
    *,
    manager_factory: Any = JobManager,
    server_factory: Any = make_server,
) -> int:
    """Run the bridge until interrupted and close every owned resource."""
    manager = manager_factory(
        database=config.database,
        logs=config.logs,
        repo=config.repo,
        python=config.python,
    )
    server = server_factory(
        manager,
        token=config.token,
        host=config.host,
        port=config.port,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        manager.shutdown()
        server.server_close()
    return 0


def main() -> int:
    return run(load_config())


if __name__ == "__main__":
    raise SystemExit(main())

