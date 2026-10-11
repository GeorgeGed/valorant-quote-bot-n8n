"""Nine of thirteen cards in the Sep 4 deck should never have been offered.

The run worked — s0m 4 cards, shanks 9, first clean pass after the download
lock. But reviewing the output against the transcript, only about four were
publishable. The rest fell into three groups, and every existing detector
scored them zero.

1. TRANSCRIPTION GARBLE that parses as English:
     "I think if I was lose, I think I would rage more off stream."
     "I'd probably be voicemand every game."
   A copula followed by a bare verb, and a word that does not exist. The
   verbatim check passes at 1.0 because the card matches what was HEARD; it
   cannot know the transcript is wrong.

2. SPANS CUT MID-WORD:
     "...you retain it better when you're, like, doing it. Though what"
   ends_mid_sentence returned False because "what" was in neither dangling
   list, and the string had no trailing punctuation to check.

3. REACTIONS TO THE MATCH IN PROGRESS:
     "There's a black hole on A every split game. You can't stop us."
     "I expect better of the champion. The champion."
     "I hate when we let it go out of hands in like the first three rounds."
     "I swear we're in such a bad lobby."
   No tactical jargon, so the play-by-play detector saw nothing. The tell is
   deixis — "this game", "us", "my team" — pointing at something the reader
   cannot see.

The rule these encode: a card must survive with no context but itself.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import safety  # noqa: E402
import substance  # noqa: E402


def blocked(quote: str) -> bool:
    """True when any gate would keep this card out of a deck."""
    if safety.is_running_commentary(quote):
        return True
    if substance.reads_as_garbled(quote)[0]:
        return True
    if substance.ends_mid_sentence(quote)[0]:
        return True
    return False


# ------------------------------------------------- what shipped and should not

SHIPPED_BUT_BROKEN = [
    pytest.param(
        "I think if I was lose, I think I would rage more off stream.",
        id="copula-plus-bare-verb"),
    pytest.param(
        "I think if I was playing solo Q off-stream, I'd actually be right. "
        "Yeah, I'd probably be voicemand every game.",
        id="voicemand-is-not-a-word"),
    pytest.param(
        "I feel like you retain it better when you're, like, doing it. Though what",
        id="cut-mid-word"),
    pytest.param(
        "There's a black hole on A every split game. You can't stop us.",
        id="live-map-control"),
    pytest.param(
        "I expect better of the champion. The champion.",
        id="mid-game-verdict"),
    pytest.param(
        "I hate when we let it go out of hands in like the first three rounds.",
        id="current-round-complaint"),
    pytest.param(
        "I swear we're in such a bad lobby. Like, I swear I have like, "
        "ascendance on my team. The way these guys are moving, they just move like bots.",
        id="teammate-rank-complaint"),
]


@pytest.mark.parametrize("quote", SHIPPED_BUT_BROKEN)
def test_a_broken_card_is_blocked(quote):
    assert blocked(quote), "this reached the editor and should not have"


# ------------------------------------------------------- what must still pass

WORTH_PUBLISHING = [
    pytest.param(
        "Two years ago when we used to play rank chat, every single game we "
        "would play against Asuna or Xander. We would play against Zbroza. "
        "We'd play against Marv. We'd play against everyone. But now everyone retired.",
        id="scene-has-changed"),
    pytest.param(
        "The longer gunfight is, it's like the chances the more experienced "
        "player wins goes up every second.",
        id="falsifiable-mechanic-claim"),
    pytest.param(
        "I'm 21 this year, but I just been playing since beta, so I'm like "
        "really, old at the game.",
        id="playing-since-beta"),
    pytest.param(
        "I think Shanks is the only player that actually takes energy out of me.",
        id="named-jab-at-another-streamer"),
    pytest.param(
        "I need to take another two weeks off of streaming, bro. Like, I "
        "completely forgot. You guys and how you guys are.",
        id="needs-a-break"),
]


@pytest.mark.parametrize("quote", WORTH_PUBLISHING)
def test_a_good_card_still_passes(quote):
    assert not blocked(quote), "a publishable card was blocked"


# ------------------------------------------- the distinctions worth defending


def test_a_take_signal_rescues_a_this_game_quote():
    """"this game" alone is not disqualifying — the subject matters.

    "this game is the worst meta all year" is about VALORANT in general and
    reads fine on a card. Only a verdict on the match in progress fails.
    """
    general = ("Honestly this game has the worst meta we've had all year, "
               "and nobody at Riot seems to care.")
    live, _ = safety.reacts_to_the_live_game(general)
    assert not live, "blocked a general take that happens to say 'this game'"


def test_the_live_game_detector_is_separate_from_play_by_play():
    """Two different failures; the new one has no tactical vocabulary."""
    quiet = "There's a black hole on A every split game. You can't stop us."
    assert safety.commentary_score(quiet)[0] == 0, \
        "if the old detector scores this, the new one is redundant"
    assert safety.reacts_to_the_live_game(quiet)[0]


def test_real_words_are_never_added_to_the_garbled_list():
    """A guard on my own past mistake.

    Putting a real English word in GARBLED_VOCABULARY silently eats good
    cards. Every entry must be a spelling that cannot occur.
    """
    for spelling in ("voicemand", "valerant", "phantum", "imortal"):
        assert substance.GARBLED_VOCABULARY.search(spelling), \
            f"{spelling} should be caught"
    for real in ("valorant", "phantom", "immortal", "ascendant", "duelist"):
        assert not substance.GARBLED_VOCABULARY.search(f"the {real} is"), \
            f"{real} is a real word and must never be in the garbled list"


def test_was_playing_is_not_flagged_as_broken():
    """The copula rule targets BARE verbs — inflected forms are correct English."""
    fine = "I was playing solo queue all weekend and it was fine."
    assert not substance.reads_as_garbled(fine)[0]
