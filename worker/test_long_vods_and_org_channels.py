"""Long VODs are read to the end, org channels are credited by text, relays are skipped (19 Dec 2026).

George: "we are missing out a lot of quotes". Three causes, one test group each:

  * run_batch's own --section-duration default (23400) overrode the job's VQD_SECTION_SECONDS, so every
    VOD stopped at 6.5 h; Sliggy's 13.9 h watch party lost 7.4 h. A VOD longer than its section now
    queues the rest, under its own file names.
  * twitch.tv/sentinels is an org channel where several people talk: the channel never makes the
    speaker. Its VODs go through the text-only panel path.
  * zellsis's channel carried the same SEN broadcast (same title, start second and length). Read as his
    stream, every caster's line would have been his. It is skipped as a relay.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import live_watch  # noqa: E402
import nightly  # noqa: E402
import run_batch  # noqa: E402
from panel_answers import video_stem  # noqa: E402
from source_credit import source_label  # noqa: E402


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(live_watch, "DB", tmp_path / "scratch.db")
    monkeypatch.setattr(live_watch, "WORK_DIR", tmp_path)
    monkeypatch.setattr(live_watch, "already_processed", lambda vod: False)
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["sliggytv", "zellsis", "sentinels"])
    return tmp_path


def write_transcript(path: Path, start: float, asked: float, hours: float) -> None:
    path.write_text(json.dumps({"sectionStart": start, "sectionDuration": asked,
                                "processedHours": hours, "chunkFailures": 0, "words": []}))


# ---------------------------------------------------------------- run_batch

def test_batch_runner_reads_the_jobs_section_length(monkeypatch):
    """The CLI default must be the env's, or the watcher (which passes none) gets 6.5 h."""
    monkeypatch.setenv("VQD_SECTION_SECONDS", "43200")
    jobs = run_batch.jobs_from_args(run_batch.parse_args(["--vods", "sliggytv:2961986448@23400", "zikzlol:7"]))
    assert [(j.login, j.vod_id, j.section_start, j.section_duration) for j in jobs] == [
        ("sliggytv", "2961986448", 23400, 43200), ("zikzlol", "7", 0, 43200)]
    monkeypatch.delenv("VQD_SECTION_SECONDS")
    assert run_batch.parse_args(["--vods", "a:1"]).section_duration == 23400


def test_a_later_section_has_its_own_files():
    first = run_batch.Job("sliggytv", "2961986448", 0, 43200)
    rest = run_batch.Job("sliggytv", "2961986448", 23400, 43200)
    assert first.cards.name == "c-sliggytv-2961986448.json"
    assert rest.cards.name == "c-sliggytv-2961986448-s23400.json"
    assert rest.transcript.name == "n-sliggytv-2961986448-s23400.json"
    assert rest.lock_path.name == "job-sliggytv-2961986448-s23400.lock"
    assert rest.url == "https://www.twitch.tv/videos/2961986448"


def test_a_saved_transcript_with_zero_failures_counts_as_cached(tmp_path):
    """pipeline.py writes the failure count as an int. Only a list was accepted, so nothing was cached."""
    job = run_batch.Job("sliggytv", "1", 0, 3600)
    path = tmp_path / "n.json"
    words = [{"text": "hello", "start": 5.0, "end": 5.4}]
    for failures, cached in ((0, True), ([], True), (2, False), (["chunk 3"], False), (True, False)):
        path.write_text(json.dumps({"processedHours": 1.0, "sectionStart": 0, "sectionDuration": 3600,
                                    "chunkFailures": failures, "words": words}))
        assert run_batch.transcript_covers_window(path, job) is cached, failures


# ---------------------------------------------------------------- sections in the watcher

def test_section_keys_name_the_same_files_as_run_batch(desk):
    assert live_watch.batch_for("sliggytv", "2961986448").name == "c-sliggytv-2961986448.json"
    assert live_watch.batch_for("sliggytv", "2961986448@23400").name == "c-sliggytv-2961986448-s23400.json"
    assert live_watch.transcript_for("sliggytv", "2961986448@23400").name == "n-sliggytv-2961986448-s23400.json"
    assert live_watch.batch_for("sliggytv", "5@0").name == "c-sliggytv-5.json"


