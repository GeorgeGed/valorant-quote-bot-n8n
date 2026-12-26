"""Every streamer who streamed is read before the deck, and the day's deck grows (20 Dec 2026).

George: "95 out of the 115 quotes are from Sliggy ... the other guys had more quotes available, but we've
just ignored them or we've missed out on them." The 14:00 cycle worked one VOD at a time, spent two hours on
Shanks' first twelve hours, and stopped with Zikz, Sentinels and smthlikeyou11 still queued. One test group
per fix:

  * the state copy: parallel, and the save skips files the bucket already holds; records saved last;
  * a daytime run has a work deadline, so its last VOD finishes inside the job's timeout;
  * several VODs at once (VQD_VOD_WORKERS), with as many transcription slots;
  * a finished VOD of known length is queued as all its sections, newest first, never overlapping;
  * a stream still live is read up to a margin before its edge, then read on, never twice;
  * a daytime cycle that cut cards tops up the day's deck, keeping every published card and its text.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import live_watch  # noqa: E402
import nightly  # noqa: E402
import run_batch  # noqa: E402


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(live_watch, "DB", tmp_path / "scratch.db")
    monkeypatch.setattr(live_watch, "WORK_DIR", tmp_path)
    monkeypatch.setattr(live_watch, "already_processed", lambda vod: False)
    monkeypatch.setattr(live_watch, "watched_logins",
                        lambda: ["sliggytv", "shanks_ttv", "zikzlol", "smthlikeyou11", "sentinels"])
    monkeypatch.setattr(live_watch, "record_vod", lambda *a, **k: None)
    monkeypatch.setattr(live_watch, "write_heartbeat", lambda *a, **k: None)
    monkeypatch.setattr(live_watch, "heavy_work_allowed", lambda: True)
    monkeypatch.setenv("VQD_SECTION_SECONDS", "14400")
    return tmp_path


def transcript(desk: Path, login: str, key: str, start: float, asked: float, hours: float) -> None:
    live_watch.transcript_for(login, key).write_text(json.dumps({
        "sectionStart": start, "sectionDuration": asked, "processedHours": hours,
        "chunkFailures": 0, "words": []}))


def snapshot(value: dict) -> live_watch.StateSnapshot:
    live_watch.save_state(value)
    return live_watch.load_state()


# ---------------------------------------------------------------- the state copy

def test_the_save_copies_only_what_changed_and_keeps_every_folder(tmp_path, monkeypatch):
    src, dst = tmp_path / "local", tmp_path / "bucket"
    (src / "a" / "empty").mkdir(parents=True)
    (src / "a" / "same.json").write_text("x" * 10)
    (src / "a" / "new.json").write_text("new")
    (dst / "a").mkdir(parents=True)
    shutil.copy2(src / "a" / "same.json", dst / "a" / "same.json")   # restored earlier: same time
    (dst / "a" / "edited.json").write_text("old")
    (src / "a" / "edited.json").write_text("edited")                   # changed since: copied
    os.utime(dst / "a" / "edited.json", (1, 1))

    result = nightly._sync(src, dst, label="save", skip_unchanged=True)

    assert result == {"copied": 2, "unchanged": 1}
    assert (dst / "a" / "edited.json").read_text() == "edited"
    assert (dst / "a" / "new.json").read_text() == "new"
    assert (dst / "a" / "empty").is_dir()
    # The restore copies everything, keeping each file's time, so the next save can recognise it.
    back = tmp_path / "restored"
    assert nightly._sync(dst, back, label="restore") == {"copied": 3, "unchanged": 0}
    assert (back / "a" / "same.json").stat().st_mtime == pytest.approx((src / "a" / "same.json").stat().st_mtime)
    assert nightly._sync(back, dst, label="save", skip_unchanged=True) == {"copied": 0, "unchanged": 3}


def test_a_file_that_will_not_copy_fails_the_save(tmp_path, monkeypatch):
    src = tmp_path / "local"
    src.mkdir()
    (src / "one.json").write_text("1")
    (src / "two.json").write_text("2")
    real = shutil.copy2

    def flaky(a, b, *args, **kwargs):
        if Path(a).name == "two.json":
            raise OSError("Errno 116 stale file handle")
        return real(a, b, *args, **kwargs)

    monkeypatch.setattr(shutil, "copy2", flaky)
    with pytest.raises(shutil.Error):
        nightly._sync(src, tmp_path / "bucket", label="save")
    assert (tmp_path / "bucket" / "one.json").read_text() == "1"   # the rest still went


def test_the_records_of_what_is_done_are_saved_last(tmp_path, monkeypatch):
    home, mirror = tmp_path / "home", tmp_path / "state"
    mirror.mkdir()
    for name in nightly.STATE_FILES:
        path = home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name == "desk.db":
            path.write_text("db")
        else:
            path.mkdir(parents=True, exist_ok=True)
            (path / "f").write_text(name)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(nightly, "STATE_MIRROR", mirror)
    monkeypatch.setattr(nightly, "_prune_photo_cache", lambda: None)
    order = []
    monkeypatch.setattr(nightly, "_sync", lambda src, dst, **k: order.append(src.name) or {})
    nightly.push_state()
    assert order[-2:] == ["vqd-data", "desk.db"]
    assert order[0] == "work"


# ---------------------------------------------------------------- the daytime run's deadline and lock

def fake_lw(monkeypatch, seen: dict, *, deliver=None):
    lw = SimpleNamespace(PROCESS_DEADLINE=None)
    lw.deliver = deliver or (lambda *a, **k: None)
    lw.clip_prepass_due = lambda *a, **k: True
    lw.TwitchClient = lambda cid, secret: object()
    lw.load_state = lambda: {}

    def orchestration(client, state, settle):
        seen["deadline"] = lw.PROCESS_DEADLINE
        seen["lock"] = (nightly.STATE_MIRROR / nightly.CYCLE_LOCK).exists()
        return {"processed": []}

    lw.run_orchestration_cycle = orchestration
    monkeypatch.setattr(nightly, "lw", lw)
    monkeypatch.setattr(nightly, "youtube_pass", lambda: {})
    monkeypatch.setattr(nightly, "drain_everything", lambda until=None: {})
    monkeypatch.setattr(nightly, "push_state", lambda: seen.setdefault("pushed", True))
    monkeypatch.setattr(nightly, "prepare_dirs", lambda: None)
    monkeypatch.setenv("TWITCH_CLIENT_ID", "id")
    monkeypatch.setenv("TWITCH_CLIENT_SECRET", "secret")
    return lw


def test_a_cycle_has_a_work_deadline_and_holds_the_lock_from_before_its_restore(tmp_path, monkeypatch):
    mirror = tmp_path / "state"
    mirror.mkdir()
    monkeypatch.setattr(nightly, "STATE_MIRROR", mirror)
    seen: dict = {}
    lw = fake_lw(monkeypatch, seen)
    monkeypatch.setattr(nightly, "pull_state",
                        lambda: seen.setdefault("lock_at_pull", (mirror / nightly.CYCLE_LOCK).exists()))
    before = datetime.now(timezone.utc)
    summary = nightly.cycle()
    assert summary["ok"] and seen["pushed"]
    assert seen["lock_at_pull"] is True and seen["lock"] is True
    assert timedelta(minutes=nightly.CYCLE_WORK_MINUTES - 1) < seen["deadline"] - before \
        < timedelta(minutes=nightly.CYCLE_WORK_MINUTES + 1)
    assert lw.PROCESS_DEADLINE is None                      # put back for whatever runs next
    assert not (mirror / nightly.CYCLE_LOCK).exists()


def test_a_cycle_that_will_top_up_stops_its_vods_sooner(tmp_path, monkeypatch):
    mirror = tmp_path / "state"
    mirror.mkdir()
    monkeypatch.setattr(nightly, "STATE_MIRROR", mirror)
    monkeypatch.setattr(nightly, "pull_state", lambda: None)
    seen: dict = {}
    fake_lw(monkeypatch, seen)
    monkeypatch.setattr(nightly, "top_up_possible", lambda state, started: True)
    monkeypatch.setattr(nightly, "top_up", lambda started, deliver: {"skipped": "test"})
    before = datetime.now(timezone.utc)
    drained = {}
    monkeypatch.setattr(nightly, "drain_everything", lambda until=None: drained.setdefault("until", until))
    nightly.cycle()
    assert abs((seen["deadline"] - before) - timedelta(minutes=nightly.TOP_UP_WORK_MINUTES)) \
        < timedelta(minutes=1)
    assert abs((drained["until"] - before) - timedelta(minutes=nightly.TOP_UP_BUDGET_MINUTES)) \
        < timedelta(minutes=1)
    assert nightly.TOP_UP_WORK_MINUTES < nightly.CYCLE_WORK_MINUTES
    assert nightly.CYCLE_WORK_MINUTES + nightly.TOP_UP_SAVE_MINUTES < nightly.CYCLE_END_MINUTES < 180


def test_a_top_up_is_possible_only_on_the_decks_own_day(monkeypatch):
    monkeypatch.setattr(nightly, "TOP_UP", True)
    state = {"deliveryPeriodOn": "2026-12-20"}
    assert nightly.top_up_possible(state, datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc))
    assert nightly.top_up_possible(state, datetime(2026, 12, 20, 20, 0, tzinfo=timezone.utc))
    # The 23:00 cycle ends after midnight; the 02:00 one starts the next day.
    assert not nightly.top_up_possible(state, datetime(2026, 12, 20, 21, 30, tzinfo=timezone.utc))
    assert not nightly.top_up_possible(state, datetime(2026, 12, 20, 23, 0, tzinfo=timezone.utc))
    assert not nightly.top_up_possible(state, datetime(2026, 12, 21, 2, 0, tzinfo=timezone.utc))
    # 24 Dec 2026: the morning made no deck, so an afternoon run may; the 02:00 one leaves it to the morning.
    empty = {"deliveryPeriodOn": "2026-12-19"}
    assert nightly.top_up_possible(empty, datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc))
    assert not nightly.top_up_possible(empty, datetime(2026, 12, 20, 2, 0, tzinfo=timezone.utc))
    assert not nightly.top_up_possible(empty, datetime(2026, 12, 20, 23, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(nightly, "TOP_UP", False)
    assert not nightly.top_up_possible(state, datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc))


def test_a_run_only_removes_its_own_lock(tmp_path, monkeypatch):
    mirror = tmp_path / "state"
    mirror.mkdir()
    monkeypatch.setattr(nightly, "STATE_MIRROR", mirror)
    stamp = nightly._take_lock(datetime(2026, 12, 20, 18, 2, tzinfo=timezone.utc))
    (mirror / nightly.CYCLE_LOCK).write_text("2026-12-20T21:25:00+00:00")    # someone else's since
    nightly._release_lock(stamp)
    assert (mirror / nightly.CYCLE_LOCK).read_text() == "2026-12-20T21:25:00+00:00"


def test_the_morning_run_holds_the_lock_while_it_works(tmp_path, monkeypatch):
    mirror = tmp_path / "state"
    mirror.mkdir()
    monkeypatch.setattr(nightly, "STATE_MIRROR", mirror)
    seen = {}
    monkeypatch.setattr(nightly, "_run", lambda started, p, d: seen.setdefault(
        "held", nightly._cycle_locked(datetime.now(timezone.utc))) and {"ok": True})
    nightly.run()
    assert seen["held"] is True
    assert not (mirror / nightly.CYCLE_LOCK).exists()


# ---------------------------------------------------------------- top-ups

def top_up_desk(monkeypatch, tmp_path, *, published: dict, built: dict, state: dict):
    seen: dict = {"published": [], "patched": []}
    deck = tmp_path / "dec20.html"

    def deliver(s, force=False, now=None):
        seen["deliver"] = (force, now)
        live = lw_state
        live.update({"lastDeckAt": "2026-12-20T17:40:00+00:00", "deliveryPeriodOn": "2026-12-20",
                     "lastDeckCards": len(built)})
        deck.write_text("<html>")
        deck.with_suffix(".json").write_text(json.dumps(
            {"cards": [{"id": k, "text": v} for k, v in built.items()]}))
        return deck

    lw_state = dict(state)
    lw = SimpleNamespace(PROCESS_DEADLINE=datetime(2026, 12, 20, 16, 30, tzinfo=timezone.utc),
                         ENRICH_STOP_MARGIN=300)
    lw.load_state = lambda: lw_state
    lw.raw_batch_quote_count = lambda paths: 7 * len(paths)

    def commit_state_patch(current, updates=None, removals=()):
        seen["patched"].append((dict(updates or {}), tuple(removals)))
        lw_state.update(updates or {})
        for key in removals:
            lw_state.pop(key, None)
        return lw_state

    lw.commit_state_patch = commit_state_patch
    monkeypatch.setattr(nightly, "lw", lw)
    monkeypatch.setattr(nightly, "TOP_UP", True)
    monkeypatch.setattr(nightly, "_published_cards", lambda day: published)
    monkeypatch.setattr(nightly, "publish", lambda d, built_at, day=None: seen["published"].append(day) or {
        "date": day})
    return deliver, seen, lw_state, lw


MORNING = {"deliveryPeriodOn": "2026-12-20", "deliveredOn": "2026-12-20",
           "lastDeckAt": "2026-12-20T07:23:30+00:00", "deliveryPeriodStart": "2026-12-19T17:31:01+00:00",
           "processed": [{"login": "zikzlol", "vod": "2963335788", "batch": "/x/c-zikzlol-2963335788.json",
                          "at": "2026-12-20T15:10:00+00:00"}]}


def test_a_top_up_publishes_when_every_published_card_comes_back(tmp_path, monkeypatch):
    deliver, seen, state, lw = top_up_desk(
        monkeypatch, tmp_path, published={"a": "one", "b": "two"},
        built={"a": "one", "b": "two", "c": "new"}, state=MORNING)
    started = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)
    result = nightly.top_up(started, deliver, now=started + timedelta(minutes=95))
    assert result["published"] and result["added"] == 1
    assert seen["published"] == ["2026-12-20"]
    assert seen["deliver"] == (True, datetime(2026, 12, 20, 15, 35))  # London's clock, naive
    assert lw.PROCESS_DEADLINE is not None                  # the work deadline is put back
    # The deck it built is now the last one: nothing new until the next cycle cuts more.
    assert nightly.top_up(started, deliver, now=started + timedelta(minutes=100))["skipped"] == \
        "nothing new since the last deck"
    # Too close to the save: the new cards wait for the next deck.
    deliver, seen, state, lw = top_up_desk(
        monkeypatch, tmp_path, published={"a": "one"}, built={"a": "one", "c": "new"}, state=MORNING)
    late = nightly.top_up(started, deliver, now=started + timedelta(minutes=180))
    assert late["skipped"] == "no time" and seen["published"] == []


def test_an_afternoon_run_makes_the_days_deck_when_the_morning_made_none(tmp_path, monkeypatch):
    """24 Dec 2026: no quote passed overnight, and the day's four runs all stopped at "no deck yet"."""
    deliver, seen, state, _ = top_up_desk(monkeypatch, tmp_path, published={}, built={"a": "one", "b": "two"},
                                          state={**MORNING, "deliveryPeriodOn": "2026-12-19",
                                                 "deliveredOn": "2026-12-19"})
    started = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)
    result = nightly.top_up(started, deliver, now=started + timedelta(minutes=95))
    assert result["published"] and (result["cards"], result["added"]) == (2, 2)
    assert seen["published"] == ["2026-12-20"] and state["deliveryPeriodOn"] == "2026-12-20"


