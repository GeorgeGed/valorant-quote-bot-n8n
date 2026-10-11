"""Detection must never wait on transcription.

The editor: "zellsis was live last night, john was too, clearly you are
missing some of the important streamers" — and then, after another failure,
"this should be automatic and you keep breaking it".

The structural cause, finally: tick() called process_with_retry() INLINE.
Transcription takes ~40 minutes, so the poll loop stopped polling for 40
minutes at a time. Any streamer who ended during that window was never
observed going offline — their entry kept a stale seenAt, the VOD was never
looked for, and the night was lost with no error.

The timeline from the night this was found:

    23:40  last successful poll
    23:59  TenZ's stream ends
    11:54  editor asks why nothing arrived

The watcher was already blind nineteen minutes before the stream it existed
to catch had even finished.

Detection is a handful of API calls. Work is hours. They cannot share a
thread, so tick() now only ENQUEUES and a bounded drain does the work.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import live_watch  # noqa: E402
from live_watch import drain_queue, enqueue  # noqa: E402


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    # Never let a test touch the real desk.db: these use fake VOD ids, and
    # record_vod() writes. One ad-hoc probe already put a row id "123" into
    # production data.
    monkeypatch.setattr(live_watch, "DB", tmp_path / "scratch.db")
    monkeypatch.setattr(live_watch, "already_processed", lambda vod: False)
    # Queue semantics tests must not launch the real detached network prefetcher.
    # Its lifecycle is covered separately in test_queue_prefetch.py.
    monkeypatch.setattr(live_watch, "start_queue_prefetch", lambda _queue: None)
    # enqueue() refuses logins that are not on the watched roster, so these
    # tests declare their fixture names as watched. Without this they would be
    # testing the roster filter rather than the queue.
    monkeypatch.setattr(
        live_watch, "watched_logins",
        lambda: ["tenz", "ardiis", "mixwell", "johnqtcs", "s0mcs",
                 "a", "b", "c", "d", "broken", "fine"])
    return {}


def test_a_finished_stream_is_queued_not_processed(state, monkeypatch):
    """THE regression, tested through tick() — the function that had the bug.

    An earlier version of this test called enqueue() directly and PASSED with
    inline processing restored, because it never exercised tick(). A test that
    cannot fail on the real bug is decoration.
    """
    calls = []
    monkeypatch.setattr(live_watch, "process_with_retry",
                        lambda *a, **k: calls.append(a) or True)
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz"])
    monkeypatch.setattr(live_watch, "poll_live", lambda c, l: {})
    monkeypatch.setattr(live_watch, "newest_vod",
                        lambda c, login: {"id": "2863596479",
                                          "created_at": "2026-09-02T21:53:00Z",
                                          "duration": "2h5m59s"})
    monkeypatch.setattr(live_watch, "deliver", lambda st: None)

    # tenz was live at the last poll and has just gone offline.
    long_ago = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    state["live"] = {"tenz": {"seenAt": long_ago,
                              "started_at": "2026-09-02T20:53:00Z",
                              "game": "VALORANT", "title": "x", "viewers": 1}}

    live_watch.tick(object(), state, settle_minutes=1)

    assert calls == [], "tick() transcribed inline instead of queueing"
    assert [i["vod"] for i in state.get("queue", [])] == ["2863596479"]


def test_enqueue_records_the_vod(state):
    enqueue(state, "tenz", "2863596479")
    assert state["queue"][0]["login"] == "tenz"
    assert state["queue"][0]["vod"] == "2863596479"


def test_the_queue_drains_in_order(state, monkeypatch):
    """Everything queued gets processed, top priority first.

    This asserted strict FIFO arrival order. The queue is now sorted by
    PRIORITY_STREAMERS then newest-first, because a 12-item queue is ~480
    minutes of transcription against a shorter night — the back of a FIFO
    queue is not "later", it is never, and it was burying last night's FNS
    behind week-old VODs from unlisted streamers.

    What this test is actually for is that the drain is COMPLETE and leaves
    nothing behind; the order is now a separate, explicit assertion.
    """
    done = []
    monkeypatch.setattr(live_watch, "process_with_retry",
                        lambda vod, login, st: done.append(login) or True)

    enqueue(state, "tenz", "1")
    enqueue(state, "ardiis", "2")
    enqueue(state, "mixwell", "3")
    drain_queue(state)

    assert sorted(done) == ["ardiis", "mixwell", "tenz"], "all three drained"
    assert done[0] == "tenz", "the only priority streamer here goes first"
    assert state["queue"] == []


def test_priority_reorder_cannot_make_drain_pop_a_different_vod(
        tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    # Disk arrival order differs from priority order: FNS must move ahead of
    # TenZ, but both must still be processed exactly once.
    live_watch.save_state({
        "live": {},
        "processed": [],
        "queue": [
            {"login": "tenz", "vod": "1"},
            {"login": "gofns", "vod": "2"},
        ],
    })
    state = live_watch.load_state()
    calls = []

    def process(vod, login, current):
        calls.append((login, vod))
        current.setdefault("processed", []).append({
            "login": login,
            "vod": vod,
            "batch": f"/tmp/{vod}.json",
        })
        live_watch.save_state(current)
        return True

    monkeypatch.setattr(live_watch, "already_processed", lambda _vod: False)
    monkeypatch.setattr(live_watch, "start_queue_prefetch", lambda _queue: None)
    monkeypatch.setattr(live_watch, "process_with_retry", process)

    drain_queue(state)

    assert calls == [("gofns", "2"), ("tenz", "1")]
    assert state["queue"] == []


def test_concurrent_consumer_cannot_make_drain_acknowledge_next_vod(
        tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    live_watch.save_state({
        "live": {},
        "processed": [],
        "queue": [
            {"login": "tenz", "vod": "1"},
            {"login": "gofns", "vod": "2"},
        ],
    })
    state = live_watch.load_state()
    calls = []

    def process(vod, login, current):
        calls.append((login, vod))
        if vod == "2":
            other = live_watch.load_state()
            other["queue"] = [x for x in other["queue"]
                              if x.get("vod") != vod]
            live_watch.save_state(other)
        current.setdefault("processed", []).append({
            "login": login, "vod": vod,
        })
        live_watch.save_state(current)
        return True

    monkeypatch.setattr(live_watch, "already_processed", lambda _vod: False)
    monkeypatch.setattr(live_watch, "start_queue_prefetch", lambda _queue: None)
    monkeypatch.setattr(live_watch, "process_with_retry", process)

    drain_queue(state)

    assert calls == [("gofns", "2"), ("tenz", "1")]
    assert state["queue"] == []


def test_a_vod_is_never_queued_twice(state):
    enqueue(state, "tenz", "2863596479")
    enqueue(state, "tenz", "2863596479")
    assert len(state["queue"]) == 1


def test_an_already_processed_vod_is_not_queued(state, monkeypatch):
    monkeypatch.setattr(live_watch, "already_processed", lambda vod: True)
    enqueue(state, "tenz", "2863596479")
    assert state.get("queue") == []


def test_the_drain_is_bounded_so_polling_resumes(state, monkeypatch):
    """A six-VOD queue must not blind the watcher for four hours."""
    processed = []
    clock = {"now": 0.0}
    monkeypatch.setattr(live_watch.time, "monotonic", lambda: clock["now"])

    def slow(vod, login, st):
        processed.append(login)
        clock["now"] += 3000          # each VOD takes 50 simulated minutes
        return True

    monkeypatch.setattr(live_watch, "process_with_retry", slow)
    for i, login in enumerate(["a", "b", "c", "d"]):
        enqueue(state, login, str(i))

    drain_queue(state, budget_seconds=3600)

    assert len(processed) == 2, "the drain ignored its budget"
    assert len(state["queue"]) == 2, "unfinished work must stay queued"


def test_restart_pops_already_processed_queue_item_without_rebilling(
        state, monkeypatch):
    state["queue"] = [{"login": "tenz", "vod": "123"}]
    state["processed"] = [{"login": "tenz", "vod": "123", "batch": "x"}]
    monkeypatch.setattr(live_watch, "already_processed", lambda vod: vod == "123")
    monkeypatch.setattr(
        live_watch, "process_with_retry",
        lambda *args: (_ for _ in ()).throw(AssertionError("rebilled")),
    )

    drain_queue(state)

    assert state["queue"] == []


def test_work_survives_a_restart(state, tmp_path, monkeypatch):
    """A crash mid-queue must not lose the remaining VODs."""
    monkeypatch.setattr(live_watch, "process_with_retry",
                        lambda *a, **k: True)
    enqueue(state, "tenz", "1")
    enqueue(state, "ardiis", "2")

    # State is persisted on every enqueue, so a fresh load sees the queue.
    reloaded = live_watch.load_state()
    assert len(reloaded.get("queue", [])) == 2


def test_status_surfaces_the_queue(state):
    state["heartbeat"] = datetime.now(timezone.utc).isoformat()
    enqueue(state, "tenz", "2863596479")
    report = live_watch.status_report(state)
    assert "QUEUED" in report
    assert "tenz" in report


def test_budget_stop_keeps_vod_queued_for_next_utc_day(state, monkeypatch):
    monkeypatch.setattr(live_watch, "process", lambda *_: (False, "budget"))
    enqueue(state, "tenz", "2863596479")

    drain_queue(state)

    assert [item["vod"] for item in state["queue"]] == ["2863596479"]
    assert state.get("skipped", []) == []
    assert state.get("failed", []) == []
    assert state["budgetHold"]["vod"] == "2863596479"
    assert state["budgetHold"]["until"].endswith("+00:00")


def test_storage_capacity_output_is_not_mislabeled_as_no_audio(monkeypatch):
    class Held:
        returncode = 1

        def communicate(self):
            return (
                "SKIP tenz storage capacity held\nno audio could be fetched\n",
                "",
            )

    monkeypatch.setattr(live_watch.subprocess, "Popen", lambda *_a, **_k: Held())

    assert live_watch.process("2863596479", "tenz") == (False, "storage")


def test_storage_capacity_stop_keeps_vod_queued_without_attempt(
        state, monkeypatch):
    monkeypatch.setattr(live_watch, "process", lambda *_: (False, "storage"))
    enqueue(state, "tenz", "2863596479")

    drain_queue(state)

    assert [item["vod"] for item in state["queue"]] == ["2863596479"]
    assert state.get("skipped", []) == []
    assert state.get("failed", []) == []
    assert state["storageHold"]["vod"] == "2863596479"
    assert state["storageHold"]["until"].endswith("+00:00")
    report = live_watch.status_report(state)
    assert "STORAGE HOLD" in report
    assert "tenz" in report


def test_new_storage_hold_stops_later_retries_in_same_pass(
        tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    live_watch.save_state({
        "live": {},
        "processed": [],
        "failed": [
            {"login": "tenz", "vod": "1", "attempts": 1,
             "codeVersion": live_watch.CODE_VERSION},
            {"login": "ardiis", "vod": "2", "attempts": 1,
             "codeVersion": live_watch.CODE_VERSION},
        ],
    })
    state = live_watch.load_state()
    calls = []
    monkeypatch.setattr(live_watch, "already_processed", lambda _vod: False)

    def storage_then_success(vod, _login):
        calls.append(vod)
        return (False, "storage") if vod == "1" else (True, "")

    monkeypatch.setattr(live_watch, "process", storage_then_success)

    live_watch.retry_failed(state)
    durable = live_watch.load_state()

    assert calls == ["1"]
    assert [item["vod"] for item in durable.get("queue", [])] == ["1"]
    assert [item["vod"] for item in durable.get("failed", [])] == ["2"]
    assert durable["failed"][0]["attempts"] == 1


def test_retry_failed_respects_active_storage_hold(state, monkeypatch):
    calls = []
    state.update({
        "failed": [{
            "login": "tenz", "vod": "2863596479", "attempts": 1,
            "codeVersion": live_watch.CODE_VERSION,
        }],
        "storageHold": {
            "login": "tenz", "vod": "2863596479",
            "until": (datetime.now(timezone.utc) + timedelta(minutes=4)).isoformat(),
        },
    })
    monkeypatch.setattr(
        live_watch, "process", lambda *_args: calls.append(True) or (True, ""))

    assert live_watch.retry_failed(state) == []
    assert calls == []
    assert state["failed"][0]["vod"] == "2863596479"


def test_expired_storage_hold_resumes_the_queued_vod(state, monkeypatch):
    calls = []
    monkeypatch.setattr(
        live_watch, "process",
        lambda vod, login: calls.append((vod, login)) or (True, ""),
    )
    enqueue(state, "tenz", "2863596479")
    state["storageHold"] = {
        "login": "tenz", "vod": "2863596479",
        "until": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
    }

    drain_queue(state)

    assert calls == [("2863596479", "tenz")]
    assert state.get("queue", []) == []
    assert "storageHold" not in state


def test_storage_stop_during_failed_retry_moves_work_to_durable_queue(
        tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    live_watch.save_state({
        "live": {},
        "processed": [],
        "failed": [{
            "login": "tenz", "vod": "99", "attempts": 1,
            "codeVersion": live_watch.CODE_VERSION,
        }],
    })
    state = live_watch.load_state()
    monkeypatch.setattr(live_watch, "already_processed", lambda _vod: False)
    monkeypatch.setattr(live_watch, "process", lambda *_: (False, "storage"))

    live_watch.retry_failed(state)
    durable = live_watch.load_state()

    assert [item["vod"] for item in durable.get("queue", [])] == ["99"]
    assert durable["storageHold"]["vod"] == "99"
    assert all(item.get("vod") != "99" for item in durable.get("failed", []))


def test_budget_stop_during_failed_retry_moves_work_to_durable_queue(
        tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    live_watch.save_state({
        "live": {},
        "processed": [],
        "failed": [{
            "login": "tenz", "vod": "99", "attempts": 1,
            "codeVersion": live_watch.CODE_VERSION,
        }],
    })
    state = live_watch.load_state()
    monkeypatch.setattr(live_watch, "already_processed", lambda _vod: False)
    monkeypatch.setattr(live_watch, "process", lambda *_: (False, "budget"))

    live_watch.retry_failed(state)
    durable = live_watch.load_state()

    assert [item["vod"] for item in durable.get("queue", [])] == ["99"]
    assert durable["budgetHold"]["vod"] == "99"
    assert all(item.get("vod") != "99" for item in durable.get("failed", []))


def test_concurrent_duplicate_vod_consumes_one_transient_attempt(
        tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    live_watch.save_state({"live": {}, "processed": []})
    first = live_watch.load_state()
    second = live_watch.load_state()
    first["queue"] = [{
        "login": "tenz", "vod": "99", "queuedAt": "2026-09-06T01:00:00+00:00",
    }]
    second["queue"] = [{
        "login": "tenz", "vod": "99", "queuedAt": "2026-09-06T01:00:01+00:00",
    }]
    live_watch.save_state(first)
    live_watch.save_state(second)
    state = live_watch.load_state()
    calls = []

    monkeypatch.setattr(live_watch, "already_processed", lambda _vod: False)
    monkeypatch.setattr(live_watch, "start_queue_prefetch", lambda _queue: None)
    monkeypatch.setattr(
        live_watch, "process",
        lambda vod, _login: calls.append(vod) or (False, "transient"),
    )

    live_watch.drain_queue(state)

    assert calls == ["99"]
    assert state["failed"][0]["attempts"] == 1


def test_a_failing_vod_does_not_wedge_the_queue(state, monkeypatch):
    """One bad VOD must not stop every later one."""
    seen = []

    def flaky(vod, login, st):
        seen.append(login)
        return login != "broken"

    monkeypatch.setattr(live_watch, "process_with_retry", flaky)
    enqueue(state, "broken", "1")
    enqueue(state, "fine", "2")
    done = drain_queue(state)

    # Both are unlisted, so the queue's newest-first rule puts "fine" (vod 2)
    # ahead of "broken" (vod 1). The order is incidental here — what matters
    # is that BOTH ran and the failure did not wedge the queue.
    assert sorted(seen) == ["broken", "fine"], "the failure did not block"
    assert done == ["fine"]
    assert state["queue"] == []


def test_a_vod_processed_elsewhere_leaves_the_retry_queue(state, monkeypatch):
    """A manual run satisfies a queued failure — do not redo 40 minutes of work.

    Found live: after processing johnqt and tenz by hand, --status still listed
    both in the retry queue. The watcher would have re-downloaded and
    re-transcribed VODs it already had cards for, using the only transcription
    slot on the machine.
    """
    state["failed"] = [
        {"login": "johnqtcs", "vod": "2862901214", "attempts": 1},
        {"login": "ardiis", "vod": "9999999999", "attempts": 1},
    ]
    monkeypatch.setattr(live_watch, "already_processed",
                        lambda vod: vod == "2862901214")
    monkeypatch.setattr(live_watch, "process_with_retry", lambda *a, **k: True)

    live_watch.retry_failed(state)

    remaining = [f["vod"] for f in state["failed"]]
    assert "2862901214" not in remaining, "retried a VOD that already succeeded"
