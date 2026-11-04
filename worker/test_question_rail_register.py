"""The two-voice rail claims a second microphone only where one is declared.

On George's deck of 4 November it fired on 14 of 72 cards, including one whose
entire trigger was the word "Why?" and another on "So help me God, they nerfed
the Odin now? I'll legit freak out." A solo streamer reading chat questions
aloud and answering them is the dominant format on these channels, so the rail
was describing the format rather than a risk.

It still has a real job: some of these VODs are co-streams or declared stacks,
and bylining a co-host's words to the streamer is a serious misquote.
"""

import pytest

from substance import source_register, swallowed_question_note


SOLO_FALSE_POSITIVES = [
    ("Why? Because CS GO is 10 times the game CS 2 will ever be, bro.",
     "ardiis plays ranked", "#9, triggered by the single word 'Why?'"),
    ("So help me God, they nerfed the Odin now? I'll legit freak out. "
     "I hate your org.", "tarik stream", "#42"),
    ("We can all agree that t3xture's one of the best players in APAC, right? "
     "We can all agree.", "ardiis solo ranked", "#8"),
    ("How long is the qualifier chat? It's a couple days, right?",
     "Subroza ranked grind", "#26"),
]


@pytest.mark.parametrize("quote,title,card", SOLO_FALSE_POSITIVES)
def test_a_solo_title_does_not_get_a_co_host_claim(quote, title, card):
    assert swallowed_question_note(quote, title) is None, card


def test_a_declared_stack_keeps_its_note():
    """#70: "Aren't you going to post that 4k" is aimed at someone else."""
    quote = ("I'd rather cry or go to EMEA Than spend one day on NRG G out "
             "What time will the Live end today Aren't you going to post "
             "that 4k Lotus")
    note = swallowed_question_note(quote, "Timotino + friends 5 stack")
    assert note and "two people" in note


def test_the_rail_never_claims_a_missing_question_mark_on_a_punctuated_span():
    """The correction that kept this from shipping broken.

    The sentence "The transcriber left no question mark to go on" was written
    for the unpunctuated route. 121 of the 176 notes this rail emits are spans
    that DO carry a "?", and reading that sentence on one of them is the same
    kind of unfounded claim the change exists to remove.
    """
    quote = ("We can all agree that t3xture's one of the best players, right? "
             "And we can also agree that Caron is one of the best baiters. "
             "Aren't you going to post that 4k")
    note = swallowed_question_note(quote, "ardiis duo queue w/ someone")
    if note and "?" in quote:
        assert "left no question mark" not in note, note


def test_a_missing_title_is_unknown_not_solo():
    """A caller that forgets the title is told so, not quietly given solo."""
    assert source_register("")[0] == "unknown"
    assert source_register("ardiis plays ranked")[0] == "solo"


def test_with_a_bare_name_was_measured_and_left_out():
    """SECOND_MIC_TITLE catches "w/ X" and "with @X" but not "with Sideshow".

    That looks like a gap and is not worth closing: across the 41 distinct
    stream titles in the batch archive, ZERO carry a bare "with <roster name>"
    that the pattern calls solo, so a roster-backed widening buys no measured
    flag and only widens what the rail can get wrong. Recorded here so nobody
    re-proposes it from the shape of the regex alone.
    """
    from substance import SECOND_MIC_TITLE
    assert SECOND_MIC_TITLE.search("ranked w/ Sideshow")
    assert SECOND_MIC_TITLE.search("VCT watch with @sideshow")
    assert not SECOND_MIC_TITLE.search("Coach Mini watches VCT with Sideshow")
