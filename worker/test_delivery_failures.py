"""Delivery failures that produced silence.

The editor asked "how's the quote bot doing? i haven't seen anything yet" —
and a deck HAD been built, at 13:05, with 5 cards. It was never opened, and
the log said, cheerfully:

    deck ready: /Users/georgegeddes/vqd-clips/sep02.html (5 cards)
    deck already shown: sep02.html

Two separate faults, both of which look like "nothing happened":

  IDENTITY BY PATH. Decks are named by date, so the same filename is rewritten
  as each stream finishes. `openedDeck == str(deck)` matched a DIFFERENT deck
  of the same name, opened an hour earlier. Every rebuild for the rest of the
  day was suppressed.

  COVERAGE. Every VOD reported exactly 2.0h processed. section_duration
  defaulted to 7200s — chosen while iterating and never revisited. johnqt's
  4h50m watchparty had more than half of it never transcribed and produced
  zero cards.

Both failures are silent by construction, which is what makes them worth
pinning: nothing errored, and the absence of output is indistinguishable from
a quiet night.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import live_watch  # noqa: E402
from live_watch import deck_fingerprint  # noqa: E402


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(live_watch, "display_is_asleep", lambda: False)
    return {}


@pytest.fixture
def opens(monkeypatch):
    calls = []

    class Done:
        returncode = 0
        stderr = ""
        stdout = "   UserIsActive                   1\n"

    def fake(cmd, **kw):
        if cmd[:1] == ["open"]:
            calls.append(cmd)
        return Done()

    monkeypatch.setattr(live_watch.subprocess, "run", fake)
    return calls


def _write(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def test_a_rebuilt_deck_with_the_same_name_is_opened(tmp_path, state, opens):
    """The exact failure: sep02.html rebuilt at 13:05 after one at 12:12."""
    deck = _write(tmp_path / "sep02.html", "<html>morning deck</html>")
    assert live_watch.open_deck(deck, state) is True

    # Same path, new content — this is a different deck.
    _write(deck, "<html>afternoon deck with five cards</html>")
    assert live_watch.open_deck(deck, state) is True, \
        "a rebuilt deck was suppressed because the filename matched"
    assert len(opens) == 2


def test_the_identical_deck_is_not_reopened(tmp_path, state, opens):
    """Catch-up reruns on every restart; unchanged content must not reopen."""
    deck = _write(tmp_path / "sep02.html", "<html>same</html>")
    live_watch.open_deck(deck, state)
    assert live_watch.open_deck(deck, state) is False
    assert len(opens) == 1


def test_the_fingerprint_changes_with_content(tmp_path):
    deck = _write(tmp_path / "d.html", "one")
    first = deck_fingerprint(deck)
    _write(deck, "two, which is a different length")
    assert deck_fingerprint(deck) != first


def test_a_missing_deck_has_no_fingerprint(tmp_path):
    assert deck_fingerprint(tmp_path / "gone.html") == ""


def test_a_pending_deck_rebuilt_while_asleep_still_opens(tmp_path, state,
                                                        opens, monkeypatch):
    """Asleep -> rebuilt -> awake. The newer deck must not be skipped."""
    deck = _write(tmp_path / "sep02.html", "<html>first</html>")
    monkeypatch.setattr(live_watch, "display_is_asleep", lambda: True)
    live_watch.open_deck(deck, state)          # queued, not opened
    assert opens == []

    _write(deck, "<html>rebuilt overnight with more cards</html>")
    monkeypatch.setattr(live_watch, "display_is_asleep", lambda: False)
    assert live_watch.open_pending_deck(state) is True
    assert len(opens) == 1


# ------------------------------------------------------------- coverage


def test_a_full_watchparty_is_transcribed():
    """johnqt's 4h50m VOD returned 0 cards with 2h of it transcribed.

    Watchparties run 4-6 hours and the analysis is spread throughout, not
    front-loaded.
    """
    from run_batch import Job

    job = Job("johnqtcs", "2862901214")
    hours = job.section_duration / 3600
    assert hours >= 5, f"only {hours:.1f}h of each VOD would be transcribed"


def test_the_opening_half_hour_is_transcribed_without_losing_the_old_tail():
    """johnqt's Sep 12 opening held the only verified quote in his VOD.

    It began at 1256.7s, but every job started at 1800s.  Preserve the former
    6.5-hour end boundary while including openings: intros can contain the
    pro-scene discussion the desk is meant to prioritise.
    """
    from run_batch import Job

    job = Job("johnqtcs", "2872847771")
    assert job.section_start == 0
    assert job.section_start + job.section_duration >= 23_400
