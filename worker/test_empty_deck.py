"""An empty deck opened in Chrome, at midnight.

    "the html has luanched on google chrome but there's nothing there"

Two bugs, and the guard against exactly this existed and did not fire.

WHY IT WAS EMPTY. deck_card_count() read the enriched JSON, but the RENDERER
applies filters the JSON knows nothing about: --only-complete and
--max-age-days. Two johnqt cards from a Sep 1 VOD reached sep03-full.json, the
renderer dropped both as two days stale, and the count said 2. So "never open
an empty deck" read 2 and opened a 12 KB page with nothing in it.

The JSON count was an upper bound being used as the truth. Counting the
rendered HTML is the only number that matches what the editor sees.

WHY IT WAS MIDNIGHT. The delivery window is 09:00-10:00. A missed window
delivers late so an oversleeping laptop does not cost a whole day — but that
path had no upper bound, so it fired at 23:45. A deck at midnight is not a
morning deck, and the next window was nine hours away.
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import live_watch  # noqa: E402
from live_watch import (  # noqa: E402
    DELIVER_FROM_HOUR,
    DELIVER_TO_HOUR,
    LATE_DELIVERY_CUTOFF,
    deck_card_count,
)

CARD_HTML = """<html><body>
<div class="card"><div class="meta">one</div></div>
<div class="card"><div class="meta">two</div></div>
</body></html>"""

EMPTY_HTML = "<html><body><p>no cards</p></body></html>"


@pytest.fixture
def deck_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(live_watch, "DECK_DIR", tmp_path)
    return tmp_path


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 9, 4, hour, minute)


# --------------------------------------------------- counting what shipped


def test_an_empty_rendered_deck_counts_zero(deck_dir):
    """THE regression: the JSON said 2, the page had none."""
    (deck_dir / "sep03.html").write_text(EMPTY_HTML, encoding="utf-8")
    assert deck_card_count("sep03") == 0


def test_a_populated_deck_counts_its_cards(deck_dir):
    (deck_dir / "sep03.html").write_text(CARD_HTML, encoding="utf-8")
    assert deck_card_count("sep03") == 2


def test_a_legacy_held_card_counts_as_nonempty(deck_dir):
    html = '<html><body><div class="card voice-hold">held</div></body></html>'
    (deck_dir / "held.html").write_text(html, encoding="utf-8")
    assert deck_card_count("held") == 1


def test_a_missing_deck_counts_zero(deck_dir):
    assert deck_card_count("nothing-here") == 0


def test_the_count_ignores_the_enriched_json(deck_dir, tmp_path, monkeypatch):
    """The JSON is an upper bound. Only the HTML is what the editor sees."""
    batches = tmp_path / "batches"
    batches.mkdir()
    (batches / "sep03-full.json").write_text(
        '{"quotes": [{"a": 1}, {"b": 2}, {"c": 3}]}', encoding="utf-8")
    (deck_dir / "sep03.html").write_text(EMPTY_HTML, encoding="utf-8")

    assert deck_card_count("sep03") == 0, "counted the JSON, not the deck"


def test_an_empty_deck_is_never_opened(deck_dir, monkeypatch):
    """End to end: the guard has to actually fire now."""
    (deck_dir / "sep04.html").write_text(EMPTY_HTML, encoding="utf-8")
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches: deck_dir / "sep04.html")
    monkeypatch.setattr(live_watch, "recent_batches", lambda st, hours=20, now=None: [])
    opened = []
    monkeypatch.setattr(live_watch, "open_deck",
                        lambda deck, st, **_k: opened.append(deck) or True)
    monkeypatch.setattr(live_watch, "save_state", lambda st: None)

    assert live_watch.deliver({}, now=at(9, 30)) is None
    assert opened == [], "opened a deck with no cards in it"


# ------------------------------------------------------- when it delivers


@pytest.mark.parametrize("hour,delivers", [
    (3, False),    # overnight — work happens, nothing opens
    (8, False),    # before the window
    (9, True),     # the window
    (11, True),    # missed it, still a morning
    (13, True),    # last chance
    (14, False),   # afternoon: wait for tomorrow
    (18, False),
    (23, False),   # THE bug: this delivered at 23:45
])
def test_delivery_hours(hour, delivers, deck_dir, monkeypatch):
    (deck_dir / "sep04.html").write_text(CARD_HTML, encoding="utf-8")
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches: deck_dir / "sep04.html")
    monkeypatch.setattr(live_watch, "recent_batches", lambda st, hours=20, now=None: [])
    monkeypatch.setattr(live_watch, "open_deck", lambda deck, st, **_k: True)
    monkeypatch.setattr(live_watch, "save_state", lambda st: None)

    result = live_watch.deliver({}, now=at(hour))
    assert (result is not None) is delivers, (
        f"{hour:02d}:00 should {'deliver' if delivers else 'hold'}")


def test_the_late_window_closes_before_evening():
    assert DELIVER_FROM_HOUR < DELIVER_TO_HOUR <= LATE_DELIVERY_CUTOFF
    assert LATE_DELIVERY_CUTOFF <= 15, "a deck this late is not a morning deck"


def test_force_still_ignores_every_hour(deck_dir, monkeypatch):
    """--deliver-now must work at midnight when the editor asks."""
    (deck_dir / "sep04.html").write_text(CARD_HTML, encoding="utf-8")
    monkeypatch.setattr(live_watch, "build_deck",
                        lambda tag, batches: deck_dir / "sep04.html")
    monkeypatch.setattr(live_watch, "recent_batches", lambda st, hours=20, now=None: [])
    monkeypatch.setattr(live_watch, "open_deck", lambda deck, st, **_k: True)
    monkeypatch.setattr(live_watch, "save_state", lambda st: None)

    assert live_watch.deliver({}, force=True, now=at(23, 45)) is not None
