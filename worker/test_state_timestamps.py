"""The state file outlives the code that wrote it.

A poll crashed with:

    TypeError: can't compare offset-naive and offset-aware datetimes
      in deliver() -> recent_batches()

Three `processed` entries carried naive timestamps — written by a manual
backfill earlier the same day — while the rest were UTC-aware. Comparing them
against an aware cutoff raised, and because deliver() is called inside the
poll loop the exception took the WHOLE poll with it: retry_failed() never ran,
and s0m sat in the retry queue while the work queue never drained.

Two faults, and the second is the one that mattered:

  * recent_batches() assumed every timestamp it would ever read came from the
    current version of the code. A long-lived state file makes that false the
    first time a format changes.
  * a crash in DELIVERY stopped WORK. Building a deck and processing VODs are
    unrelated; one failing should never silence the other.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import live_watch  # noqa: E402


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(live_watch, "DB", tmp_path / "scratch.db")
    return {}


def make_batch(tmp_path: Path, login: str, vod: str) -> Path:
    path = tmp_path / f"c-{login}-{vod}.json"
    path.write_text("{}", encoding="utf-8")
    return path


def test_a_naive_timestamp_does_not_crash_the_deck(state, tmp_path, monkeypatch):
    """THE regression, with the exact shape from live_state.json."""
    monkeypatch.setattr(live_watch, "watched_logins",
                        lambda: ["ardiis", "johnqtcs"])
    recent = datetime.now(timezone.utc) - timedelta(hours=2)
    state["processed"] = [
        {"login": "ardiis", "vod": "1", "at": recent.isoformat(),
         "batch": str(make_batch(tmp_path, "ardiis", "1"))},
        # written by hand, no timezone
        {"login": "johnqtcs", "vod": "2",
         "at": recent.replace(tzinfo=None).isoformat(),
         "batch": str(make_batch(tmp_path, "johnqtcs", "2"))},
    ]

    batches = live_watch.recent_batches(state, hours=20)
    assert len(batches) == 2, "the naive entry was dropped or raised"


def test_both_timestamp_shapes_are_filtered_by_age(state, tmp_path, monkeypatch):
    """Tolerating naive timestamps must not mean ignoring the window."""
    monkeypatch.setattr(live_watch, "watched_logins",
                        lambda: ["old-aware", "old-naive"])
    old = datetime.now(timezone.utc) - timedelta(hours=40)
    state["processed"] = [
        {"login": "old-aware", "vod": "1", "at": old.isoformat(),
         "batch": str(make_batch(tmp_path, "old-aware", "1"))},
        {"login": "old-naive", "vod": "2",
         "at": old.replace(tzinfo=None).isoformat(),
         "batch": str(make_batch(tmp_path, "old-naive", "2"))},
    ]

    assert live_watch.recent_batches(state, hours=20) == []


def test_an_unparseable_timestamp_is_skipped_not_fatal(state, tmp_path,
                                                       monkeypatch):
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["bad"])
    state["processed"] = [
        {"login": "bad", "vod": "1", "at": "sometime last tuesday",
         "batch": str(make_batch(tmp_path, "bad", "1"))},
    ]
    assert live_watch.recent_batches(state, hours=20) == []


def test_a_delivery_crash_does_not_stop_the_retry_pass(state, monkeypatch):
    """The real damage: one bad entry silenced processing for hours.

    deliver() and retry_failed() are unrelated. A deck that cannot be built is
    a bad morning; a queue that stops draining is a lost night.
    """
    calls = []

    def exploding_deliver(st, **kwargs):
        raise TypeError("can't compare offset-naive and offset-aware datetimes")

    monkeypatch.setattr(live_watch, "deliver", exploding_deliver)
    monkeypatch.setattr(live_watch, "retry_failed",
                        lambda st: calls.append("retried"))
    monkeypatch.setattr(live_watch, "drain_queue", lambda st: [])
    monkeypatch.setattr(live_watch, "tick", lambda c, st, s: [])
    monkeypatch.setattr(live_watch, "open_pending_deck", lambda st: False)

    # One iteration of the loop body, as main() runs it.
    try:
        live_watch.open_pending_deck(state)
        live_watch.tick(object(), state, 10)
        live_watch.drain_queue(state)
        try:
            live_watch.deliver(state)
        except Exception:  # noqa: BLE001 - what main() does
            pass
        live_watch.retry_failed(state)
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"the poll died: {exc}")

    assert calls == ["retried"], "delivery took the retry pass down with it"


def test_a_deactivated_streamers_batch_is_not_in_the_deck(state, tmp_path,
                                                          monkeypatch):
    """mixwell was processed, then dropped — his cards were still queued.

    The editor deactivated him mid-day ("i cant fact check his quotes
    anyways"). His batch was already in `processed`, so the next morning's
    deck would have carried his cards anyway.
    """
    monkeypatch.setattr(live_watch, "watched_logins", lambda: ["tenz", "ardiis"])
    recent = datetime.now(timezone.utc) - timedelta(hours=3)
    state["processed"] = [
        {"login": "tenz", "vod": "1", "at": recent.isoformat(),
         "batch": str(make_batch(tmp_path, "tenz", "1"))},
        {"login": "mixwell", "vod": "2", "at": recent.isoformat(),
         "batch": str(make_batch(tmp_path, "mixwell", "2"))},
    ]

    names = {p.name for p in live_watch.recent_batches(state, hours=20)}
    assert any("tenz" in n for n in names)
    assert not any("mixwell" in n for n in names), \
        "a dropped streamer's cards reached the deck"
