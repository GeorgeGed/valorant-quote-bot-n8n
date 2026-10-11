"""Two processes, one VOD, and nothing may be lost.

Every concurrency bug in this system was invisible to the test suite, because
every test exercises ONE process:

  * two yt-dlp on one VOD, both failing
  * two MLX transcriptions, 18.9 GB swap, machine unusable for 12 hours
  * two runs writing the same cards file — 5 cards silently replaced by 0
  * two state writers, one update lost with no error anywhere

A same-process test cannot tell a `threading.Semaphore` from a file lock; both
pass. These tests spawn real subprocesses and assert on what survives.

This is the harness the diagnosis asked for: rather than waiting for the next
collision to surface in production, race the real code and check the
invariant.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import live_watch  # noqa: E402


# --------------------------------------------------------------- state races

def hammer_state(state_path: str, worker_id: int, rounds: int) -> None:
    """Child: append this worker's entries under the transaction lock."""
    import sys
    sys.path.insert(0, str(WORKER))
    import importlib
    import live_watch as lw
    importlib.reload(lw)
    lw.STATE = Path(state_path)
    for i in range(rounds):
        with lw.state_transaction() as state:
            state.setdefault("processed", []).append(
                {"login": f"w{worker_id}", "vod": f"{worker_id}-{i}"})


