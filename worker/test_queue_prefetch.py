"""Queue-wide audio prefetch: overlap network with serial MLX."""

from __future__ import annotations

import sys
from pathlib import Path

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import live_watch as lw  # noqa: E402
import run_batch as rb  # noqa: E402


def test_prefetch_plan_skips_current_and_takes_the_next_four():
    """The current VOD keeps full bandwidth; later audio hides behind MLX."""
    queue = [
        {"login": "gofns", "vod": "100"},
        {"login": "sliggytv", "vod": "200"},
        {"login": "shanks_ttv", "vod": "300"},
        {"login": "s0mcs", "vod": "400"},
        {"login": "tenz", "vod": "500"},
        {"login": "ardiis", "vod": "600"},
    ]

    assert lw.prefetch_plan(queue, ahead=4) == [
        "sliggytv:200", "shanks_ttv:300", "s0mcs:400", "tenz:500"]


def test_download_only_mode_never_starts_mlx(monkeypatch):
    """Queue prefetch is network-only; a second transcription would swap-lock."""
    fetched = []
    monkeypatch.setattr(
        sys, "argv",
        ["run_batch.py", "--prefetch-only", "--download-workers", "2",
         "--vods", "sliggytv:200", "shanks_ttv:300"])
    monkeypatch.setattr(
        rb, "prefetch_audio",
        lambda job, timeout: fetched.append(job.vod_id) or (True, "fetched"))
    monkeypatch.setattr(
        rb, "process",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("prefetch-only started MLX processing")))

    assert rb.main() == 0
    assert sorted(fetched) == ["200", "300"]


def test_watcher_starts_one_download_only_prefetch_process(tmp_path, monkeypatch):
    """The actual unattended seam: launch prefetch before processing queue[0]."""
    queue = [
        {"login": "gofns", "vod": "100"},
        {"login": "sliggytv", "vod": "200"},
        {"login": "shanks_ttv", "vod": "300"},
    ]
    calls = []

    class Proc:
        pid = 9876
        returncode = None

        def poll(self):
            return None

    def popen(argv, **kwargs):
        calls.append((argv, kwargs))
        return Proc()

    monkeypatch.setattr(lw, "_PREFETCH_PROC", None, raising=False)
    monkeypatch.setattr(lw, "on_ac_power", lambda: True)
    monkeypatch.setattr(lw, "PREFETCH_LOG", tmp_path / "prefetch.log",
                        raising=False)
    monkeypatch.setattr(lw.subprocess, "Popen", popen)

    assert lw.start_queue_prefetch(queue)
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert "--prefetch-only" in argv
    assert "gofns:100" not in argv, "current VOD must keep full bandwidth"
    assert "sliggytv:200" in argv and "shanks_ttv:300" in argv
    assert kwargs["start_new_session"] is True, "shutdown must kill downloads"


def test_watcher_never_starts_a_second_prefetcher(monkeypatch):
    class Running:
        def poll(self):
            return None

    monkeypatch.setattr(lw, "_PREFETCH_PROC", Running(), raising=False)
    monkeypatch.setattr(lw, "on_ac_power", lambda: True)
    monkeypatch.setattr(
        lw.subprocess, "Popen",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("started a second prefetcher")))
    assert not lw.start_queue_prefetch([
        {"login": "gofns", "vod": "100"},
        {"login": "sliggytv", "vod": "200"},
    ])


def test_prefetch_is_deferred_on_battery(monkeypatch):
    monkeypatch.setenv("VQD_REQUIRE_AC", "1")
    monkeypatch.setattr(lw, "_PREFETCH_PROC", None, raising=False)
    monkeypatch.setattr(lw, "on_ac_power", lambda: False)
    monkeypatch.setattr(
        lw.subprocess, "Popen",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("parallel downloads started on battery")))

    assert not lw.start_queue_prefetch([
        {"login": "gofns", "vod": "100"},
        {"login": "sliggytv", "vod": "200"},
    ])


def test_heavy_queue_work_is_deferred_on_battery(monkeypatch):
    state = {"queue": [{"login": "gofns", "vod": "100"}]}
    monkeypatch.setenv("VQD_REQUIRE_AC", "1")
    monkeypatch.setattr(lw, "on_ac_power", lambda: False)
    monkeypatch.setattr(
        lw, "process_with_retry",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("MLX/download work started on battery")))

    assert lw.drain_queue(state) == []
    assert state["queue"] == [{"login": "gofns", "vod": "100"}]


def test_drain_starts_prefetch_before_processing(monkeypatch):
    events = []
    state = {"queue": [
        {"login": "gofns", "vod": "100"},
        {"login": "sliggytv", "vod": "200"},
    ]}
    monkeypatch.setattr(
        lw, "start_queue_prefetch",
        lambda queue: events.append(("prefetch", [i["vod"] for i in queue])) or True)
    monkeypatch.setattr(
        lw, "process_with_retry",
        lambda vod, login, state: events.append(("process", vod)) or True)
    monkeypatch.setattr(lw, "write_heartbeat", lambda *a, **k: None)
    monkeypatch.setattr(lw, "save_state", lambda *a, **k: None)

    lw.drain_queue(state)

    assert events[0] == ("prefetch", ["100", "200"])
    assert events[1] == ("process", "100")


def test_first_wave_covers_each_streamer_before_second_sessions():
    queue = [
        {"login": "gofns", "vod": "500"},
        {"login": "gofns", "vod": "400"},
        {"login": "sliggytv", "vod": "600"},
        {"login": "sliggytv", "vod": "300"},
        {"login": "shanks_ttv", "vod": "200"},
    ]

    ordered = lw.order_queue(queue)
    assert [(x["login"], x["vod"]) for x in ordered] == [
        ("gofns", "500"),
        ("sliggytv", "600"),
        ("shanks_ttv", "200"),
        ("gofns", "400"),
        ("sliggytv", "300"),
    ]
