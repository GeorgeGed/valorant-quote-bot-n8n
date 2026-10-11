"""A name the transcriber invented is not a name.

Three cards shipped in one automatic deck leaning on people who do not exist:

    "That's an all time low, like, causey."
    "...into fucking Brimsyio Q stack to me every day."
    "...playing aspas and fucking, and Dirk it into..."

Each reads as a real player being addressed, so the card looks like a genuine
take until you go looking for the player. The existing garbled check could not
catch them: it knows misspellings of words the desk knows ("valerant",
"jewelist"), and these are the opposite failure — a plausible-looking name with
nothing behind it.

This FLAGS rather than rejects. A player signed last week is not in the roster
either, and silently dropping a card about them repeats the blanket agent
exclusion that would have killed every card about LEV's Neon.

Measured on every quote on disk: 4 of 76 flagged, all four genuine
transcription failures, no real handle touched.
"""

from __future__ import annotations

import pytest

from substance import names_nobody_real


@pytest.mark.parametrize("text,name", [
    ("That's an all time low, like, causey. That's an all time.", "causey"),
    ("I've been playing aspas and fucking, and Dirk it into fucking "
     "Brimsyio Q stack to me every day.", "Brimsyio"),
    ("bro, cosy, this will happen to you one there?", "cosy"),
])
def test_invented_names_are_flagged(text, name):
    flagged, why = names_nobody_real(text)
    assert flagged
    assert name in why


@pytest.mark.parametrize("text", [
    "I was playing with aspas and he was insane",
    "going up against Derke in that series",
    "like Boaster said on stream",
    "beat Sentinels in the final",
    "with zellsis on the roster",
    "playing with fucking aspas again",
    "beat fucking Sentinels last night",
])
def test_real_handles_are_never_flagged(text):
    """The roster has 3,802 names; none of them may trip this."""
    flagged, why = names_nobody_real(text)
    assert not flagged, why


@pytest.mark.parametrize("text", [
    "like actually insane movement",
    "into something completely different",
    "with everything they had",
    "bro this meta is broken",
    "like really good players",
    "with better positioning than last split",
])
def test_ordinary_words_are_not_names(text):
    flagged, why = names_nobody_real(text)
    assert not flagged, why


def test_a_contraction_is_not_a_name():
    """"like you're drunk" flagged the strongest card in the deck."""
    text = ("If you guys think zekken is staying on MIBR after this year, "
            "you're, drunk. Like, you're just wrong.")
    flagged, why = names_nobody_real(text)
    assert not flagged, why


def test_an_empty_quote_is_safe():
    assert names_nobody_real("") == (False, "")
    assert names_nobody_real(None) == (False, "")


def test_short_tokens_are_ignored():
    """Two- and three-letter words are noise, not handles."""
    flagged, _ = names_nobody_real("like a bro on the site")
    assert not flagged


def test_it_flags_rather_than_rejects():
    """The signature returns a reason for the editor, not a drop."""
    flagged, why = names_nobody_real("like, causey, that's rough")
    assert flagged
    assert isinstance(why, str) and why


def test_a_player_the_roster_knows_is_never_an_invention():
    """inspire is in the roster with his nationality unverified, which is a different
    question from whether he exists. His card read "'Inspire' is not a player, team,
    or word" on George's deck of 28 September 2026."""
    flagged, _ = names_nobody_real(
        "Here's the problem with Inspire. They have this predetermined image in their "
        "brain of what Inspire is like on teams.")
    assert flagged is False


def test_the_games_own_name_is_not_an_invented_person():
    for quote in ["You can never win with Valorant people You can never win bro",
                  "Larry Banks might be the worst like Tier 2 whatever pro player"]:
        flagged, why = names_nobody_real(quote)
        assert flagged is False, why