def test_a_first_deck_that_does_not_get_built_leaves_the_day_as_it_was(tmp_path, monkeypatch):
    _, seen, state, _ = top_up_desk(monkeypatch, tmp_path, published={}, built={},
                                    state={**MORNING, "deliveryPeriodOn": "2026-12-19"})
    started = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)
    result = nightly.top_up(started, lambda s, force=False, now=None: None, now=started + timedelta(minutes=95))
    assert "no deck" in result["skipped"] and seen["published"] == []
    assert state["deliveryPeriodOn"] == "2026-12-19" and state["lastDeckAt"] == MORNING["lastDeckAt"]


def test_a_top_up_that_would_change_a_published_card_is_not_published(tmp_path, monkeypatch):
    deliver, seen, state, _ = top_up_desk(
        monkeypatch, tmp_path, published={"a": "one", "b": "two"},
        built={"a": "one", "b": "two, edited", "c": "new"}, state=MORNING)
    started = datetime(2026, 12, 20, 17, 0, tzinfo=timezone.utc)
    result = nightly.top_up(started, deliver, now=started + timedelta(minutes=60))
    assert "would drop or change 1" in result["skipped"]
    assert seen["published"] == []
    # The stamps are back as they were, so the new cards reach the next deck.
    assert state["lastDeckAt"] == "2026-12-20T07:23:30+00:00"


