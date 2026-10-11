"""A card can verify word-for-word and still be unpostable.

The audit proves the card matches what the transcriber HEARD. It cannot prove
what was heard is what was SAID. When a stretch of audio is lost, the result
passes every structural filter — it names a subject, makes a claim, matches
the transcript exactly — and still reads as nonsense.

The editor caught these by eye: "18 is kinda broken with agent names".

The risk of this filter is the opposite of the risk it removes: reject too
eagerly and it eats real speech, which is messy by nature. So every case the
editor APPROVED is tested here too, and none of them may be caught.
"""

from __future__ import annotations

import pytest

from substance import lacks_substance, reads_as_garbled

# --------------------------------------------------------- must be rejected

GARBLED = [
    # The real one, from Sliggy's stream. Verified against the transcript;
    # the transcript itself is what is wrong.
    "I think it's the greatest bounce back. Like, let me know nothing about "
    "Valerant right there like it's crazy.",
    "He's the best Valorent player in the region by a mile.",
    "They were running a Vandel on defence every single round.",
]


@pytest.mark.parametrize("text", GARBLED)
def test_garbled_transcription_is_rejected(text):
    bad, why = reads_as_garbled(text)
    assert bad, f"should have been caught: {text}"
    assert why


def test_lacks_substance_rejects_it_too():
    """The filter has to be wired in, not merely available."""
    text = ("I think it's the greatest bounce back. Like, let me know nothing "
            "about Valerant right there like it's crazy.")
    bad, why = lacks_substance(text, "KC's journey from laughingstock to champions")
    assert bad
    assert "not a real spelling" in why


# ------------------------------------------------- must NOT be rejected

APPROVED_BY_THE_EDITOR = [
    # "perfect example, more like this"
    "Too many mistakes that they're making individually. Like, if I had to "
    "pinpoint one thing, it's the same thing that's held them back this whole "
    "time, which is overheating.",
    # "good, perfect quote"
    "dgzin, actually on paper, is looking better. He's played less matches "
    "than aspas throughout this year. Has had more first kills versus aspas.",
    # "johnqt is good"
    "Everyone expects me to go plus 30 every single game and it's just not "
    "realistic when I'm playing the initiator role for this team.",
    # Correctly spelled game name must never trip the filter.
    "VALORANT is a harder game to watch than Counter-Strike, honestly.",
    "The Valorant Champions Tour format rewards consistency over peaks.",
    # Real speech is repetitive and messy — that is not corruption.
    "The the best team in the world right now is clearly Paper Rex.",
    "I mean, I I think they just played it better than us on defence.",
    "It's a a really weird map for that composition.",
]


@pytest.mark.parametrize("text", APPROVED_BY_THE_EDITOR)
def test_real_speech_survives(text):
    """Speech is messy. Stutters, repetition and filler are not failures.

    Rejecting these would be worse than the bug being fixed: the editor asked
    for volume, and a filter that eats good cards is invisible in a way a
    broken card on the page is not.
    """
    bad, why = reads_as_garbled(text)
    assert not bad, f"false positive on real speech: {why}"


def test_the_filter_is_narrow_by_design():
    """Only impossible spellings, never a guess at meaning.

    'Vipers' was reverted once already because the transcript really said
    Vipers — repairing plausible words breaks true quotes.
    """
    # A plausible-but-odd word is left alone; only impossible ones are caught.
    bad, _ = reads_as_garbled("They were farming ores all game, apparently.")
    assert not bad
