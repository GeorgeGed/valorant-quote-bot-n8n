"""Record claims go to Verify, not straight to the deck.

The rules say any "first/most/only/record/best ever" claim is flagged before
publishing. That check was never implemented, and the desk shipped

    "G2, who have never missed a final here."

as an EVERGREEN card — a factual assertion about a team's whole history,
said by a streamer mid-watchparty, verified by nothing. Evergreen is exactly
where this matters: a match reaction ages out in a day, a wrong record claim
stays wrong.

These are flagged, never dropped. Plenty of good takes rest on a real record;
the point is that a human checks it first.

The line that matters is opinion vs. record. "They're the best team in the
world" is a take and needs no fact-check. "They have never missed a final" is
a claim you could look up and be wrong about.
"""

from __future__ import annotations

import pytest

from substance import makes_a_checkable_record_claim


@pytest.mark.parametrize("quote", [
    "G2, who have never missed a final here.",
    "PRX have never won a Masters.",
    "He's the first player ever to do that.",
    "They win every single time they play Ascent.",
    "aspas is the greatest of all time.",
    "They went undefeated in groups.",
    "the only team to beat them twice",
    "no team has ever come back from that",
])
def test_a_checkable_record_is_flagged(quote):
    claimed, why = makes_a_checkable_record_claim(quote)
    assert claimed is True
    assert "VERIFY" in why


@pytest.mark.parametrize("quote", [
    "They're the best team in the world right now.",
    "I think Jirwin is very good.",
    "Too many mistakes that they're making individually.",
    "Everyone in the game shit, but most people are brilliant players.",
    "I couldn't be a coach, because I'd just get on the stage.",
    "That's the only map where I think PRX look decent.",
])
def test_an_opinion_is_not_a_record_claim(quote):
    """Opinions are the desk's whole product — they must not all get flagged.

    "best team in the world" is a take. "never missed a final" is a fact.
    """
    claimed, why = makes_a_checkable_record_claim(quote)
    assert claimed is False, why


def test_the_reason_quotes_the_phrase_that_triggered_it():
    """A flag the editor cannot act on is noise."""
    _, why = makes_a_checkable_record_claim("G2 have never missed a final.")
    assert "never missed" in why


def test_empty_text_is_safe():
    assert makes_a_checkable_record_claim("") == (False, "")
    assert makes_a_checkable_record_claim(None) == (False, "")


def test_flagging_does_not_reject():
    """The contract: this returns a flag, and the caller keeps the card."""
    claimed, why = makes_a_checkable_record_claim("They are undefeated.")
    assert claimed is True
    assert why and not why.lower().startswith("reject")


@pytest.mark.parametrize("quote", [
    # Every one of these was flagged on George's deck of 28 September 2026 and none
    # of them claims anything a reader could look up.
    "Every time you watch this team it's just the Meteor show",
    "I was happy in the first half with the calling from T1's side",
    "On most maps, they play double duelist, yeah.",
    "For T1 they are a defender sided team That's the only copium I got right now",
    "This is America's best region so far but it's only been one match",
    "So basically foot can only beat up on bottom two teams at the tournament",
    "I think the only surprise would be Liquid over G2",
])
def test_ordinary_speech_is_not_a_record_claim(quote):
    claimed, _ = makes_a_checkable_record_claim(quote)
    assert claimed is False


@pytest.mark.parametrize("quote", [
    # And these two carried no note at all, though both are countable.
    "15 out of 16 wins now for 100 Thieves as well?",
    "Eight rounds is the most the only Chinese team has scored in any map so far",
])
def test_a_count_claim_is_flagged(quote):
    claimed, why = makes_a_checkable_record_claim(quote)
    assert claimed is True
    assert "VERIFY" in why
