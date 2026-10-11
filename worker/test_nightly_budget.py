"""The nightly run's budget behaviour.

Cost caps only help if hitting one looks like a decision in the morning report.
Before this, BudgetExceeded escaped inside each VOD in turn, so a cap stop was
indistinguishable from fifteen separate processing failures — and the operator
would go looking for a bug that was not there.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nightly  # noqa: E402
from budget import BudgetExceeded  # noqa: E402


class FakeLedger:
    """Allows `allow` VOD checks, then reports the cap as reached."""

    def __init__(self, allow: int = 0):
        self.allow = allow
        self.checks = 0

    def check(self, run_id: str = "") -> None:
        self.checks += 1
        if self.checks > self.allow:
            raise BudgetExceeded("daily cap reached: $5.00 of $5.00")

    def summary(self) -> dict:
        return {
            "todayUsd": 5.0,
            "todayCalls": 100,
            "dailyCapUsd": 5.0,
            "allTimeUsd": 5.0,
            "allTimeCalls": 100,
        }


@pytest.mark.skip(reason="laptop batch runner copied from valorant-quote-desk; worker/nightly.py here is the Cloud Run entry point, tested in test_nightly_drain.py")
def test_a_run_already_over_cap_is_skipped_not_failed(monkeypatch):
    """Report it as skipped, so nobody debugs a failure that never happened."""
    cfg = mock.Mock()
    cfg.missing_for_processing.return_value = []
    cfg.missing_for_discovery.return_value = []

    monkeypatch.setattr(nightly, "default_ledger", lambda: FakeLedger(allow=0))
    with mock.patch.object(nightly, "DashboardClient") as client_cls:
        summary = nightly.run_batch(cfg, trigger="scheduled")

    assert summary["status"] == "skipped"
    assert any("not starting" in w for w in summary["warnings"])
    # The lease is never taken, so a later run under budget is free to start.
    client_cls.return_value.start_run.assert_not_called()


@pytest.mark.skip(reason="laptop batch runner copied from valorant-quote-desk; worker/nightly.py here is the Cloud Run entry point, tested in test_nightly_drain.py")
def test_hitting_the_cap_mid_run_stops_cleanly(monkeypatch):
    """Remaining VODs stay unprocessed and unclaimed, not marked failed."""
    cfg = mock.Mock()
    cfg.missing_for_processing.return_value = []
    cfg.missing_for_discovery.return_value = []
    cfg.max_vods_per_run = 10

    # allow=2: one for the pre-flight check at run start, one for the first
    # VOD; the second VOD's check trips the cap.
    ledger = FakeLedger(allow=2)
    monkeypatch.setattr(nightly, "default_ledger", lambda: ledger)

    vods = [
        {"id": "v1", "streamer": "gofns", "url": "u1", "title": "t1",
         "createdAt": "2026-08-30T20:00:00", "durationSeconds": 3600.0,
         "priority": "high", "xHandle": "@gofns"},
        {"id": "v2", "streamer": "sliggytv", "url": "u2", "title": "t2",
         "createdAt": "2026-08-30T20:00:00", "durationSeconds": 3600.0,
         "priority": "high", "xHandle": "@Sliggy"},
        {"id": "v3", "streamer": "zellsis", "url": "u3", "title": "t3",
         "createdAt": "2026-08-30T20:00:00", "durationSeconds": 3600.0,
         "priority": "high", "xHandle": "@Zellsis"},
    ]

    result = mock.Mock()
    result.vod_id = "v1"
    result.transcript_segments = []
    result.processed_hours = 1.0
    result.chunk_failures = 0
    result.payload.return_value = {}

    with mock.patch.object(nightly, "DashboardClient") as client_cls, \
         mock.patch.object(nightly, "TwitchClient"), \
         mock.patch.object(nightly, "discover_vods", return_value=(vods, [])), \
         mock.patch.object(nightly, "style_from_config"), \
         mock.patch.object(nightly, "process_vod", return_value=result):
        client = client_cls.return_value
        client.start_run.return_value = "run-1"
        client.claim_vod.return_value = True
        client.ingest.return_value = 5
        client.fetch_worker_config.return_value = {"schedule": {"destination": "dashboard"}}

        summary = nightly.run_batch(cfg, trigger="scheduled")

    # One VOD processed before the cap; the other two are neither processed nor
    # counted as failures — they are simply left for the next run.
    assert summary["processed"] == 1
    assert summary["failed"] == 0
    assert any("stopped early" in w for w in summary["warnings"])
    assert client.claim_vod.call_count == 1, "must not claim VODs it cannot pay for"


@pytest.mark.skip(reason="laptop batch runner copied from valorant-quote-desk; worker/nightly.py here is the Cloud Run entry point, tested in test_nightly_drain.py")
def test_a_healthy_run_never_stops_for_budget(monkeypatch):
    """Under the cap, every discovered VOD is processed."""
    cfg = mock.Mock()
    cfg.missing_for_processing.return_value = []
    cfg.missing_for_discovery.return_value = []
    cfg.max_vods_per_run = 10

    monkeypatch.setattr(nightly, "default_ledger", lambda: FakeLedger(allow=99))

    vods = [
        {"id": f"v{i}", "streamer": "gofns", "url": f"u{i}", "title": "t",
         "createdAt": "2026-08-30T20:00:00", "durationSeconds": 3600.0,
         "priority": "high", "xHandle": None}
        for i in range(3)
    ]

    result = mock.Mock()
    result.transcript_segments = []
    result.processed_hours = 1.0
    result.chunk_failures = 0
    result.payload.return_value = {}

    with mock.patch.object(nightly, "DashboardClient") as client_cls, \
         mock.patch.object(nightly, "TwitchClient"), \
         mock.patch.object(nightly, "discover_vods", return_value=(vods, [])), \
         mock.patch.object(nightly, "style_from_config"), \
         mock.patch.object(nightly, "process_vod", return_value=result):
        client = client_cls.return_value
        client.start_run.return_value = "run-1"
        client.claim_vod.return_value = True
        client.ingest.return_value = 4
        client.fetch_worker_config.return_value = {"schedule": {"destination": "dashboard"}}

        summary = nightly.run_batch(cfg, trigger="scheduled")

    assert summary["processed"] == 3
    assert summary["candidates"] == 12
    assert not any("stopped early" in w for w in summary["warnings"])
