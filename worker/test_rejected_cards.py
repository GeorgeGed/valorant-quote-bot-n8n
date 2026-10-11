"""Three cards the editor rejected by eye, turned into gates.

He quoted each one back:

  1. "some text is broken english"

     "When a team plays this level, like the G2 here, that they are playing
      well, all his players, and they have so much useful."

     A sentence with a word missing. It is verbatim — the transcriber lost the
     noun — but a card whose words do not parse is not publishable.

  2. "this is also broken text"

     "I actually Haven't had that much fun in a while.!
      Fun.
      Too fun.
      Most broken agent ever."

     Invented punctuation (".!") and three one-word sentences. The claim at the
     end is real; everything around it is the transcriber capturing excitement.

  3. "you forgot the context, or ignored it"

     Lead-in: "on a player thriving after moving to Europe"

     The subject was never named. NAMES_A_SUBJECT matched on the bare word
     "player", so the card looked as though it identified somebody and did
     not. The editor supplied the name himself: N4RRATE 🇺🇸, who moved to KC —
     and the transcript HAD it. The chat question named him, and the answer
     continued "good luck to KC and him at champs".

     He also restored two sentences the quote had dropped: "I'm happy for him.
     Sometimes things just don't work out, and that's okay."

The last one is the worst of the three. A broken sentence is visibly broken; a
card about an unnamed person reads as finished work and points at nobody. It
also cost the second photo — enrich_cards.about_person() reads the lead-in, so
naming the subject is what puts his picture on the card.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from substance import (  # noqa: E402
    lacks_substance,
    reads_as_fragments,
    reads_as_garbled,
)

# The three quotes exactly as published.
BROKEN_ENGLISH = (
    "When a team plays this level, like the G2 here, that they are playing "
    "well, all his players, and they have so much useful. If you are not at "
    "100%, you will not win."
)
FRAGMENTED = (
    "I actually Haven't had that much fun in a while.! Fun. Too fun. "
    "Most broken agent ever."
)
UNNAMED_SUBJECT = (
    "Seems like he needed a change of environment. And for whatever reason, "
    "Europe suits him pretty good, so good for him."
)


# ----------------------------------------------------- 1. broken english


def test_a_sentence_with_a_missing_word_is_held():
    held, why = lacks_substance(BROKEN_ENGLISH, "on facing elite teams like G2")
    assert held, "shipped a quote that does not parse"
    assert "parse" in why or "words were lost" in why


def test_the_quantifier_with_no_noun_is_caught():
    garbled, why = reads_as_garbled("they have so much useful")
    assert garbled
    assert why


# --------------------------------------------------------- 2. fragments


def test_invented_punctuation_is_held():
    held, why = lacks_substance(FRAGMENTED, "on Neon being overpowered")
    assert held, "shipped a quote with transcriber punctuation in it"
    assert "punctuation" in why


@pytest.mark.parametrize("bad", [
    "in a while.! fun",
    "big dough, no,!! is he",
    "I'm Sipin' We've been! out.",
])
def test_the_punctuation_shapes_the_transcriber_invents(bad):
    garbled, _ = reads_as_garbled(bad)
    assert garbled, f"{bad!r} read as clean"


def test_a_run_of_one_word_sentences_is_a_stutter():
    fragments, why = reads_as_fragments("Fun. Too fun. Most broken agent ever.")
    assert fragments
    assert "fragments" in why


def test_normal_short_emphasis_still_passes():
    """Real speech has short sentences. Two out of six is not a stutter."""
    fine = ("I think LEV are clear favourites to win the whole thing. "
            "It's not close. They have been the best team all season and "
            "nobody has answered them yet.")
    fragments, _ = reads_as_fragments(fine)
    assert not fragments


# ---------------------------------------------------- 3. unnamed subject


def test_a_generic_noun_is_flagged_for_the_editor():
    """THE regression: 'a player' made the card look identified.

    FLAGGED, not held. The editor fixed this exact card by hand in seconds
    because he could see it — holding it in code would have hidden a card that
    was one word from good. His rule: "err on the side of giving me more".
    """
    from substance import subject_flag

    flag = subject_flag(UNNAMED_SUBJECT,
                        "on a player thriving after moving to Europe")
    assert flag, "the editor was never told the subject is missing"
    assert "NAME THE SUBJECT" in flag

    held, _ = lacks_substance(
        UNNAMED_SUBJECT, "on a player thriving after moving to Europe")
    assert not held, "a fixable card was dropped instead of shown"


def test_the_same_quote_is_clean_once_the_subject_is_named():
    """The editor's corrected lead-in must be publishable AND unflagged."""
    from substance import subject_flag

    held, why = lacks_substance(UNNAMED_SUBJECT, "on N4RRATE moving to Europe")
    assert not held, f"held the corrected card: {why}"
    assert not subject_flag(UNNAMED_SUBJECT, "on N4RRATE moving to Europe")


@pytest.mark.parametrize("lead_in", [
    "on a player thriving after moving to Europe",
    "on a team improving this split",
    "on someone leaving the roster",
    "on a teammate stepping up",
])
def test_every_generic_lead_in_shape_is_flagged(lead_in):
    from substance import subject_flag

    flag = subject_flag(
        "They have been playing much better lately and it really shows.",
        lead_in)
    assert flag, f"{lead_in!r} shipped with no warning that it names nobody"


def test_a_roster_name_satisfies_the_subject_rule():
    """NAMES_A_SUBJECT is hand-written; the roster knows 3,732 players.

    Before this, "on N4RRATE moving to Europe" looked subject-less while
    "on a player thriving" passed — exactly backwards.
    """
    held, why = lacks_substance(
        "He has been the best part of that roster since he arrived there.",
        "on N4RRATE at KC")
    assert not held, why


def test_real_subjects_that_are_not_people_still_pass():
    """Cards about the meta or a tournament are legitimate."""
    for lead_in in ["on the current Neon meta", "on Champions viewership"]:
        held, why = lacks_substance(
            "Riot needs this tournament to break records or the numbers "
            "keep sliding down every single split.",
            lead_in)
        assert not held, f"{lead_in}: {why}"


# ------------------------------------------------- the published cards


@pytest.mark.parametrize("lead_in,quote", [
    ("on who wins Champions",
     "I think LEV are probably clear favorites to win the tournament. "
     "You can't say otherwise, I don't think, from an objective point of view."),
    ("on NRG and Nongshim's chances at Champions",
     "I think NRG are gonna do good. They are just a well-rounded team. "
     "And Nongshim. I think Nongshim is peaking again, and I think it's a "
     "good meta for them."),
    ("on VALORANT's declining viewership trend heading into Champs",
     "Need Champs to be a success. Riot Games needs Champs to have like an "
     "all-time viewership, or like break a few records viewership-wise."),
    ("on the value of watching lower-tier playoff games",
     "Masters and Champs games are way more fun to watch. They're way more "
     "hype, but getting insight on how these teams play and stuff, it's fun "
     "to learn."),
])
def test_the_editors_own_published_cards_all_still_pass(lead_in, quote):
    """New gates must not reject the standard they were derived from."""
    held, why = lacks_substance(quote, lead_in)
    assert not held, f"a published card would now be rejected: {why}"