def test_a_rebuild_that_crashes_puts_the_stamps_back(tmp_path, monkeypatch):
    def crash(s, force=False, now=None):
        lw_state.update({"lastDeckAt": "2026-12-20T16:00:00+00:00", "openedFingerprint": "new"})
        raise RuntimeError("render died")

    _, seen, lw_state, lw = top_up_desk(monkeypatch, tmp_path, published={"a": "one"},
                                        built={"a": "one"}, state=MORNING)
    monkeypatch.setenv("VQD_DECK_ENRICH_TIMEOUT", "5400")
    monkeypatch.delenv("VQD_DECK_RENDER_TIMEOUT", raising=False)
    started = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)
    with pytest.raises(RuntimeError):
        nightly.top_up(started, crash, now=started + timedelta(minutes=90))
    assert lw_state["lastDeckAt"] == "2026-12-20T07:23:30+00:00"
    assert "openedFingerprint" not in lw_state
    assert os.environ["VQD_DECK_ENRICH_TIMEOUT"] == "5400"          # the job's own limits come back
    assert "VQD_DECK_RENDER_TIMEOUT" not in os.environ
    assert seen["published"] == []


def test_no_top_up_before_the_days_first_deck_or_with_nothing_new(tmp_path, monkeypatch):
    deliver, seen, state, _ = top_up_desk(monkeypatch, tmp_path, published={}, built={"a": "x"},
                                          state={**MORNING, "deliveryPeriodOn": "2026-12-19"})
    started = datetime(2026, 12, 20, 2, 0, tzinfo=timezone.utc)
    assert "morning" in nightly.top_up(started, deliver, now=started)["skipped"]
    # The 23:00 cycle reaches its top-up after midnight: yesterday's deck is left alone.
    deliver, seen, state, _ = top_up_desk(monkeypatch, tmp_path, published={}, built={"a": "x"},
                                          state=MORNING)
    late = datetime(2026, 12, 20, 23, 0, tzinfo=timezone.utc)
    assert "2026-12-21" in nightly.top_up(late, deliver, now=late + timedelta(minutes=95))["skipped"]
    assert "deliver" not in seen
    deliver, seen, state, _ = top_up_desk(monkeypatch, tmp_path, published={}, built={"a": "x"},
                                          state={**MORNING, "processed": []})
    started = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)
    assert nightly.top_up(started, deliver, now=started)["skipped"] == "nothing new since the last deck"
    monkeypatch.setattr(nightly, "TOP_UP", False)
    assert nightly.top_up(started, deliver, now=started) == {"skipped": "off"}