def test_a_full_section_queues_the_rest_once(desk):
    write_transcript(desk / "n-sliggytv-2961986448.json", 0, 23400, 6.5)
    state = live_watch.load_state()
    assert live_watch.queue_next_section(state, "sliggytv", "2961986448") == "2961986448@23400"
    assert live_watch.queue_next_section(state, "sliggytv", "2961986448") is None
    assert [q["vod"] for q in state["queue"]] == ["2961986448@23400"]
    # The second section filled too: the third starts where it stopped.
    write_transcript(desk / "n-sliggytv-2961986448-s23400.json", 23400, 43200, 12.0)
    assert live_watch.next_section_key("sliggytv", "2961986448@23400") == "2961986448@66600"


def test_a_stream_that_ended_inside_its_section_queues_nothing(desk):
    write_transcript(desk / "n-n4rrate-2962160692.json", 0, 23400, 6.0)
    assert live_watch.next_section_key("n4rrate", "2962160692") is None
    # zikz's 11h55m watch party in a 12-hour section: five minutes short is the end of the VOD.
    write_transcript(desk / "n-zikzlol-2962363715.json", 0, 43200, 11.9167)
    assert live_watch.next_section_key("zikzlol", "2962363715") is None
    assert live_watch.next_section_key("n4rrate", "missing") is None


def test_catch_up_sweep_finds_last_nights_cut_vod_but_not_old_or_org_ones(desk):
    now = datetime.now(timezone.utc)
    write_transcript(desk / "n-sliggytv-1.json", 0, 23400, 6.5)
    write_transcript(desk / "n-sliggytv-2.json", 0, 23400, 6.5)
    write_transcript(desk / "n-sentinels-3.json", 0, 23400, 6.5)
    state = live_watch.load_state()
    state["processed"] = [
        {"login": "sliggytv", "vod": "1", "at": (now - timedelta(hours=8)).isoformat()},
        {"login": "sliggytv", "vod": "2", "at": (now - timedelta(days=4)).isoformat()},
        {"login": "sentinels", "vod": "3", "at": now.isoformat()},
    ]
    assert live_watch.queue_unread_sections(state, hours=36) == ["1@23400"]
    assert live_watch.queue_unread_sections(state, hours=36) == []


def test_processing_a_long_vod_queues_its_rest(desk, monkeypatch):
    write_transcript(desk / "n-sliggytv-9.json", 0, 43200, 12.0)
    monkeypatch.setattr(live_watch, "process", lambda vod, login: (True, ""))
    state = live_watch.load_state()
    assert live_watch.process_with_retry("9", "sliggytv", state) is True
    assert [q["vod"] for q in state["queue"]] == ["9@43200"]
    assert state["processed"][-1]["batch"].endswith("c-sliggytv-9.json")
    assert live_watch.process_with_retry("9@43200", "sliggytv", state) is True
    assert state["processed"][-1]["batch"].endswith("c-sliggytv-9-s43200.json")


# ---------------------------------------------------------------- org channels and relays

class FakeTwitch:
    videos = {}

    def __init__(self, *_a):
        pass

    def get_video(self, vod_id):
        return self.videos.get(vod_id)


def vod(vod_id, login, start, seconds, title):
    return SimpleNamespace(id=vod_id, user_login=login, title=title, created_at=start,
                           duration_seconds=seconds, viewable="public", url="")


def helix(vod_id, start, seconds, title):
    h, rem = divmod(seconds, 3600)
    return {"id": vod_id, "created_at": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "duration": f"{h}h{rem // 60}m{rem % 60}s", "title": title}


@pytest.fixture
def twitch(monkeypatch):
    monkeypatch.setenv("TWITCH_CLIENT_ID", "id")
    monkeypatch.setenv("TWITCH_CLIENT_SECRET", "secret")
    monkeypatch.setattr(live_watch, "TwitchClient", FakeTwitch)
    start = datetime(2026, 12, 19, 0, 28, 3, tzinfo=timezone.utc)
    title = "The SEN City Classic delivered by Uber Eats - Day 1"
    FakeTwitch.videos = {
        "2962593693": vod("2962593693", "zellsis", start, 26700, title),
        "2962593692": vod("2962593692", "sentinels", start, 26700, title),
        "2962603654": vod("2962603654", "sliggytv", start + timedelta(minutes=13), 24800, "SEN vs LOUD"),
    }
    monkeypatch.setattr(live_watch, "recent_vods",
                        lambda client, login, limit=6: [helix("2962593692", start, 26700, title)]
                        if login == "sentinels" else [])
    return FakeTwitch


