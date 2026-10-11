"""Daytime --cycle runs process finished VODs and never touch the deck.

One run a day capped the deck: new VODs could only start between 05:30 and 07:30, and on 18 September
it carried three cards. The daytime runs add throughput, and every way they could hurt the morning deck
is pinned here: delivering (which moves the watermark and hides their own cards), cutting clips (the
deck only reads clips cut on its own day), two runs over one state copy, and saving a half-done run.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nightly  # noqa: E402

LONDON = ZoneInfo("Europe/London")


def clock_at(hour, minute):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            moment = datetime(2026, 9, 18, hour, minute, tzinfo=LONDON)
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)
    return Fixed


def queue_of(n):
    return {"queue": [{"login": f"s{i}", "vod": str(i)} for i in range(n)], "failed": []}


def fake_desk(state, *, crash=False):
    seen = {"delivered": [], "clip_pass": [], "cycles": 0}
    desk = SimpleNamespace()

    def deliver(s, force=False, now=None):
        seen["delivered"].append(force)
        return Path("/tmp/deck.html")

    def clip_prepass_due(s, now=None):
        return True

    def run_orchestration_cycle(client, s, settle):
        # The real cycle calls these through the module, so a replacement on the module is what it sees.
        seen["cycles"] += 1
        if desk.clip_prepass_due(s):
            seen["clip_pass"].append(True)
        desk.deliver(s)
        if crash:
            raise RuntimeError("download died")
        return {"processed": ["s0"], "errors": 0}

    def drain_queue(s, budget_seconds):
        return [s["queue"].pop(0)["login"]] if s["queue"] else []

    desk.deliver = deliver
    desk.clip_prepass_due = clip_prepass_due
    desk.run_orchestration_cycle = run_orchestration_cycle
    desk.drain_queue = drain_queue
    desk.retry_failed = lambda s: []
    desk.load_state = lambda: state
    desk.TwitchClient = lambda cid, secret: object()
    return desk, seen


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    mirror = tmp_path / "state"
    mirror.mkdir()
    calls = {"pull": 0, "push": 0}
    monkeypatch.setattr(nightly, "STATE_MIRROR", mirror)
    monkeypatch.setattr(nightly, "prepare_dirs", lambda: None)
    monkeypatch.setattr(nightly, "pull_state", lambda: calls.__setitem__("pull", calls["pull"] + 1))
    monkeypatch.setattr(nightly, "push_state", lambda: calls.__setitem__("push", calls["push"] + 1))
    monkeypatch.setenv("TWITCH_CLIENT_ID", "id")
    monkeypatch.setenv("TWITCH_CLIENT_SECRET", "secret")
    return mirror, calls


def test_a_daytime_run_drains_until_its_own_budget_not_the_morning_cutoff(monkeypatch):
    desk, _ = fake_desk(queue_of(3))
    monkeypatch.setattr(nightly, "lw", desk)
    monkeypatch.setattr(nightly, "datetime", clock_at(15, 0))
    monkeypatch.setattr(nightly, "LAST_VOD_START", "07:30")

    until = datetime(2026, 9, 18, 17, 0, tzinfo=LONDON)
    result = nightly.drain_everything(until=until)

    # 15:00 is long past 07:30, but the daytime run's own budget still has two hours.
    assert result["processed"] == 3 and result["still_queued"] == 0


def test_a_daytime_run_stops_starting_vods_at_its_budget(monkeypatch):
    desk, _ = fake_desk(queue_of(3))
    monkeypatch.setattr(nightly, "lw", desk)
    monkeypatch.setattr(nightly, "datetime", clock_at(17, 5))

    result = nightly.drain_everything(until=datetime(2026, 9, 18, 17, 0, tzinfo=LONDON))

    assert result["processed"] == 0 and result["still_queued"] == 3


def test_the_cycle_never_delivers_and_never_cuts_clips(monkeypatch, cloud):
    mirror, calls = cloud
    desk, seen = fake_desk(queue_of(1))
    monkeypatch.setattr(nightly, "lw", desk)

    summary = nightly.cycle()

    assert summary["ok"] is True and summary["mode"] == "cycle"
    assert seen["cycles"] == 1
    assert seen["delivered"] == []      # the real deliver was never reached
    assert seen["clip_pass"] == []      # clips wait for the 05:30 run
    assert calls == {"pull": 1, "push": 1}
    assert not (mirror / nightly.CYCLE_LOCK).exists()


def test_a_cycle_that_finds_a_fresh_lock_leaves_the_state_alone(monkeypatch, cloud):
    mirror, calls = cloud
    desk, seen = fake_desk(queue_of(1))
    monkeypatch.setattr(nightly, "lw", desk)
    (mirror / nightly.CYCLE_LOCK).write_text((datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat())

    summary = nightly.cycle()

    assert "skipped" in summary and seen["cycles"] == 0
    assert calls == {"pull": 0, "push": 0}
    assert (mirror / nightly.CYCLE_LOCK).exists()   # not ours to remove


def test_a_lock_left_by_a_run_the_timeout_killed_does_not_block_forever(monkeypatch, cloud):
    mirror, calls = cloud
    desk, seen = fake_desk(queue_of(1))
    monkeypatch.setattr(nightly, "lw", desk)
    (mirror / nightly.CYCLE_LOCK).write_text((datetime.now(timezone.utc) - timedelta(hours=4)).isoformat())

    summary = nightly.cycle()

    assert summary["ok"] is True and seen["cycles"] == 1


def test_a_crashed_cycle_saves_nothing_but_releases_the_lock(monkeypatch, cloud):
    mirror, calls = cloud
    desk, _ = fake_desk(queue_of(1), crash=True)
    monkeypatch.setattr(nightly, "lw", desk)

    with pytest.raises(RuntimeError):
        nightly.cycle()

    assert calls["push"] == 0
    assert not (mirror / nightly.CYCLE_LOCK).exists()


def test_a_preview_builds_from_the_morning_batches_and_never_delivers_or_saves(monkeypatch, cloud, tmp_path):
    mirror, calls = cloud
    built = {}
    deck = tmp_path / "deck.html"
    deck.write_text('<div data-review-card="1" class="card"></div>')
    desk = SimpleNamespace(
        load_state=lambda: {"processed": []},
        OVERNIGHT_HOURS=20.0,
        recent_batches=lambda state, hours, now: [tmp_path / "c-hiko-1.json"],
        build_deck=lambda tag, batches, destination=None: built.update(tag=tag, batches=batches) or deck,
        rendered_deck_counts=lambda path: (1, 1, 0),
        deliver=lambda *a, **k: pytest.fail("a preview must never deliver"),
    )
    uploads = []
    monkeypatch.setattr(nightly, "lw", desk)
    monkeypatch.setattr(nightly, "_bucket", lambda: SimpleNamespace(blob=lambda name: SimpleNamespace(
        upload_from_filename=lambda path, content_type=None: uploads.append(name), cache_control=None)))

    summary = nightly.preview()

    assert summary["cards"] == 1 and summary["batches"] == ["c-hiko-1.json"]
    assert built["tag"].startswith("preview-")
    assert uploads and uploads[0].startswith("preview/")      # never decks/ and never latest.json
    assert calls["push"] == 0                                  # tomorrow's state is untouched
