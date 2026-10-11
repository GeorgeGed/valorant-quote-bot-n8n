"""Authenticated dashboard client.

The dashboard is the source of truth for streamers, VOD state, run statistics,
and house style. Transient failures retry with exponential backoff and jitter;
a failed ingest never marks a VOD complete.
"""

from __future__ import annotations

import logging
import random
import time

import requests

log = logging.getLogger("vqd.dashboard")

RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class DashboardError(RuntimeError):
    """Dashboard call failed after retries."""


class DashboardClient:
    def __init__(self, base_url: str, secret: str, timeout: int = 60):
        if not secret:
            raise DashboardError("DASHBOARD_INGEST_SECRET is not configured")
        self.base_url = base_url.rstrip("/")
        self._secret = secret
        self._timeout = timeout
        self._session = requests.Session()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._secret}",
            "Content-Type": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        json_body: dict | None = None,
        max_retries: int = 4,
        allow_status: tuple[int, ...] = (),
    ) -> tuple[int, dict]:
        url = f"{self.base_url}{path}"
        last_error = "unknown"

        for attempt in range(max_retries):
            try:
                resp = self._session.request(
                    method,
                    url,
                    json=json_body,
                    headers=self._headers(),
                    timeout=self._timeout,
                )
            except requests.RequestException as exc:
                last_error = type(exc).__name__
                self._sleep(attempt)
                continue

            if resp.status_code in allow_status:
                return resp.status_code, self._json(resp)
            if resp.status_code in RETRYABLE_STATUS:
                last_error = f"HTTP {resp.status_code}"
                self._sleep(attempt)
                continue
            if resp.status_code >= 400:
                # 401/400 are permanent: retrying cannot fix a bad secret or body.
                raise DashboardError(f"{method} {path} failed with HTTP {resp.status_code}")
            return resp.status_code, self._json(resp)

        raise DashboardError(f"{method} {path} failed after {max_retries} attempts ({last_error})")

    @staticmethod
    def _json(resp: requests.Response) -> dict:
        try:
            payload = resp.json()
            return payload if isinstance(payload, dict) else {"data": payload}
        except ValueError:
            return {}

    @staticmethod
    def _sleep(attempt: int) -> None:
        delay = min(30.0, (2**attempt) + random.uniform(0, 1.5))
        time.sleep(delay)

    # -- configuration ------------------------------------------------------

    def fetch_worker_config(self) -> dict:
        """Active streamers + house style + schedule (dashboard is the truth)."""
        _, body = self._request("GET", "/api/worker/streamers")
        return body

    # -- vods ---------------------------------------------------------------

    def completed_vod_ids(self) -> set[str]:
        _, body = self._request("GET", "/api/worker/vods?status=completed")
        return set(body.get("vodIds") or [])

    def register_vods(self, vods: list[dict]) -> list[str]:
        if not vods:
            return []
        _, body = self._request("POST", "/api/worker/vods", {"vods": vods})
        return body.get("saved") or []

    def claim_vod(self, vod_id: str, owner: str, lease_seconds: int) -> bool:
        """True when this worker now owns the VOD; False if already claimed."""
        status, _ = self._request(
            "POST",
            f"/api/worker/vods/{vod_id}/claim",
            {"owner": owner, "leaseSeconds": lease_seconds},
            allow_status=(409,),
        )
        return status != 409

    def update_vod(
        self,
        vod_id: str,
        status: str,
        last_error: str | None = None,
        hours_processed: float | None = None,
        extend_lease_seconds: int | None = None,
    ) -> None:
        body: dict = {"status": status}
        if last_error is not None:
            body["lastError"] = last_error[:2000]
        if hours_processed is not None:
            body["hoursProcessed"] = hours_processed
        if extend_lease_seconds is not None:
            body["extendLeaseSeconds"] = extend_lease_seconds
        self._request("PATCH", f"/api/worker/vods/{vod_id}/claim", body)

    # -- runs ---------------------------------------------------------------

    def start_run(self, trigger: str, owner: str, lease_seconds: int) -> str | None:
        """Run id, or None when another run already holds the lease."""
        status, body = self._request(
            "POST",
            "/api/runs",
            {"trigger": trigger, "owner": owner, "leaseSeconds": lease_seconds},
            allow_status=(409,),
        )
        if status == 409:
            log.info("another run is already active; exiting cleanly")
            return None
        return (body.get("run") or {}).get("id")

    def finish_run(self, run_id: str, **stats) -> None:
        self._request("PATCH", f"/api/runs?id={run_id}", stats)

    # -- data ---------------------------------------------------------------

    def save_transcript(self, vod_id: str, segments: list[dict]) -> int:
        if not segments:
            return 0
        saved = 0
        # Chunked so a long stream never exceeds the request size limit.
        for i in range(0, len(segments), 50):
            _, body = self._request(
                "POST",
                "/api/worker/transcripts",
                {"vodId": vod_id, "segments": segments[i : i + 50]},
            )
            saved += int(body.get("saved") or 0)
        return saved

    def ingest(self, payload: dict) -> int:
        """Post the finished batch. Returns the number of new rows inserted."""
        _, body = self._request("POST", "/api/ingest", payload)
        return int(body.get("inserted") or 0)

    def health(self) -> bool:
        try:
            self._request("GET", "/api/worker/streamers", max_retries=1)
            return True
        except DashboardError:
            return False
