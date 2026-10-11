"""Reading a card's age off its credit line.

The credit is the only date a card carries — "[TenZ Stream, Sep 1]" — and the
batch files behind them carry no date at all. So when build_deck globbed every
batch in /tmp, four ardiis cards from an Aug 31 watchparty went into a Sep 2
deck, each still correctly credited Aug 31. Nothing was wrong with the cards;
they were simply not today's.

The editor's rule: "ensure you do not send me quotes that are days old".

This is the second layer. build_deck now takes an explicit batch list, and
this catches anything that gets past it by another route.

Design note: a card whose date CANNOT be read is kept, not dropped. The guard
exists to catch old cards, not to silently discard good ones when the credit
format changes.
"""

from __future__ import annotations

from datetime import date

import pytest

from render_deck import card_age_days, drop_stale

TODAY = date(2026, 9, 2)


def card(credit: str) -> dict:
    return {"tweetDraft": f"🎙️ X on Y:\n\n\"a quote\"\n\n{credit}"}


@pytest.mark.parametrize("credit,age", [
    ("[TenZ Stream, Sep 2]", 0),
    ("[TenZ Stream, Sep 1]", 1),
    ("[ardiis Stream, Aug 31]", 2),
    ("[FNS Stream, Aug 30]", 3),
    ("[Zellsis Stream, Aug 1]", 32),
])
def test_age_is_read_from_the_credit_line(credit, age):
    assert card_age_days(card(credit), TODAY) == age


def test_the_interview_credit_format_parses():
    """Not every credit is "<name> Stream": clips carry a source note."""
    got = card_age_days(card("[Romanilly, Pedro Romero interview, Aug 31]"),
                        TODAY)
    assert got == 2


def test_a_year_boundary_is_not_read_as_the_future():
    """Credits carry no year; Dec 30 seen on Jan 2 is 3 days, not -363."""
    assert card_age_days(card("[X Stream, Dec 30]"), date(2027, 1, 2)) == 3


@pytest.mark.parametrize("draft", [
    "",
    "a quote with no credit at all",
    "🎙️ X on Y:\n\n\"quote\"\n\n[malformed",
    "🎙️ X on Y:\n\n\"quote\"\n\n[X Stream, Smarch 40]",
])
def test_an_unreadable_credit_returns_none(draft):
    assert card_age_days({"tweetDraft": draft}, TODAY) is None


def test_an_unreadable_credit_is_kept_not_dropped():
    """Dropping on a format change would lose good cards silently."""
    cards = [{"tweetDraft": "no credit here"}]
    fresh, stale = drop_stale(cards, 1.5, TODAY)
    assert len(fresh) == 1
    assert stale == []


def test_the_deck_that_shipped_is_filtered_correctly():
    """The real failure: 4 ardiis cards from Aug 31 in a Sep 2 deck."""
    cards = [
        card("[ardiis Stream, Aug 31]"),
        card("[ardiis Stream, Aug 31]"),
        card("[TenZ Stream, Sep 1]"),
        card("[ardiis Stream, Aug 31]"),
        card("[ardiis Stream, Aug 31]"),
    ]
    fresh, stale = drop_stale(cards, 1.5, TODAY)
    assert len(fresh) == 1, "only TenZ's card is from last night"
    assert len(stale) == 4
    assert all(age == 2 for _, age in stale)


def test_an_overnight_stream_is_not_stale():
    """A stream that ended at 3am is last night's, not yesterday's."""
    fresh, stale = drop_stale([card("[TenZ Stream, Sep 1]")], 1.25, TODAY)
    assert len(fresh) == 1


def test_no_limit_keeps_everything():
    cards = [card("[X Stream, Aug 1]"), card("[X Stream, Sep 1]")]
    fresh, stale = drop_stale(cards, 0, TODAY)
    assert len(fresh) == 2 and stale == []


def test_empty_input_is_safe():
    assert drop_stale([], 1.5, TODAY) == ([], [])
