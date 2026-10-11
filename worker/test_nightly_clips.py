"""Verification clips are cut as part of the nightly run.

A card claims someone said specific words at a specific second. The only way to
be sure is to listen, so the clips have to exist by morning — and they have to
be cut while the audio is still local, because fetching a six-hour VOD again is
the expensive part.

The rule that matters: clip generation must never take down a batch. A missing
clip costs a convenience; a raised exception costs the night's cards.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

pytest.skip("covers the laptop batch runner copied from valorant-quote-desk; in this repo worker/nightly.py "
            "is the Cloud Run entry point, tested in test_nightly_drain.py", allow_module_level=True)

import nightly  # noqa: E402


class FakeResult:
    vod_id = "2860712288"
    streamer = "zellsis"
    stream_title = "AMERICAS VCT WATCH PARTY"
    vod_url = "https://www.twitch.tv/videos/2860712288"
    processed_hours = 2.0
    chunk_failures = 0

    def __init__(self, quotes=None):
        self.quotes = quotes if quotes is not None else [
            {
                "verbatimQuote": "I think 100T is unbelievable",
                "leadIn": "100 Thieves being best in world",
                "startSeconds": 6356.0,
                "endSeconds": 6362.0,
                "vodUrl": self.vod_url,
                "tweetDraft": "🎙️ Zellsis 🇺🇸 on 100T 🇺🇸...",
                "_rank": 1.2,
                "_editorial": {"internal": "should not be written"},
            }
        ]


def test_clips_are_cut_from_the_batch(tmp_path):
    """The cutter is invoked with a batch file holding the run's quotes."""
    with mock.patch.object(nightly.subprocess, "run") as run:
        run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
        made = nightly.cut_clips_for_run(FakeResult(), {"id": "v1"}, tmp_path, limit=4)

    assert run.called
    cmd = run.call_args[0][0]
    batch_path = Path(cmd[2])
    assert batch_path.exists(), "the cutter needs a batch file to read"

    payload = json.loads(batch_path.read_text())
    assert payload["vod_url"] == FakeResult.vod_url
    assert len(payload["quotes"]) == 1
    # Internal ranking fields are stripped, as they are for the dashboard.
    assert "_rank" not in payload["quotes"][0]
    assert "_editorial" not in payload["quotes"][0]
    assert "--limit" in cmd and "4" in cmd
    assert made == 0  # no real mp3s written by the mock


def test_no_quotes_means_no_work(tmp_path):
    """An empty batch must not shell out at all."""
    with mock.patch.object(nightly.subprocess, "run") as run:
        made = nightly.cut_clips_for_run(FakeResult(quotes=[]), {"id": "v1"}, tmp_path)
    assert made == 0
    assert not run.called


def test_a_failing_cutter_does_not_raise(tmp_path):
    """A non-zero exit is logged and swallowed, never propagated."""
    with mock.patch.object(nightly.subprocess, "run") as run:
        run.return_value = mock.Mock(returncode=1, stdout="", stderr="ffmpeg missing")
        made = nightly.cut_clips_for_run(FakeResult(), {"id": "v1"}, tmp_path)
    assert made == 0


def test_clips_are_off_unless_a_directory_is_configured(monkeypatch):
    """No CLIPS_DIR means an existing deployment writes no audio."""
    monkeypatch.delenv("CLIPS_DIR", raising=False)

    cfg = mock.Mock()
    cfg.missing_for_processing.return_value = []
    cfg.missing_for_discovery.return_value = []
    cfg.max_vods_per_run = 10

    vods = [{
        "id": "v1", "streamer": "zellsis", "url": "u1", "title": "t",
        "createdAt": "2026-08-30T20:00:00", "durationSeconds": 3600.0,
        "priority": "high", "xHandle": None,
    }]
    result = FakeResult()
    result.transcript_segments = []
    result.payload = lambda *a, **k: {}

    with mock.patch.object(nightly, "DashboardClient") as client_cls, \
         mock.patch.object(nightly, "TwitchClient"), \
         mock.patch.object(nightly, "discover_vods", return_value=(vods, [])), \
         mock.patch.object(nightly, "style_from_config"), \
         mock.patch.object(nightly, "process_vod", return_value=result), \
         mock.patch.object(nightly, "cut_clips_for_run") as cutter:
        client = client_cls.return_value
        client.start_run.return_value = "run-1"
        client.claim_vod.return_value = True
        client.ingest.return_value = 3
        client.fetch_worker_config.return_value = {"schedule": {"destination": "dashboard"}}
        nightly.run_batch(cfg, trigger="scheduled")

    assert not cutter.called, "clips must be opt-in"