def test_a_player_channel_carrying_the_org_broadcast_is_a_relay(twitch):
    assert live_watch.org_relay("2962593693", "zellsis") == "relay of sentinels 2962593692"
    # A co-stream of the same event is the streamer's own: different start, different title.
    assert live_watch.org_relay("2962603654", "sliggytv") == ""
    # The org's own VOD and later sections are never relays.
    assert live_watch.org_relay("2962593692", "sentinels") == ""
    assert live_watch.org_relay("2962593693@23400", "zellsis") == ""


def test_a_relay_is_skipped_not_processed(desk, twitch, monkeypatch):
    monkeypatch.setattr(live_watch.subprocess, "Popen",
                        lambda *a, **k: pytest.fail("a relay must not be transcribed"))
    state = live_watch.load_state()
    assert live_watch.process_with_retry("2962593693", "zellsis", state) is False
    assert state["skipped"][-1]["reason"] == "relay of sentinels 2962593692"
    assert not state.get("failed")


def test_no_credentials_means_no_relay_check(monkeypatch):
    monkeypatch.delenv("TWITCH_CLIENT_ID", raising=False)
    assert live_watch.org_relay("2962593693", "zellsis") == ""


def test_the_org_channel_never_becomes_the_speaker(desk, twitch, monkeypatch):
    """Its VOD goes to the text-only panel path; the normal stream path is never run."""
    monkeypatch.setattr(live_watch.subprocess, "Popen",
                        lambda *a, **k: pytest.fail("an org VOD must not take the streamer path"))
    calls = []
    answer = desk / "c-clip-tw2962593692-Zellsis-1234.json"
    answer.write_text("{}")

    def fake_panel(clip, team, description, deadline):
        calls.append(clip)
        return True, [answer], 2, {"proposed": 3, "answers": 1, "speakers": ["Zellsis"]}

    import clip_channels
    monkeypatch.setattr(clip_channels, "process_panel", fake_panel)
    state = live_watch.load_state()
    assert live_watch.process_with_retry("2962593692", "sentinels", state) is True
    clip = calls[0]
    assert clip["url"] == "https://www.twitch.tv/videos/2962593692"
    assert clip["channel"] == "sentinels twitch" and clip["id"] == "tw2962593692"
    assert clip["uploadDate"] == "20261219"
    logged = [e["path"] for e in live_watch.load_state().get("clipLog", [])]
    assert str(answer) in logged
    # The VOD is done, and an org VOD never queues a second section.
    assert state["processed"][-1]["vod"] == "2962593692"
    assert not state.get("queue")


def test_an_org_pass_the_budget_stops_ships_what_it_cut_and_retries(desk, twitch, monkeypatch):
    answer = desk / "c-clip-tw2962593692-OXY-99.json"
    answer.write_text("{}")
    import clip_channels
    monkeypatch.setattr(clip_channels, "process_panel", lambda *a: (False, [answer], 1, {}))
    state = live_watch.load_state()
    assert live_watch.process_with_retry("2962593692", "sentinels", state) is False
    assert str(answer) in [e["path"] for e in live_watch.load_state().get("clipLog", [])]
    assert [f["vod"] for f in state.get("failed", [])] == ["2962593692"]


def test_twitch_answers_get_their_own_batch_names():
    assert video_stem("https://www.twitch.tv/videos/2962593692") == "tw2962593692"
    assert video_stem("https://www.youtube.com/watch?v=hxv1dlSaUdU") == "hxv1dlSaUdU"


def test_org_stream_cards_credit_the_stream_not_the_podcast():
    assert source_label("Zellsis", "sentinels twitch") == "Zellsis, Sentinels Stream"
    assert source_label("Zellsis", "sentinels") == "Zellsis, Sentinels Podcast"


# ---------------------------------------------------------------- the morning run keeps looking

