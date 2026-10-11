"""The cloud nightly works through the whole queue, but stops starting VODs in time for the 09:00 link.

One orchestration cycle gave the queue an hour, which on a busy night left most streamers unprocessed.
"""
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nightly  # noqa: E402

LONDON = ZoneInfo("Europe/London")


def clock_at(hour, minute):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            moment = datetime(2026, 9, 16, hour, minute, tzinfo=LONDON)
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)
    return Fixed


def fake_desk(state, moves=True):
    calls = {"drain": 0}

    def drain_queue(s, budget_seconds):
        calls["drain"] += 1
        if moves and s["queue"]:
            return [s["queue"].pop(0)["login"]]
        return []

    desk = SimpleNamespace(load_state=lambda: state, drain_queue=drain_queue,
                           retry_failed=lambda s: [])
    return desk, calls


def queue_of(n):
    return {"queue": [{"login": f"s{i}", "vod": str(i)} for i in range(n)], "failed": []}


def test_it_keeps_going_until_the_queue_is_empty(monkeypatch):
    state = queue_of(3)
    desk, calls = fake_desk(state)
    monkeypatch.setattr(nightly, "lw", desk)
    monkeypatch.setattr(nightly, "datetime", clock_at(5, 40))
    monkeypatch.setattr(nightly, "LAST_VOD_START", "07:30")

    result = nightly.drain_everything()

    assert result["processed"] == 3 and result["still_queued"] == 0
    assert calls["drain"] == 3


def test_no_vod_starts_after_the_cutoff(monkeypatch):
    state = queue_of(3)
    desk, calls = fake_desk(state)
    monkeypatch.setattr(nightly, "lw", desk)
    monkeypatch.setattr(nightly, "datetime", clock_at(7, 45))
    monkeypatch.setattr(nightly, "LAST_VOD_START", "07:30")

    result = nightly.drain_everything()

    assert calls["drain"] == 0
    assert result["still_queued"] == 3, "what is left stays queued for tomorrow"


def test_it_stops_when_nothing_is_moving(monkeypatch):
    """A budget or storage hold returns without touching the queue; looping on it would burn the morning."""
    state = queue_of(2)
    desk, calls = fake_desk(state, moves=False)
    monkeypatch.setattr(nightly, "lw", desk)
    monkeypatch.setattr(nightly, "datetime", clock_at(5, 40))
    monkeypatch.setattr(nightly, "LAST_VOD_START", "07:30")

    nightly.drain_everything()

    assert calls["drain"] == 1