# ---------------------------------------------------------------- several VODs at once

def test_the_drain_works_several_vods_at_once(desk, monkeypatch):
    monkeypatch.setattr(live_watch, "VOD_WORKERS", 3)
    running, peak, lock = set(), [0], threading.Lock()

    def process(vod, login, end=None):
        with lock:
            running.add(vod)
            peak[0] = max(peak[0], len(running))
        time.sleep(0.15)
        with lock:
            running.discard(vod)
        return True, ""

    monkeypatch.setattr(live_watch, "process", process)
    state = snapshot({"queue": [{"login": login, "vod": vod} for login, vod in (
        ("sliggytv", "1"), ("shanks_ttv", "2"), ("zikzlol", "3"), ("smthlikeyou11", "4"))]})
    done = live_watch.drain_queue(state, budget_seconds=60)
    assert sorted(done) == ["shanks_ttv", "sliggytv", "smthlikeyou11", "zikzlol"]
    assert peak[0] == 3
    assert live_watch.load_state()["queue"] == []
    assert {e["vod"] for e in live_watch.load_state()["processed"]} == {"1", "2", "3", "4"}


def test_a_budget_hold_stops_new_starts_and_keeps_its_vod(desk, monkeypatch):
    monkeypatch.setattr(live_watch, "VOD_WORKERS", 2)
    calls = []

    def process(vod, login, end=None):
        calls.append(vod)
        return (False, "budget") if vod == "1" else (True, "")

    monkeypatch.setattr(live_watch, "process", process)
    state = snapshot({"queue": [{"login": "sliggytv", "vod": "1"}, {"login": "zikzlol", "vod": "2"},
                                {"login": "shanks_ttv", "vod": "3"}]})
    live_watch.drain_queue(state, budget_seconds=60)
    left = live_watch.load_state()
    assert "1" in {item["vod"] for item in left["queue"]}
    assert len(calls) <= 3 and left["budgetHold"]["vod"] == "1"


def test_nothing_starts_after_the_budget_but_what_runs_finishes(desk, monkeypatch):
    monkeypatch.setattr(live_watch, "VOD_WORKERS", 2)
    started = []

    def process(vod, login, end=None):
        started.append(vod)
        time.sleep(0.3)
        return True, ""

    monkeypatch.setattr(live_watch, "process", process)
    state = snapshot({"queue": [{"login": l, "vod": str(i)} for i, l in enumerate(
        ["sliggytv", "zikzlol", "shanks_ttv", "smthlikeyou11"])]})
    live_watch.drain_queue(state, budget_seconds=0.1)
    assert len(started) == 2
    assert len(live_watch.load_state()["queue"]) == 2


def test_one_worker_reads_a_live_piece_only_to_its_end(desk, monkeypatch):
    """VQD_VOD_WORKERS=1 is the fallback; a live piece must still stop where it was queued to stop."""
    monkeypatch.setattr(live_watch, "VOD_WORKERS", 1)
    monkeypatch.setattr(live_watch, "start_queue_prefetch", lambda queue: None)
    calls = []

    def process(vod, login, end=None):
        calls.append((vod, end))
        return True, ""

    monkeypatch.setattr(live_watch, "process", process)
    state = snapshot({"queue": [{"login": "shanks_ttv", "vod": "77", "end": 12600.0, "live": True},
                                {"login": "zikzlol", "vod": "5"}]})
    live_watch.drain_queue(state, budget_seconds=60)
    assert sorted(calls) == [("5", None), ("77", 12600.0)]


def test_one_worker_never_prefetches_a_live_piece():
    queue = [{"login": "sliggytv", "vod": "1"}, {"login": "shanks_ttv", "vod": "77", "end": 12600.0, "live": True},
             {"login": "zikzlol", "vod": "5"}]
    assert live_watch.prefetch_plan(queue) == ["zikzlol:5"]


def test_one_org_channel_vod_at_a_time():
    running = [{"login": "sentinels", "vod": "9"}]
    queue = [{"login": "sentinels", "vod": "8"}, {"login": "zikzlol", "vod": "7"}]
    assert live_watch._next_startable(queue, running)["vod"] == "7"