class Clock:
    def __init__(self, times):
        self.times = list(times)

    def now(self, tz=None):
        value = self.times.pop(0) if len(self.times) > 1 else self.times[0]
        return value.astimezone(tz) if tz else value


def test_morning_run_keeps_polling_until_the_last_start(monkeypatch):
    london = nightly.ZoneInfo("Europe/London")
    day = datetime(2026, 12, 20, tzinfo=london)
    times = [day.replace(hour=5, minute=50), day.replace(hour=6, minute=0), day.replace(hour=6, minute=10),
             day.replace(hour=6, minute=20), day.replace(hour=6, minute=50), day.replace(hour=7, minute=0)]
    fake = type("FakeDatetime", (), {"now": Clock(times).now})
    monkeypatch.setattr(nightly, "datetime", fake)
    monkeypatch.setattr(nightly, "LAST_VOD_START", "07:00")
    monkeypatch.setattr(nightly, "MORNING_POLL_MINUTES", 10.0)
    slept = []
    monkeypatch.setattr(nightly.time, "sleep", lambda s: slept.append(s))
    looks = []
    monkeypatch.setattr(nightly.lw, "load_state", lambda: {})
    monkeypatch.setattr(nightly.lw, "catch_up", lambda c, s: looks.append("catch_up"))
    monkeypatch.setattr(nightly.lw, "tick", lambda c, s, settle: looks.append("tick"))
    drains = iter([{"processed": 1}, {"processed": 0}, {"processed": 0}])
    monkeypatch.setattr(nightly, "drain_everything", lambda until=None: next(drains, {"processed": 0}))
    result = nightly.keep_polling(object())
    assert result["polls"] >= 2 and result["processed"] == 1
    assert looks[:2] == ["catch_up", "tick"]
    assert all(0 < s <= 600 for s in slept)


def test_morning_polling_is_off_for_a_midday_rebuild(monkeypatch):
    monkeypatch.setattr(nightly, "MORNING_POLL_MINUTES", 0.0)
    assert nightly.keep_polling(object())["polls"] == 0


# ---------------------------------------------------------------- org broadcast audio on a streamer's channel

BROADCAST = ("and that is a massive round for sentinels they take the lead on lotus heading into the "
             "half the economy is broken for loud now and they have to save the next one")


def test_a_streamer_quote_that_is_the_org_broadcast_makes_no_card(desk, monkeypatch):
    words = [{"text": w, "start": i, "end": i + 0.5} for i, w in enumerate(BROADCAST.split())]
    (desk / "n-clip-tw2962593692.json").write_text(json.dumps({"words": words}))
    batch = desk / "c-sliggytv-2962603654.json"
    mine = "honestly I think I would have played that round completely differently, I would never force"
    batch.write_text(json.dumps({"streamer": "sliggytv", "quotes": [
        {"verbatimQuote": "That is a massive round for Sentinels. They take the lead on Lotus heading into the half."},
        {"verbatimQuote": mine}]}))
    panel = desk / "c-clip-tw2962593692-OXY-10.json"
    panel.write_text(json.dumps({"quotes": [{"verbatimQuote": BROADCAST}]}))
    out = live_watch.drop_broadcast_echo([batch, panel], desk / "echo")
    assert out[1] == panel                       # the org's own answers are never touched
    assert out[0] == desk / "echo" / batch.name  # a copy; the batch on disk is unchanged
    assert [q["verbatimQuote"] for q in json.loads(out[0].read_text())["quotes"]] == [mine]
    assert len(json.loads(batch.read_text())["quotes"]) == 2


def test_no_org_broadcast_means_no_change(desk):
    batch = desk / "c-sliggytv-1.json"
    batch.write_text(json.dumps({"quotes": [{"verbatimQuote": BROADCAST}]}))
    assert live_watch.drop_broadcast_echo([batch], desk / "echo") == [batch]


def test_org_vods_are_not_prefetched():
    queue = [{"login": "a", "vod": "1"}, {"login": "sentinels", "vod": "2"}, {"login": "sliggytv", "vod": "3@23400"}]
    assert live_watch.prefetch_plan(queue, ahead=2) == ["sliggytv:3@23400"]


# ---------------------------------------------------------------- ready by 09:00