def test_concurrent_state_writes_lose_nothing(tmp_path):
    """THE regression: read-modify-write with no lock silently drops updates.

    Four processes, 15 appends each. Without a lock the file ends up with a
    fraction of the 60 entries and nothing reports a problem.
    """
    state_path = tmp_path / "live_state.json"
    state_path.write_text(json.dumps({"live": {}, "processed": []}))

    ctx = multiprocessing.get_context("spawn")
    workers = [ctx.Process(target=hammer_state, args=(str(state_path), w, 15))
               for w in range(4)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(timeout=120)

    final = json.loads(state_path.read_text())
    got = len(final["processed"])
    assert got == 60, f"lost {60 - got} of 60 updates to a write race"

    # Every worker's entries must all be present, not just the last writer's.
    for w in range(4):
        mine = [e for e in final["processed"] if e["login"] == f"w{w}"]
        assert len(mine) == 15, f"worker {w} kept only {len(mine)}/15"


def test_a_corrupt_state_file_does_not_kill_the_service(tmp_path, monkeypatch):
    """Half-written JSON must degrade to empty, not raise."""
    state_path = tmp_path / "live_state.json"
    state_path.write_text('{"live": {}, "proces')      # truncated mid-write
    monkeypatch.setattr(live_watch, "STATE", state_path)
    assert live_watch.load_state() == {"live": {}, "processed": []}


def test_state_writes_stage_through_a_private_file(tmp_path, monkeypatch):
    """Two writers must not share one .tmp path."""
    state_path = tmp_path / "live_state.json"
    monkeypatch.setattr(live_watch, "STATE", state_path)
    live_watch.save_state({"live": {}, "processed": [{"vod": "1"}]})

    leftovers = list(tmp_path.glob("*.tmp"))
    assert not leftovers, f"temp files left behind: {leftovers}"
    assert json.loads(state_path.read_text())["processed"] == [{"vod": "1"}]


def send_notification_child(state_path: str, sent_path: str, start) -> None:
    """Child: race one Telegram retry using the real cross-process lock."""
    import fcntl
    import importlib
    import types

    sys.path.insert(0, str(WORKER))
    import live_watch as lw

    importlib.reload(lw)
    lw.STATE = Path(state_path)
    os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
    os.environ["VQD_TELEGRAM_CHAT_ID"] = "123456789"

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    def post(_url, data, timeout):
        with open(sent_path, "a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            handle.write(data["text"] + "\n")
            handle.flush()
        time.sleep(0.1)
        return Response()

    fake_requests = types.ModuleType("requests")
    setattr(fake_requests, "post", post)
    sys.modules["requests"] = fake_requests
    start.wait(timeout=10)
    if not lw.retry_cloud_notification(lw.load_state()):
        raise SystemExit(2)


def test_concurrent_processes_send_one_telegram_message(tmp_path):
    state_path = tmp_path / "live_state.json"
    sent_path = tmp_path / "sent.log"
    sent_path.write_text("")
    fingerprint = "shared-fingerprint"
    state_path.write_text(json.dumps({
        "openedFingerprint": fingerprint,
        "publicDeckUrl": "https://quotes.example/latest",
        "lastDeckCards": 12,
        "pendingCloudNotifications": {
            fingerprint: {
                "fingerprint": fingerprint,
                "url": "https://quotes.example/latest",
                "cards": 12,
                "complete": True,
                "createdAt": "2026-09-07T22:00:00+00:00",
            }
        },
    }))

    ctx = multiprocessing.get_context("spawn")
    start = ctx.Event()
    workers = [
        ctx.Process(
            target=send_notification_child,
            args=(str(state_path), str(sent_path), start),
        )
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    start.set()
    for worker in workers:
        worker.join(timeout=30)

    assert [worker.exitcode for worker in workers] == [0, 0]
    assert sent_path.read_text().count("Fresh quote deck") == 1
    final = json.loads(state_path.read_text())
    assert final["notifiedFingerprint"] == fingerprint


def reserve_parse_child(cache_path: str, starts_path: str, start) -> None:
    import fcntl
    import importlib

    sys.path.insert(0, str(WORKER))
    import liquipedia_names as names

    importlib.reload(names)
    start.wait(timeout=10)
    claimed = names.reserve_parse_start(
        Path(cache_path),
        interval_seconds=0.15,
        wall_clock=time.monotonic,
        sleep=time.sleep,
    )
    with open(starts_path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        handle.write(f"{claimed}\n")
        handle.flush()


def test_concurrent_processes_space_liquipedia_parse_starts(tmp_path):
    cache_path = tmp_path / "names.json"
    starts_path = tmp_path / "starts.log"
    starts_path.write_text("")
    ctx = multiprocessing.get_context("spawn")
    start = ctx.Event()
    workers = [
        ctx.Process(
            target=reserve_parse_child,
            args=(str(cache_path), str(starts_path), start),
        )
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    start.set()
    for worker in workers:
        worker.join(timeout=30)

    assert [worker.exitcode for worker in workers] == [0, 0]
    starts = sorted(float(line) for line in starts_path.read_text().splitlines())
    assert len(starts) == 2
    assert starts[1] - starts[0] >= 0.14


# ------------------------------------------------------- job-level exclusion

RUN_ONE = """
import sys, time, json
sys.path.insert(0, {worker!r})
import run_batch
job = run_batch.Job(login="racer", vod_id="12345")
result = {{"login": "racer", "vod": "12345", "ok": False, "why": "", "cards": 0}}
with run_batch.job_lock(job, result):
    if result["why"]:
        print("STOOD_DOWN")
    else:
        print("ACQUIRED")
        sys.stdout.flush()
        time.sleep({hold})
"""


def test_only_one_process_works_a_vod(tmp_path, monkeypatch):
    """THE regression: two runs, same output path, the good result destroyed.

    johnqt produced 5 cards; a second run on the same VOD finished later with
    0 and overwrote them. Nothing logged a warning.
    """
    env = dict(os.environ, HOME=str(tmp_path))

    first = subprocess.Popen(
        [sys.executable, "-c", RUN_ONE.format(worker=str(WORKER), hold=6)],
        stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert first.stdout.readline().strip() == "ACQUIRED"

        second = subprocess.run(
            [sys.executable, "-c", RUN_ONE.format(worker=str(WORKER), hold=0)],
            capture_output=True, text=True, timeout=60, env=env)
        assert "STOOD_DOWN" in second.stdout, (
            "second run proceeded while the first held the VOD — "
            f"got: {second.stdout!r} {second.stderr[-300:]!r}")
    finally:
        first.communicate(timeout=30)


def test_the_lock_frees_after_a_hard_kill(tmp_path):
    """A holder killed with -9 must not wedge the VOD forever."""
    env = dict(os.environ, HOME=str(tmp_path))
    victim = subprocess.Popen(
        [sys.executable, "-c", RUN_ONE.format(worker=str(WORKER), hold=60)],
        stdout=subprocess.PIPE, text=True, env=env)
    assert victim.stdout.readline().strip() == "ACQUIRED"
    victim.kill()
    victim.communicate(timeout=30)

    after = subprocess.run(
        [sys.executable, "-c", RUN_ONE.format(worker=str(WORKER), hold=0)],
        capture_output=True, text=True, timeout=60, env=env)
    assert "ACQUIRED" in after.stdout, "kill -9 left the lock held"


def test_different_vods_still_run_in_parallel(tmp_path):
    """Serialising per VOD, not globally — the queue has to keep moving."""
    env = dict(os.environ, HOME=str(tmp_path))
    script = RUN_ONE.replace('vod_id="12345"', 'vod_id=sys.argv[1]')

    first = subprocess.Popen(
        [sys.executable, "-c", script.format(worker=str(WORKER), hold=5), "aaa"],
        stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert first.stdout.readline().strip() == "ACQUIRED"
        other = subprocess.run(
            [sys.executable, "-c", script.format(worker=str(WORKER), hold=0), "bbb"],
            capture_output=True, text=True, timeout=60, env=env)
        assert "ACQUIRED" in other.stdout, "a different VOD was blocked"
    finally:
        first.communicate(timeout=30)


# ----------------------------------------------------------- transcribe slot

TAKE_TRANSCRIBE_SLOT = """
import pathlib, sys, time
sys.path.insert(0, {worker!r})
import run_batch
run_batch.TRANSCRIBE_LOCKFILE = pathlib.Path({lockfile!r})
with run_batch.transcribe_lock():
    print("ACQUIRED")
    sys.stdout.flush()
    time.sleep({hold})
"""


def test_only_one_transcription_runs_machine_wide(tmp_path):
    """Two MLX processes on 16 GB put the machine in 18.9 GB of swap.

    The original guard was a threading.Semaphore, which any same-process test
    passes and which does nothing across processes.
    """
    lockfile = str(tmp_path / "transcribe.lock")
    first = subprocess.Popen(
        [sys.executable, "-c",
         TAKE_TRANSCRIBE_SLOT.format(worker=str(WORKER), lockfile=lockfile,
                                     hold=5)],
        stdout=subprocess.PIPE, text=True)
    try:
        assert first.stdout.readline().strip() == "ACQUIRED"
        started = time.monotonic()
        second = subprocess.run(
            [sys.executable, "-c",
             TAKE_TRANSCRIBE_SLOT.format(worker=str(WORKER), lockfile=lockfile,
                                         hold=0)],
            capture_output=True, text=True, timeout=90)
        waited = time.monotonic() - started
        assert "ACQUIRED" in second.stdout
        assert waited >= 3, (
            f"second transcription started after {waited:.1f}s — it should "
            "have waited for the first to finish")
    finally:
        first.communicate(timeout=30)


# ------------------------------------------- the poll loop's state merge

def test_the_poll_merge_is_not_a_whitelist():
    """A fixed key list drops whatever is added next. It already did.

    The re-read at the top of the poll loop copied exactly four keys:
    ("processed", "failed", "skipped", "queue"). The clip pre-pass then wrote
    clipBatches/clipPrepassOn to state, the watcher's long-lived dict did not
    have them, and its next save ERASED them — 34 paid-for cards made
    invisible, with the clips still marked seen so they could never be
    rebuilt.

    The merge must derive its keys from both mappings, and main must use it.
    """
    import inspect
    import live_watch as lw

    main_source = inspect.getsource(lw.main)
    merge_source = inspect.getsource(lw.merge_fresh_state)

    assert "merge_fresh_state(state, load_state(), OWNED)" in main_source
    assert "set(state) | set(fresh)" in merge_source


def test_a_new_state_key_survives_a_poll(tmp_path, monkeypatch):
    """Written by another process, then survives the watcher's next save."""
    import live_watch as lw
    monkeypatch.setattr(lw, "STATE", tmp_path / "live_state.json")

    lw.save_state({"processed": [], "clipBatches": ["/tmp/c-clip-a.json"],
                   "clipPrepassOn": "2026-09-06", "somethingNewer": 42})

    # the watcher's long-lived dict, which predates all three keys
    state = {"processed": [], "live": {"gofns": "x"}}
    fresh = lw.load_state()
    OWNED = {"live", "heartbeat", "heartbeatWork", "lastPoll"}
    for key, value in fresh.items():
        if key not in OWNED:
            state[key] = value
    lw.save_state(state)

    after = lw.load_state()
    assert after["clipBatches"] == ["/tmp/c-clip-a.json"]
    assert after["clipPrepassOn"] == "2026-09-06"
    assert after["somethingNewer"] == 42, "an unknown future key was dropped"


def test_state_patch_preserves_unknown_disk_keys_and_refreshes_caller(
        tmp_path, monkeypatch):
    import live_watch as lw
    monkeypatch.setattr(lw, "STATE", tmp_path / "live_state.json")
    lw.save_state({"futureFeature": 42, "heartbeat": "newer"})
    stale = {"heartbeat": "older"}

    lw.commit_state_patch(stale, {"publicDeckUrl": "/latest"})

    after = lw.load_state()
    assert after["futureFeature"] == 42
    assert after["heartbeat"] == "newer"
    assert after["publicDeckUrl"] == "/latest"
    assert stale == after


def test_main_disk_merge_rebases_non_owned_fields_before_later_save(
        tmp_path, monkeypatch):
    import inspect
    import live_watch as lw

    monkeypatch.setattr(lw, "STATE", tmp_path / "live_state.json")
    lw.save_state({
        "live": {}, "processed": [], "openedFingerprint": "deck-0",
    })
    long_lived = lw.load_state()
    with lw.state_transaction() as external:
        external["openedFingerprint"] = "deck-1"

    lw.merge_fresh_state(long_lived, lw.load_state(), {
        "live", "heartbeat", "heartbeatWork", "lastPoll",
    })
    with lw.state_transaction() as external:
        external["openedFingerprint"] = "deck-2"

    long_lived["live"]["gofns"] = {"startedAt": "now"}
    lw.save_state(long_lived)

    assert lw.load_state()["openedFingerprint"] == "deck-2"
    assert "merge_fresh_state" in inspect.getsource(lw.main)


def test_stale_save_cannot_erase_transactional_delivery_fields(
        tmp_path, monkeypatch):
    import live_watch as lw

    monkeypatch.setattr(lw, "STATE", tmp_path / "live_state.json")
    lw.save_state({"heartbeat": "old", "queue": []})
    stale = lw.load_state()

    with lw.state_transaction() as current:
        current["openedFingerprint"] = "deck-sha"
        current["publicDeckUrl"] = "https://example.test/latest"

    stale["heartbeat"] = "new"
    lw.save_state(stale)
    final = lw.load_state()

    assert final["heartbeat"] == "new"
    assert final["openedFingerprint"] == "deck-sha"
    assert final["publicDeckUrl"] == "https://example.test/latest"


def test_stale_queue_pop_preserves_concurrent_append(tmp_path, monkeypatch):
    import live_watch as lw

    monkeypatch.setattr(lw, "STATE", tmp_path / "live_state.json")
    seed = {"login": "gofns", "vod": "1"}
    added = {"login": "zellsis", "vod": "2"}
    lw.save_state({"queue": [seed]})
    producer = lw.load_state()
    consumer = lw.load_state()

    producer["queue"].append(added)
    consumer["queue"].pop(0)
    lw.save_state(producer)
    lw.save_state(consumer)

    assert lw.load_state()["queue"] == [added]


def test_concurrent_first_queue_additions_both_survive(tmp_path, monkeypatch):
    import live_watch as lw

    monkeypatch.setattr(lw, "STATE", tmp_path / "live_state.json")
    lw.save_state({"processed": []})
    first = lw.load_state()
    second = lw.load_state()
    first["queue"] = [{"login": "tenz", "vod": "1"}]
    second["queue"] = [{"login": "gofns", "vod": "2"}]

    lw.save_state(first)
    lw.save_state(second)

    vods = {item["vod"] for item in lw.load_state()["queue"]}
    assert vods == {"1", "2"}


def test_concurrent_same_vod_queue_additions_deduplicate_by_identity(
        tmp_path, monkeypatch):
    import live_watch as lw

    monkeypatch.setattr(lw, "STATE", tmp_path / "live_state.json")
    lw.save_state({"processed": []})
    first = lw.load_state()
    second = lw.load_state()
    first["queue"] = [{
        "login": "tenz", "vod": "99", "queuedAt": "2026-09-06T01:00:00+00:00",
    }]
    second["queue"] = [{
        "login": "tenz", "vod": "99", "queuedAt": "2026-09-06T01:00:01+00:00",
    }]

    lw.save_state(first)
    lw.save_state(second)

    queue = lw.load_state()["queue"]
    assert len(queue) == 1
    assert queue[0]["vod"] == "99"