def test_transcription_slots(tmp_path, monkeypatch):
    monkeypatch.setattr(run_batch, "TRANSCRIBE_LOCKFILE", tmp_path / "transcribe.lock")
    monkeypatch.setattr(run_batch, "TRANSCRIBE_SLOTS", 2)
    with run_batch.transcribe_lock(timeout=1):
        with run_batch.transcribe_lock(timeout=1):
            with pytest.raises(TimeoutError):
                with run_batch.transcribe_lock(timeout=0):
                    pass
    assert (tmp_path / "transcribe.lock.1").exists()
    with run_batch.transcribe_lock(timeout=0):       # all free again
        pass


def test_a_section_with_an_end_asks_for_only_that_much(desk, monkeypatch):
    commands = []

    class Done:
        returncode = 0
        pid = 1

        def __init__(self, cmd, **kwargs):
            commands.append(cmd)

        def communicate(self):
            return "ok", ""

    monkeypatch.setattr(live_watch.subprocess, "Popen", Done)
    monkeypatch.setattr(live_watch, "org_relay", lambda vod, login: "")
    assert live_watch.process("2963013205@14400", "shanks_ttv", end=21600.0) == (True, "")
    cmd = commands[0]
    assert cmd[cmd.index("--section-duration") + 1] == "7200"


# ---------------------------------------------------------------- sections: planned, newest first, no overlap

def test_a_long_finished_vod_is_queued_as_all_its_sections(desk, monkeypatch):
    monkeypatch.setattr(live_watch, "PLAN_SECTIONS", True)
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["shanks_ttv", "sentinels"])
    state = snapshot({"queue": []})
    live_watch.enqueue_vod(state, "shanks_ttv", "2963013205", 18.5 * 3600)
    keys = [item["vod"] for item in live_watch.load_state()["queue"]]
    assert keys == ["2963013205", "2963013205@14400", "2963013205@28800", "2963013205@43200",
                    "2963013205@57600"]
    live_watch.enqueue_vod(state, "sentinels", "2963318567", 12.1 * 3600)   # org: read whole
    assert [i["vod"] for i in live_watch.load_state()["queue"]][-1] == "2963318567"
    monkeypatch.setattr(live_watch, "PLAN_SECTIONS", False)
    assert live_watch.plan_sections("shanks_ttv", "1", 18.5 * 3600) == ["1"]


def test_newest_hours_of_the_newest_stream_first_and_streamers_take_turns(monkeypatch):
    monkeypatch.setattr(live_watch, "VOD_WORKERS", 4)
    monkeypatch.setattr(live_watch, "priority_rank", lambda login: 0)
    queue = [{"login": "shanks_ttv", "vod": k} for k in ("20", "20@14400", "20@28800")]
    queue += [{"login": "zikzlol", "vod": "30"}, {"login": "sliggytv", "vod": "10"}]
    order = [item["vod"] for item in live_watch.order_queue(queue)]
    assert order == ["30", "20@28800", "10", "20@14400", "20"]


def test_a_rest_cut_short_by_the_deadline_stops_where_the_next_section_starts(desk):
    transcript(desk, "shanks_ttv", "5@14400", 14400, 5400, 1.5)    # deadline cut it to 1.5 h
    state = {"queue": [{"login": "shanks_ttv", "vod": "5@28800"}],
             "processed": [{"login": "shanks_ttv", "vod": "5@14400"}]}
    assert live_watch.queue_next_section(state, "shanks_ttv", "5@14400") == "5@19800"
    rest = state["queue"][-1]
    assert rest == {"login": "shanks_ttv", "vod": "5@19800", "queuedAt": rest["queuedAt"], "end": 28800}


def test_a_bounded_section_that_fails_is_retried_to_the_same_end(desk, monkeypatch):
    calls = []

    def process(vod, login, end=None):
        calls.append((vod, end))
        return (False, "transient") if len(calls) == 1 else (True, "")

    monkeypatch.setattr(live_watch, "process", process)
    state = snapshot({"queue": [], "failed": []})
    live_watch.record_outcome("5@19800", "shanks_ttv", state, False, "transient",
                              {"login": "shanks_ttv", "vod": "5@19800", "end": 28800})
    assert live_watch.load_state()["failed"][0]["end"] == 28800
    live_watch.retry_failed(live_watch.load_state())
    assert calls == [("5@19800", 28800)]


# ---------------------------------------------------------------- reading a stream that is still live

def live_vod(vod_id: str, hours: float) -> dict:
    h, m = int(hours), int(round((hours - int(hours)) * 60))
    return {"id": vod_id, "duration": f"{h}h{m}m0s", "created_at": "2026-12-20T15:54:00Z"}


def test_a_live_stream_is_read_to_the_margin_in_pieces(desk, monkeypatch):
    monkeypatch.setattr(live_watch, "LIVE_READ_MARGIN_MINUTES", 30)
    state = snapshot({"queue": [], "processed": []})
    assert live_watch.queue_live_pieces(state, "shanks_ttv", live_vod("77", 9.0)) == ["77", "77@14400"]
    queue = live_watch.load_state()["queue"]
    assert [(i["vod"], i["end"], i["live"]) for i in queue] == [
        ("77", 14400, True), ("77@14400", 28800, True)]          # 8.5 h readable: 30 min wait
    # Nothing more until an hour of new recording waits past the margin.
    state = live_watch.load_state()
    assert live_watch.queue_live_pieces(state, "shanks_ttv", live_vod("77", 9.4)) == []
    assert live_watch.queue_live_pieces(state, "shanks_ttv", live_vod("77", 9.6)) == ["77@28800"]
    assert live_watch.load_state()["queue"][-1]["end"] == int(9.1 * 3600)