def test_no_deadline_reads_whole_sections(monkeypatch):
    monkeypatch.setattr(live_watch, "PROCESS_DEADLINE", None)
    assert live_watch.section_seconds_before_deadline() is None


def test_a_late_vod_reads_what_fits_before_the_deadline(monkeypatch):
    monkeypatch.setenv("VQD_SECTION_SECONDS", "43200")
    monkeypatch.setattr(live_watch, "MINUTES_PER_VOD_HOUR", 10.0)
    deadline = datetime(2026, 12, 20, 7, 45, tzinfo=timezone.utc)
    monkeypatch.setattr(live_watch, "PROCESS_DEADLINE", deadline)
    assert live_watch.section_seconds_before_deadline(datetime(2026, 12, 20, 5, 40, tzinfo=timezone.utc)) is None
    assert live_watch.section_seconds_before_deadline(
        datetime(2026, 12, 20, 6, 59, tzinfo=timezone.utc)) == int(46 / 10 * 3600)
    assert live_watch.section_seconds_before_deadline(
        datetime(2026, 12, 20, 7, 50, tzinfo=timezone.utc)) == 1800


def test_process_passes_the_shorter_section_to_run_batch(desk, monkeypatch):
    monkeypatch.setattr(live_watch, "org_relay", lambda vod, login: "")
    monkeypatch.setattr(live_watch, "section_seconds_before_deadline", lambda now=None: 18400)
    seen = {}

    class Done:
        returncode = 0

        def __init__(self, command, **kw):
            seen["command"] = command

        def communicate(self):
            return "", ""

    monkeypatch.setattr(live_watch.subprocess, "Popen", Done)
    assert live_watch.process("2962363715", "zikzlol") == (True, "")
    assert seen["command"][-4:] == ["--section-duration", "18400", "--timeout", "3600"]


def test_step_time_limit_grows_with_the_section(monkeypatch):
    monkeypatch.setenv("VQD_SECTION_SECONDS", "43200")
    assert live_watch.step_timeout_seconds() == 7200      # a 12 h section: two hours a step
    assert live_watch.step_timeout_seconds(11160) == 3600  # never under the old hour
    monkeypatch.setenv("VQD_SECTION_SECONDS", "23400")
    assert live_watch.step_timeout_seconds() == 3900


def test_the_morning_deadline_is_today_in_london_and_only_before_it():
    import nightly
    assert nightly.morning_deadline(datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)) == datetime(
        2026, 12, 20, 7, 30, tzinfo=timezone.utc)
    assert nightly.morning_deadline(datetime(2026, 12, 19, 12, 25, tzinfo=timezone.utc)) is None
    # British Summer Time: 07:30 London is 06:30 UTC.
    assert nightly.morning_deadline(datetime(2027, 6, 1, 4, 30, tzinfo=timezone.utc)) == datetime(
        2027, 6, 1, 6, 30, tzinfo=timezone.utc)


def test_the_second_clip_pass_fits_inside_the_work_deadline(monkeypatch):
    seen = []
    monkeypatch.setattr(nightly, "youtube_pass", lambda: seen.append(live_watch.CLIP_PREPASS_MINUTES) or {"batches": 0})
    monkeypatch.setattr(live_watch, "CLIP_PREPASS_MINUTES", 30)
    monkeypatch.setattr(live_watch, "PROCESS_DEADLINE", datetime(2026, 12, 20, 7, 30, tzinfo=timezone.utc))
    latest = datetime(2026, 12, 20, 7, 20, tzinfo=timezone.utc)
    assert nightly.second_youtube_pass(datetime(2026, 12, 20, 7, 12, tzinfo=timezone.utc), latest) == {"batches": 0}
    assert seen == [18] and live_watch.CLIP_PREPASS_MINUTES == 30
    assert nightly.second_youtube_pass(datetime(2026, 12, 20, 7, 21, tzinfo=timezone.utc), latest) == {
        "skipped": "deck first"}
    monkeypatch.setattr(live_watch, "PROCESS_DEADLINE", datetime(2026, 12, 20, 7, 14, tzinfo=timezone.utc))
    assert nightly.second_youtube_pass(datetime(2026, 12, 20, 7, 12, tzinfo=timezone.utc), latest) == {
        "skipped": "deck first"}
    assert seen == [18]
