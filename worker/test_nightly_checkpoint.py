"""The 05:30 run saves its finished VODs before the deck build.

11 December: four twelve-hour watch parties were transcribed between 05:39 and 08:07, the deck build ran
out the job's clock at 08:55, and because the state is only pushed at the very end, all four VODs were lost
and had to be transcribed again. The checkpoint copies the night's transcripts, cards and photos after the
queue is drained and before the deck is built. It never saves the records of what is done, so a run that dies
afterwards leaves those VODs for the next cycle, which redoes them from the saved transcripts.
"""
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nightly  # noqa: E402


def write(path: Path, text: str, *, age_hours: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if age_hours:
        then = (datetime.now(timezone.utc) - timedelta(hours=age_hours)).timestamp()
        os.utime(path, (then, then))
    return path


@pytest.fixture
def homes(monkeypatch, tmp_path):
    home = tmp_path / "data"
    mirror = tmp_path / "state"
    home.mkdir()
    mirror.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(nightly, "STATE_MIRROR", mirror)
    return home, mirror


def test_only_files_changed_during_the_run_are_saved(homes):
    home, mirror = homes
    started = datetime.now(timezone.utc) - timedelta(minutes=30)
    # Restored at the start of the run: pull_state keeps the bucket's times, so these are old.
    write(home / "work" / "c-zikzlol-1.json", "yesterday", age_hours=20)
    write(home / "vqd-images" / "cache" / "photos" / "old.jpg", "cached", age_hours=40)
    # Written tonight.
    write(home / "work" / "c-sliggytv-2.json", "tonight's cards")
    write(home / "work" / "n-sliggytv-2.json", "tonight's transcript")
    write(home / "vqd-images" / "cache" / "photos" / "new.jpg", "fetched tonight")

    result = nightly.checkpoint_state(started)

    assert result == {"files": 3, "mb": 0.0, "failed": 0}
    assert (mirror / "work" / "c-sliggytv-2.json").read_text() == "tonight's cards"
    assert (mirror / "work" / "n-sliggytv-2.json").read_text() == "tonight's transcript"
    assert (mirror / "vqd-images" / "cache" / "photos" / "new.jpg").read_text() == "fetched tonight"
    assert not (mirror / "work" / "c-zikzlol-1.json").exists()
    assert not (mirror / "vqd-images" / "cache" / "photos" / "old.jpg").exists()


def test_the_records_of_what_is_done_are_never_saved_early(homes):
    """If they were, a run killed after the checkpoint would leave its VODs marked done at 06:00-08:00,
    before the next deck's 13:00 window: no cycle would redo them and no deck would carry their cards."""
    home, mirror = homes
    started = datetime.now(timezone.utc) - timedelta(minutes=30)
    write(mirror / "vqd-data" / "live_state.json", '{"processed": []}', age_hours=3)
    write(mirror / "desk.db", "yesterday's sqlite", age_hours=3)
    write(home / "vqd-data" / "live_state.json", '{"processed": ["2"]}')
    write(home / "vqd-data" / "clips_seen.json", '["clip"]')
    write(home / "desk.db", "tonight's sqlite")
    write(home / "work" / "n-sliggytv-2.json", "tonight's transcript")

    nightly.checkpoint_state(started)

    assert (mirror / "vqd-data" / "live_state.json").read_text() == '{"processed": []}'
    assert (mirror / "desk.db").read_text() == "yesterday's sqlite"
    assert not (mirror / "vqd-data" / "clips_seen.json").exists()
    assert (mirror / "work" / "n-sliggytv-2.json").read_text() == "tonight's transcript"


def test_a_checkpoint_overwrites_the_bucket_copy_of_a_changed_file(homes):
    home, mirror = homes
    started = datetime.now(timezone.utc) - timedelta(minutes=5)
    write(mirror / "work" / "c-sliggytv-2.json", "an earlier cut", age_hours=3)
    write(home / "work" / "c-sliggytv-2.json", "tonight's cut")

    nightly.checkpoint_state(started)

    assert (mirror / "work" / "c-sliggytv-2.json").read_text() == "tonight's cut"


def test_a_restored_file_keeps_its_time_so_only_tonights_work_is_copied(homes):
    """The time filter depends on pull_state keeping the bucket's file times. If it ever stopped, every
    checkpoint would quietly copy all 7.6 GB."""
    home, mirror = homes
    write(mirror / "work" / "c-zikzlol-1.json", "yesterday", age_hours=20)
    write(mirror / "desk.db", "sqlite", age_hours=20)
    nightly.pull_state()
    started = datetime.now(timezone.utc) - timedelta(minutes=5)
    write(home / "work" / "c-sliggytv-2.json", "tonight's cards")
    (mirror / "work" / "c-zikzlol-1.json").write_text("bucket copy", encoding="utf-8")

    result = nightly.checkpoint_state(started)

    assert result["files"] == 1
    assert (mirror / "work" / "c-sliggytv-2.json").read_text() == "tonight's cards"
    assert (mirror / "work" / "c-zikzlol-1.json").read_text() == "bucket copy"


def test_a_file_that_fails_to_copy_is_counted_and_the_rest_are_saved(homes, monkeypatch):
    home, mirror = homes
    started = datetime.now(timezone.utc) - timedelta(minutes=5)
    write(home / "work" / "c-sliggytv-2.json", "tonight's cards")
    write(home / "work" / "n-sliggytv-2.json", "tonight's transcript")
    real = shutil.copy2

    def flaky(src, dst):
        if Path(src).name == "c-sliggytv-2.json":
            raise OSError("Stale file handle")
        return real(src, dst)

    monkeypatch.setattr(shutil, "copy2", flaky)

    result = nightly.checkpoint_state(started)

    assert result["failed"] == 1
    assert result["files"] == 1
    assert (mirror / "work" / "n-sliggytv-2.json").read_text() == "tonight's transcript"


def test_no_mirror_means_nothing_to_save(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(nightly, "STATE_MIRROR", tmp_path / "not-mounted")
    write(tmp_path / "desk.db", "sqlite")
    assert nightly.checkpoint_state(datetime.now(timezone.utc) - timedelta(hours=1)) == {
        "skipped": "no state mirror"}


def night(monkeypatch, tmp_path, *, checkpoint):
    """The whole 05:30 run with every slow or remote piece replaced, recording the order of events."""
    deck = tmp_path / "dec11.html"
    deck.write_text("<article class='card'></article>", encoding="utf-8")
    events: list[str] = []
    monkeypatch.setenv("TWITCH_CLIENT_ID", "id")
    monkeypatch.setenv("TWITCH_CLIENT_SECRET", "secret")
    monkeypatch.setattr(nightly, "prepare_dirs", lambda: None)
    monkeypatch.setattr(nightly, "pull_state", lambda: events.append("pull"))
    monkeypatch.setattr(nightly, "push_state", lambda: events.append("push"))
    monkeypatch.setattr(nightly, "refresh_news_topics", lambda: "skipped")
    monkeypatch.setattr(nightly, "youtube_pass", lambda: {})
    monkeypatch.setattr(nightly, "drain_everything", lambda *a, **k: events.append("drain") or {})
    monkeypatch.setattr(nightly, "checkpoint_state", checkpoint(events))
    monkeypatch.setattr(nightly, "publish", lambda path, *, built_at: events.append("publish") or {})
    monkeypatch.setattr(nightly.lw, "TwitchClient", lambda cid, secret: object())
    monkeypatch.setattr(nightly.lw, "load_state", lambda: {})
    monkeypatch.setattr(nightly.lw, "run_orchestration_cycle",
                        lambda client, state, settle: events.append("cycle") or {})
    monkeypatch.setattr(nightly.lw, "deliver",
                        lambda state, force=False, **k: events.append("deliver") or deck)
    return events


def test_the_night_is_saved_after_the_drain_and_before_the_deck(monkeypatch, tmp_path):
    def checkpoint(events):
        return lambda since: events.append("checkpoint") or {"files": 3}

    events = night(monkeypatch, tmp_path, checkpoint=checkpoint)
    summary = nightly.run()

    assert summary["published"] is True
    assert summary["checkpoint"] == {"files": 3}
    assert events == ["pull", "cycle", "drain", "checkpoint", "deliver", "publish", "push"]


def test_a_failed_checkpoint_still_builds_and_publishes_the_deck(monkeypatch, tmp_path):
    def checkpoint(events):
        def broken(since):
            events.append("checkpoint")
            raise OSError("Stale file handle")
        return broken

    events = night(monkeypatch, tmp_path, checkpoint=checkpoint)
    summary = nightly.run()

    assert summary["published"] is True
    assert "Stale file handle" in summary["checkpoint"]["error"]
    assert events == ["pull", "cycle", "drain", "checkpoint", "deliver", "publish", "push"]


def test_a_rebuild_from_saved_work_has_nothing_new_to_checkpoint(monkeypatch, tmp_path):
    def checkpoint(events):
        return lambda since: pytest.fail("--deliver-only processes no VODs, so it has nothing to save early")

    events = night(monkeypatch, tmp_path, checkpoint=checkpoint)
    monkeypatch.setattr(nightly.lw, "deliver",
                        lambda state, force=False, window_hours=None: events.append("deliver")
                        or (tmp_path / "dec11.html"))
    summary = nightly.run(deliver_only=True)

    assert summary["published"] is True
    assert "checkpoint" not in summary