def test_a_live_piece_is_never_read_twice(desk, monkeypatch):
    monkeypatch.setattr(live_watch, "LIVE_READ_MARGIN_MINUTES", 30)
    transcript(desk, "shanks_ttv", "77", 0, 14400, 4.0)
    state = snapshot({"queue": [], "processed": [
        {"login": "shanks_ttv", "vod": "77", "end": 14400, "live": True}]})
    assert live_watch.live_read_to(state, "shanks_ttv", "77") == 14400
    added = live_watch.queue_live_pieces(state, "shanks_ttv", live_vod("77", 6.0))
    assert added == ["77@14400"]
    # The same second again (its key already done) is refused, not re-read.
    state = snapshot({"queue": [], "processed": [{"login": "shanks_ttv", "vod": "77"}],
                      "skipped": []})
    (desk / "n-shanks_ttv-77.json").unlink()
    assert live_watch.queue_live_pieces(state, "shanks_ttv", live_vod("77", 6.0)) == []


def test_a_live_piece_queues_no_rest_while_live_and_drops_out_when_it_fails(desk, monkeypatch):
    transcript(desk, "shanks_ttv", "77", 0, 14400, 4.0)
    state = snapshot({"queue": [], "live": {"shanks_ttv": {"startedAt": "2026-12-20T15:54:00Z"}}})
    piece = {"login": "shanks_ttv", "vod": "77", "end": 14400, "live": True}
    assert live_watch.record_outcome("77", "shanks_ttv", state, True, "", piece) is True
    state = live_watch.load_state()
    assert state["queue"] == [] and state["processed"][0]["end"] == 14400
    later = {"login": "shanks_ttv", "vod": "77@14400", "end": 20000, "live": True}
    assert live_watch.record_outcome("77@14400", "shanks_ttv", state, False, "transient", later) is False
    assert live_watch.load_state().get("failed", []) == []
    # Once it has ended, the rest is queued from where the reading stopped.
    state = live_watch.load_state()
    state["live"] = {}
    live_watch.save_state(state)
    assert live_watch.queue_vod_rest(live_watch.load_state(), "shanks_ttv", "77") == ["77@14400"]


def test_a_stream_read_live_has_its_rest_planned_once_it_ends(desk, monkeypatch):
    monkeypatch.setattr(live_watch, "PLAN_SECTIONS", True)
    transcript(desk, "shanks_ttv", "77", 0, 14400, 4.0)
    transcript(desk, "shanks_ttv", "77@14400", 14400, 7200, 2.0)
    state = snapshot({"queue": [], "processed": [
        {"login": "shanks_ttv", "vod": "77", "end": 14400, "live": True},
        {"login": "shanks_ttv", "vod": "77@14400", "end": 21600, "live": True}]})
    # Ended at 18.5 h: the rest from 6 h, every section at once (the last one half an hour).
    assert live_watch.queue_after_live(state, "shanks_ttv", "77", 18.5 * 3600) == [
        "77@21600", "77@36000", "77@50400", "77@64800"]
    # Asked again (the next catch-up), nothing is queued twice.
    assert live_watch.queue_after_live(live_watch.load_state(), "shanks_ttv", "77", 18.5 * 3600) == []
    # A VOD never read live is the section rule's, not this.
    assert live_watch.queue_after_live(live_watch.load_state(), "zikzlol", "88", 9 * 3600) == []


def test_catch_up_plans_the_rest_of_a_stream_read_live_only_when_the_live_check_worked(desk, monkeypatch):
    monkeypatch.setattr(live_watch, "PLAN_SECTIONS", True)
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["shanks_ttv"])
    started = (datetime.now(timezone.utc) - timedelta(hours=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(live_watch, "recent_vods", lambda client, login: [
        {"id": "77", "duration": "9h0m0s", "created_at": started}])
    transcript(desk, "shanks_ttv", "77", 0, 14400, 4.0)
    fresh = {"queue": [], "processed": [{"login": "shanks_ttv", "vod": "77", "end": 14400, "live": True,
                                         "at": datetime.now(timezone.utc).isoformat()}]}

    def boom(client, logins):
        raise RuntimeError("helix down")

    monkeypatch.setattr(live_watch, "poll_live", boom)
    live_watch.catch_up(object(), snapshot(dict(fresh)))
    assert live_watch.load_state()["queue"] == []           # it may still be on air
    monkeypatch.setattr(live_watch, "poll_live", lambda client, logins: {})
    live_watch.catch_up(object(), snapshot(dict(fresh)))
    assert [i["vod"] for i in live_watch.load_state()["queue"]] == ["77@14400", "77@28800"]


def test_catch_up_reads_a_live_watch_party_and_not_the_rest_of_a_live_vod(desk, monkeypatch):
    monkeypatch.setattr(live_watch, "LIVE_READ_MARGIN_MINUTES", 30)
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["shanks_ttv"])
    now = datetime.now(timezone.utc)
    started = (now - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(live_watch, "poll_live", lambda client, logins: {
        "shanks_ttv": {"game": "VALORANT", "startedAt": started}})
    monkeypatch.setattr(live_watch, "recent_vods", lambda client, login: [
        {"id": "77", "duration": "5h0m0s", "created_at": started}])
    transcript(desk, "shanks_ttv", "77", 0, 3600, 1.0)              # an hour read on an earlier look
    state = snapshot({"queue": [], "processed": [
        {"login": "shanks_ttv", "vod": "77", "end": 3600, "live": True, "at": now.isoformat()}]})
    live_watch.catch_up(object(), state)
    queue = live_watch.load_state()["queue"]
    # The live reader's piece, from 1 h to 4.5 h; never the section rule's "77@3600" with no end.
    assert [(i["vod"], i.get("end")) for i in queue] == [("77@3600", 16200)]
    assert queue[0]["live"] is True


def test_off_topic_live_streams_are_not_read_live(desk, monkeypatch):
    monkeypatch.setattr(live_watch, "LIVE_READ_MARGIN_MINUTES", 30)
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["sideshow"])
    started = (datetime.now(timezone.utc) - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(live_watch, "poll_live", lambda client, logins: {
        "sideshow": {"game": "Deadlock", "startedAt": started}})
    monkeypatch.setattr(live_watch, "recent_vods", lambda client, login: [
        {"id": "88", "duration": "5h0m0s", "created_at": started}])
    state = snapshot({"queue": []})
    live_watch.catch_up(object(), state)
    assert live_watch.load_state()["queue"] == []


def test_live_reading_is_off_by_default():
    assert live_watch.LIVE_READ_MARGIN_MINUTES == 0 or os.environ.get("VQD_LIVE_READ_MARGIN_MINUTES")
    assert live_watch.queue_live_pieces({"queue": []}, "shanks_ttv", live_vod("1", 9.0)) == [] \
        or os.environ.get("VQD_LIVE_READ_MARGIN_MINUTES")


# ------------------------------------------------- published cards keep their place

AGENT_USELESS = "This agent is so shit. What does my agent even do? My abilities are so bad."
AGENT_ANGRY = ("This Agent is so Like actually It makes me so angry This Agent actually "
               "makes me so angry It's so bad")


def collect_two_takes(tmp_path, monkeypatch, keep: list[str] | None) -> list[str]:
    """One streamer, the same take twice; which one the deck keeps."""
    import collect_batches
    batch = tmp_path / "johnqtcs.json"
    out = tmp_path / "deck.json"
    batch.write_text(json.dumps({"streamer": "johnqtcs", "quotes": [
        {"verbatimQuote": AGENT_USELESS, "leadIn": "his agent feeling useless", "shelfLife": "evergreen",
         "_rank": 1.0101, "vodUrl": "https://www.twitch.tv/videos/1", "startSeconds": "100.0"},
        {"verbatimQuote": AGENT_ANGRY, "leadIn": "the new agent being awful", "shelfLife": "evergreen",
         "_rank": 0.8772, "vodUrl": "https://www.youtube.com/watch?v=clip", "startSeconds": "4.0"},
    ]}))
    monkeypatch.setattr(collect_batches, "_audited_batch", lambda path: (json.loads(path.read_text()), set()))
    monkeypatch.setattr(collect_batches, "drop_posted", lambda cards: (cards, []))
    if keep is None:
        monkeypatch.delenv("VQD_DECK_KEEP_IDS", raising=False)
    else:
        ids = tmp_path / "keep.json"
        ids.write_text(json.dumps(keep))
        monkeypatch.setenv("VQD_DECK_KEEP_IDS", str(ids))
    monkeypatch.setattr(sys, "argv", ["collect_batches.py", str(batch), "--out", str(out)])
    assert collect_batches.main() == 0
    return [q["leadIn"] for q in json.loads(out.read_text())["quotes"]]


def test_a_published_card_keeps_its_place_against_a_stronger_newer_copy(tmp_path, monkeypatch):
    from tweet_compose import card_id
    # Every other deck: the stronger copy wins, as before.
    assert collect_two_takes(tmp_path, monkeypatch, None) == ["his agent feeling useless"]
    # A top-up: the weaker one is on the published deck, so it stays and the newer copy drops.
    published = card_id({"vodUrl": "https://www.youtube.com/watch?v=clip", "startSeconds": "4.0",
                         "verbatimQuote": AGENT_ANGRY})
    assert collect_two_takes(tmp_path, monkeypatch, [published]) == ["the new agent being awful"]
    # An unreadable list changes nothing.
    monkeypatch.setenv("VQD_DECK_KEEP_IDS", str(tmp_path / "missing.json"))
    import collect_batches
    assert collect_batches.keep_card_ids() == set()


def test_the_top_up_build_is_told_which_cards_are_published(tmp_path, monkeypatch):
    deliver, seen, state, _ = top_up_desk(
        monkeypatch, tmp_path, published={"b": "two", "a": "one"},
        built={"a": "one", "b": "two", "c": "new"}, state=MORNING)
    monkeypatch.delenv("VQD_DECK_KEEP_IDS", raising=False)
    told = {}

    def watching(s, force=False, now=None):
        path = os.environ["VQD_DECK_KEEP_IDS"]
        told["ids"], told["path"] = json.loads(Path(path).read_text()), path
        told["margin"] = nightly.lw.ENRICH_STOP_MARGIN
        return deliver(s, force=force, now=now)

    started = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)
    assert nightly.top_up(started, watching, now=started + timedelta(minutes=95))["published"]
    assert told["ids"] == ["a", "b"]
    assert "VQD_DECK_KEEP_IDS" not in os.environ and not Path(told["path"]).exists()
    # Every card or none: enrich's stop falls after its own limit during a top-up, and comes back after.
    assert told["margin"] < 0 and nightly.lw.ENRICH_STOP_MARGIN == 300


def test_a_negative_margin_puts_enrichs_stop_after_its_limit(monkeypatch):
    monkeypatch.setattr(live_watch, "PROCESS_DEADLINE", None)
    monkeypatch.setattr(live_watch, "ENRICH_STOP_MARGIN", -300)
    assert live_watch.enrich_stop_at(3000, now=1000.0) == 1000.0 + 3000 + 300


# A cached transcript longer than its section (21 Dec 2026). The sections went from 12 h to 4 h on 20 Dec, and
# Zikz's opening section reused the 11.8 h transcript a 12-hour job had left: selection read every word of it
# and timed out three times, and the stream's first four hours were given up.

def _long_transcript(path: Path, hours: float = 11.8, made_with: int = 43200) -> Path:
    words = [{"text": f"w{at}", "start": float(at), "end": float(at) + 0.4}
             for at in (0, 100, 1700, 14399, 14400, 30000, 42000) if at < hours * 3600]
    segments = [
        {"segmentIndex": 0, "startSeconds": 0.0, "endSeconds": 14410.0, "text": "opening and past it",
         "words": [w for w in words if w["start"] < 14410]},
        {"segmentIndex": 1, "startSeconds": 14395.0, "endSeconds": 43200.0, "text": "the rest",
         "words": [w for w in words if w["start"] >= 14395]},
    ]
    path.write_text(json.dumps({
        "vodUrl": "https://www.twitch.tv/videos/2963335788", "vodId": "2963335788",
        "streamTitle": "watch party", "processedHours": hours, "sectionStart": 0,
        "sectionDuration": float(made_with), "chunkFailures": 0, "words": words, "segments": segments,
        "note": "x" * 1200,            # run_batch reuses only a transcript of more than 1000 bytes
    }), encoding="utf-8")
    return path


def _select_only(monkeypatch, tmp_path, job):
    import audio
    import budget

    class Ledger:
        def check(self):
            return None

    calls = []

    def run_step(args, label, _timeout):
        calls.append(label)
        if label == "select":
            job.cards.write_text('{"quotes": []}')
        return True, ""

    monkeypatch.setattr(run_batch, "WORK_DIR", tmp_path)
    monkeypatch.setattr(live_watch, "WORK_DIR", tmp_path)
    monkeypatch.setattr(budget, "default_ledger", lambda: Ledger())
    monkeypatch.setattr(run_batch, "run_step", run_step)
    monkeypatch.setattr(audio, "purge_cached_audio", lambda *_a: (0, 0), raising=False)
    return calls


def test_a_longer_cached_transcript_is_cut_to_the_section_before_selection(tmp_path, monkeypatch):
    job = run_batch.Job("zikzlol", "2963335788", 0, 14400)
    calls = _select_only(monkeypatch, tmp_path, job)
    _long_transcript(job.transcript)

    result = run_batch._process_locked(job, timeout=60, force=False, result={}, started=time.monotonic())

    assert result["ok"] is True and result["skipped_transcribe"] is True
    assert calls == ["select"]                       # no second transcription: the cache is still used
    data = json.loads(job.transcript.read_text(encoding="utf-8"))
    assert [w["start"] for w in data["words"]] == [0.0, 100.0, 1700.0, 14399.0]
    assert (data["sectionStart"], data["sectionDuration"], data["processedHours"]) == (0, 14400, 4.0)
    assert data["cutFrom"] == {"sectionStart": 0.0, "sectionDuration": 43200.0, "processedHours": 11.8,
                               "words": 7}
    # The segment that straddles the end keeps only its words inside; the one after the end is gone.
    assert [s["segmentIndex"] for s in data["segments"]] == [0, 1]
    assert [w["start"] for w in data["segments"][0]["words"]] == [0.0, 100.0, 1700.0, 14399.0]
    assert [w["start"] for w in data["segments"][1]["words"]] == [14399.0]
    assert data["streamTitle"] == "watch party" and data["vodId"] == "2963335788"
    # Read to its end, so the rest of the VOD is queued as the next section.
    assert run_batch.transcript_covers_window(job.transcript, job)
    assert live_watch.next_section_key("zikzlol", "2963335788") == "2963335788@14400"


def test_a_vod_that_ended_inside_the_section_is_not_continued(tmp_path, monkeypatch):
    job = run_batch.Job("zikzlol", "2963335788", 0, 14400)
    _select_only(monkeypatch, tmp_path, job)
    _long_transcript(job.transcript, hours=3.0)

    run_batch._process_locked(job, timeout=60, force=False, result={}, started=time.monotonic())

    data = json.loads(job.transcript.read_text(encoding="utf-8"))
    assert (data["sectionDuration"], data["processedHours"]) == (14400, 3.0)
    assert live_watch.next_section_key("zikzlol", "2963335788") is None


def test_a_sections_own_transcript_is_left_alone(tmp_path, monkeypatch):
    job = run_batch.Job("zikzlol", "2963335788", 14400, 14400)
    _select_only(monkeypatch, tmp_path, job)
    words = [{"text": "hi", "start": 14401.0, "end": 14401.3}, {"text": "bye", "start": 28000.0, "end": 28000.2}]
    job.transcript.write_text(json.dumps({"processedHours": 4.0, "sectionStart": 14400, "sectionDuration": 14400,
                                          "chunkFailures": 0, "words": words}), encoding="utf-8")
    before = job.transcript.read_bytes()

    assert run_batch.fit_transcript_to_window(job.transcript, job) == ""
    run_batch._process_locked(job, timeout=60, force=False, result={}, started=time.monotonic())
    assert job.transcript.read_bytes() == before


def test_a_whole_vod_job_is_never_cut(tmp_path, monkeypatch):
    job = run_batch.Job("zikzlol", "2963335788", 0, 0)
    monkeypatch.setattr(run_batch, "WORK_DIR", tmp_path)
    _long_transcript(job.transcript)
    before = job.transcript.read_bytes()
    assert run_batch.fit_transcript_to_window(job.transcript, job) == ""
    assert job.transcript.read_bytes() == before


def test_a_transcript_that_cannot_be_cut_is_transcribed_afresh(tmp_path, monkeypatch):
    job = run_batch.Job("zikzlol", "2963335788", 0, 14400)
    calls = _select_only(monkeypatch, tmp_path, job)
    _long_transcript(job.transcript)

    def broken(_path, _job):
        raise OSError("read-only")

    monkeypatch.setattr(run_batch, "fit_transcript_to_window", broken)
    result = run_batch._process_locked(job, timeout=60, force=False, result={"skipped_transcribe": False},
                                       started=time.monotonic())
    assert calls == ["transcribe", "select"] and result["skipped_transcribe"] is False


def test_cards_left_out_for_want_of_photos_are_named():
    import render_deck
    cards = [{"_streamer": "zikzlol", "imagesComplete": True},
             {"_streamer": "rob moore", "imagesComplete": False},
             {"speaker": "Rob Moore", "imagesComplete": False},
             {"_streamer": "tarik"}]
    kept, note = render_deck.split_incomplete(cards)
    assert kept == cards[:1]
    assert note == "  3 card(s) left out for want of two photos: rob moore x1, Rob Moore x1, tarik x1"
    assert render_deck.split_incomplete(cards[:1]) == (cards[:1], "")
