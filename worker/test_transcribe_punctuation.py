"""Punctuation must survive a whole chunk, not just its opening minutes.

George pasted a 12-card deck on 15 October 2026 in which card 10 read
"Sky is just the most broken, broken agent in the game, possibly." while cards
2 and 11 had no comma or full stop anywhere and read as word soup. Cards 5 and
6 settled it: same speaker, same VOD, same 19.5-minute chunk, one punctuated
and one not.

Measured against the three real batch files
(gs://polymarketval-quote-state/work/c-{subroza-2900689388,johnqtcs-2900291990,
zellsis-2901016504}.json): 55,076 of 67,128 transcript words carried no
punctuation, and punctuation survived only a PREFIX of each chunk before dying.
JohnQT's chunk 6 died 267s in. Card 5 sits 203s into it and is punctuated; card
6 sits 1007s in and is not. All 13 stored quotes fit that prefix rule.

The cause was `_restore_punctuation` walking one cursor that advanced only on a
match. whisper-1 writes a hyphenated compound as one segment token
("off-angle.") while the word array splits it into "off" and "angle", so the old
fuzzy three-character-prefix branch respelled "off" as "off-angle." and left
"angle" parked with nothing left to match it. Punctuation was then dead for the
rest of the chunk, and the rewrite put 25 tokens the speakers never said into
this deck's transcripts: "one-way way", "re-smoke smoke", "Yep-ers. ers",
"anti-cheat cheaters", "1-4. 4".

These tests pin both halves: punctuation reaches the end of the stream, and no
word is ever respelled.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import audit  # noqa: E402
from matching import Word, find_quote  # noqa: E402
from transcribe import _restore_punctuation, _words_from_openai  # noqa: E402

PUNCT = re.compile(r"[.,!?;:]")


def words_of(spoken: str) -> list[Word]:
    """A whisper-1 shaped word array: real timings, no punctuation at all."""
    return [
        Word(token, index * 1.0, index * 1.0 + 0.5)
        for index, token in enumerate(spoken.split())
    ]


def rendered(words: list[Word]) -> str:
    return " ".join(w.text for w in words)


# --------------------------------------------------------------- the defect

def test_a_split_compound_does_not_kill_the_rest_of_the_chunk():
    """The JohnQT chunk-6 shape, which cost this deck 82% of its punctuation.

    "off-angle." is one segment token over two word tokens. Everything after it
    used to come out bare; it must now be punctuated right to the last word.
    """
    words = words_of(
        "have a video I'm off angle hookah hookah hookah "
        "yeah yeah nah I'm gonna throw a slight"
    )
    segments = [
        {"text": "have a video? I'm off-angle. hookah. hookah. hookah."},
        {"text": "Yeah yeah. Nah. Yeah, I'm gonna throw a slight."},
    ]

    out = _restore_punctuation(words, segments)
    text = rendered(out)

    assert text.endswith("slight."), f"punctuation died before the end: {text!r}"
    # The far half of the stream is what used to be lost wholesale.
    assert PUNCT.search(rendered(out[9:])), f"second half unpunctuated: {text!r}"


def test_no_word_is_ever_respelled():
    """The module promises the wording is untouched. The old fuzzy branch lied.

    Every real artifact from the 15 October deck is pinned here: the compound
    must never be written over the first half of the pair.
    """
    cases = [
        ("I'm off angle hookah", "I'm off-angle. hookah."),
        ("good ass one way way", "Good ass one-way way."),
        ("wow 1 4 i didn't see him", "Wow, 1-4. I didn't see him."),
        ("rolling K 3 or is it", "Rolling K-3. Or is it"),
        ("two guys from Ottawa 6 13 bro", "two guys from Ottawa 6-13, bro."),
        ("I'm gonna re smoke smoke it", "I'm gonna re-smoke smoke, it."),
        ("they ban the anti cheat cheaters", "they ban the anti-cheat cheaters,"),
    ]
    for spoken, segment_text in cases:
        words = words_of(spoken)
        out = _restore_punctuation(words, [{"text": segment_text}])

        assert len(out) == len(words), f"word count changed for {spoken!r}"
        for before, after in zip(words, out):
            bare = after.text.rstrip(".,!?;:")
            # Compared without case on purpose. Restoration also hands back the
            # capital the segment text had, which audit.py cannot see because it
            # compares lower-cased words. The letters, and their order, are what
            # must never move: "wow" may come back as "Wow," and never as
            # "one-way" or "anti-cheat".
            assert bare.lower() == before.text.lower(), (
                f"{before.text!r} was respelled as {after.text!r} "
                f"from segment {segment_text!r}"
            )
            assert len(bare) == len(before.text), (
                f"{before.text!r} grew into {after.text!r} "
                f"from segment {segment_text!r}"
            )


def test_every_available_mark_past_a_compound_is_restored():
    """Pins the number, because the old code scored zero here.

    Faithful replay of JohnQT's real chunk-6 death point: whisper-1 wrote
    "Rolling K-3." as one segment token while the word array held "K" and "3",
    followed by a real stretch of that VOD where its punctuation did survive.
    The shipped version restored 0 of the 21 marks after the compound and
    invented the token "K-3."; every one of them must now land.
    """
    spoken = (
        "on Twitter Rolling K 3 "
        "Wraith's outside shower You don't have to bring the bug "
        "I'm gonna rotate this guy I just got my Ezo "
        "I'm gonna rotate this one Yeah here yeah here "
        "I'm gonna play my Molotov Hold your showers"
    )
    segment_text = (
        "on Twitter. Rolling K-3. "
        "Wraith's outside shower. You don't have to bring the bug. "
        "I'm gonna rotate this guy. I just got my Ezo. "
        "I'm gonna rotate this one. Yeah, here, yeah, here. "
        "I'm gonna play my Molotov. Hold your showers."
    )
    words = words_of(spoken)
    available = len(PUNCT.findall(segment_text))
    out = _restore_punctuation(words, [{"text": segment_text}])

    restored = sum(1 for w in out if PUNCT.search(w.text))
    assert restored == available, (
        f"restored {restored} of {available} available marks: {rendered(out)!r}"
    )
    # And none of it came from respelling a word.
    for before, after in zip(words, out):
        assert after.text.rstrip(".,!?;:") == before.text


def test_a_compound_gives_its_stop_to_the_last_word_of_the_group():
    """"off-angle." ends after "angle", so that is where the full stop belongs."""
    out = _restore_punctuation(
        words_of("I'm off angle hookah"),
        [{"text": "I'm off-angle. hookah."}],
    )
    assert [w.text for w in out] == ["I'm", "off", "angle.", "hookah."]


def test_a_word_the_segments_never_had_does_not_park_the_alignment():
    """Fault in isolation: one unaccounted word used to cost the whole chunk."""
    out = _restore_punctuation(
        words_of("i think it is uh completely broken and i hate it so much"),
        [{"text": "I think it is completely broken. And I hate it, so much."}],
    )
    text = rendered(out)
    assert "broken." in text and "it," in text and text.endswith("much."), text


def test_one_segment_token_over_seven_word_tokens():
    """Zellsis spelling his own name out: "p-o-p-m-o-n-z?" against seven words."""
    out = _restore_punctuation(
        words_of("uh popmons p o p m o n z of party my once"),
        [{"text": "uh, popmons? p-o-p-m-o-n-z? of party, my once."}],
    )
    text = rendered(out)
    assert "z?" in text, f"the group's question mark was lost: {text!r}"
    assert text.endswith("once."), f"alignment jammed on the spelling: {text!r}"


def test_genuine_wording_divergence_costs_only_its_own_stretch():
    """"it is" vs "it's" is a real disagreement. It must not be contagious."""
    out = _restore_punctuation(
        words_of("it is on me it is on me droning droning not breaking"),
        [{"text": "It's on me, it's on me. Droning, droning, not breaking."}],
    )
    text = rendered(out)
    assert text.endswith("breaking."), f"divergence spread: {text!r}"
    assert "droning," in text, text


def test_two_quotes_from_one_chunk_are_both_punctuated():
    """The card 5 / card 6 story: same chunk, same speaker, same treatment.

    Card 5 sat 203s into JohnQT's chunk 6 and shipped punctuated; card 6 sat
    1007s in and shipped as word soup. Both proposals must now rebuild with
    sentence punctuation out of the same word array.
    """
    spoken = (
        "this agent is so shit what does my agent even do my abilities are so bad "
        + "yeah " * 40
        + "honestly playing this agent when I don't even want to play the game "
        "is like questionable like he nades why would I buy any of his utility"
    )
    segments = [
        {"text": "This agent is so shit. What does my agent even do? "
                 "My abilities are so bad."},
        {"text": " ".join(["Yeah."] * 40)},
        {"text": "Honestly playing this Agent when I don't even want to play "
                 "the game is like questionable. Like, he nades. Why would I "
                 "buy any of his utility?"},
    ]
    words = _restore_punctuation(words_of(spoken), segments)

    early = find_quote("this agent is so shit what does my agent even do", words)
    late = find_quote(
        "honestly playing this agent when I don't even want to play the game "
        "is like questionable",
        words,
    )
    assert early is not None and late is not None
    assert PUNCT.search(early.verbatim_quote), early.verbatim_quote
    assert PUNCT.search(late.verbatim_quote), (
        "the later quote in the chunk is still word soup: "
        f"{late.verbatim_quote!r}"
    )


# ------------------------------------------------- contracts the auditor needs

def test_word_count_and_timestamps_are_untouched():
    """Timestamps are the evidence. Restoration may only add trailing marks."""
    words = words_of("have a video I'm off angle hookah yeah nah")
    out = _restore_punctuation(words, [{"text": "have a video? I'm off-angle. hookah. Yeah. Nah."}])

    assert len(out) == len(words)
    for before, after in zip(words, out):
        assert (after.start, after.end) == (before.start, before.end)


def test_the_auditor_rederives_the_same_tokens():
    """audit.py rebuilds the quote from these same words and compares.

    It strips sentence-final punctuation, so a donated tail must be invisible to
    it. If this fails, every card the fix punctuates would be rejected.
    """
    bare = words_of("sky is just the most broken broken agent in the game possibly")
    restored = _restore_punctuation(
        bare,
        [{"text": "Sky is just the most broken, broken agent in the game, possibly."}],
    )
    assert rendered(restored) != rendered(bare), "nothing was restored; test is vacuous"
    assert audit.meaningful(rendered(restored)) == audit.meaningful(rendered(bare))

    match = find_quote("sky is just the most broken broken agent in the game possibly", restored)
    assert match is not None
    span = " ".join(w.text for w in restored)
    assert audit.meaningful(match.verbatim_quote) == audit.meaningful(span)


def test_a_leading_dot_is_never_created():
    """audit.py keeps ".6" and "6" apart on purpose. Only tails may be donated."""
    out = _restore_punctuation(
        words_of("i did say 6 6 half"),
        [{"text": "I did say 6 .6 half."}],
    )
    assert [w.text for w in out] == ["I", "did", "say", "6", "6", "half."]


def test_a_dot_run_never_becomes_the_cut_marker():
    """"..." is reserved: matching.find_quote prints it for a stretch left out.

    Donating one from the segment text would tell a reader the card was cut when
    it was not.
    """
    out = _restore_punctuation(
        words_of("this baby's so sad it's like 11 16"),
        [{"text": "This baby's so sad, it's like... 11-16,"}],
    )
    assert "..." not in rendered(out), rendered(out)
    assert "like." in rendered(out), rendered(out)


def test_restoration_is_idempotent():
    """A second pass must not stack a second full stop onto the same word."""
    segments = [{"text": "Sky is just the most broken, broken agent, possibly."}]
    once = _restore_punctuation(
        words_of("sky is just the most broken broken agent possibly"), segments)
    twice = _restore_punctuation(once, segments)
    assert rendered(once) == rendered(twice)


# ------------------------------------------------------------ degenerate input

def test_missing_or_empty_segments_leave_the_words_alone():
    words = words_of("they're not doing shit dude")
    for segments in ([], [{"text": ""}], [{"text": "   "}], [{}]):
        out = _restore_punctuation(words, segments)
        assert rendered(out) == rendered(words), segments


def test_segments_may_be_sdk_objects_not_dicts():
    """The OpenAI SDK hands back objects; only the tests pass dicts."""

    class Segment:
        def __init__(self, text):
            self.text = text

    out = _restore_punctuation(
        words_of("they're not doing shit dude every fucking game is shit"),
        [Segment("They're not doing shit dude, every fucking game is shit.")],
    )
    assert rendered(out).endswith("shit."), rendered(out)


def test_words_from_openai_restores_through_the_payload_path():
    """The whole hosted path, with the offset applied and punctuation restored."""
    payload = {
        "words": [
            {"word": "they're", "start": 0.0, "end": 0.4},
            {"word": "not", "start": 0.4, "end": 0.6},
            {"word": "doing", "start": 0.6, "end": 0.9},
            {"word": "shit", "start": 0.9, "end": 1.2},
            {"word": "dude", "start": 1.2, "end": 1.5},
        ],
        "segments": [{"text": "They're not doing shit, dude."}],
    }
    out = _words_from_openai(payload, offset=1155.0)

    assert [w.text for w in out] == ["They're", "not", "doing", "shit,", "dude."]
    assert out[0].start == 1155.0, "the chunk offset must still be applied"


# ------------------------------------------------------------------- capitals
#
# 15 October 2026. The rewrite above stopped copying the whole segment token,
# which was the bug and also the only thing putting capitals into a card.
# Measured on the three real batch files: whisper's word array for these VODs
# carries neither punctuation nor capitals, and the proof is JohnQT's chunk 0,
# where the old cursor died at t=46s and every one of the ~1,180 stored words
# after it is bare lowercase, 57 standalone "i" among them, while the 840
# capitalised "I" elsewhere in that file are all copies the old code made from
# the segment text. Rebuilding all 13 of the deck's quotes without this: every
# card came out entirely lowercase.


def test_capitals_come_back_with_the_punctuation():
    """Card 1 of the 15 October deck, rebuilt from a whisper-shaped array."""
    out = _restore_punctuation(
        words_of("i genuinely think i have the hardest valorant games of all time"),
        [{"text": "I genuinely think I have the hardest Valorant games of all time."}],
    )
    assert rendered(out) == (
        "I genuinely think I have the hardest Valorant games of all time."
    ), rendered(out)


def test_a_capital_is_never_taken_away():
    """Strictly additive. A team name the word array got right must survive."""
    out = _restore_punctuation(
        words_of("NRG were insane there"),
        [{"text": "nrg were insane there."}],
    )
    assert [w.text for w in out] == ["NRG", "were", "insane", "there."]


def test_a_capital_is_never_donated_across_a_respelling():
    """The compound case must stay off limits for case as well as for letters.

    "off" and "Off-angle." are not the same letters, so nothing is taken from
    it: that is the respelling the rewrite exists to stop.
    """
    out = _restore_punctuation(
        words_of("i'm off angle hookah"),
        [{"text": "I'm Off-angle. hookah."}],
    )
    assert [w.text for w in out] == ["I'm", "off", "angle.", "hookah."]


def test_the_auditor_rederives_the_same_tokens_through_a_capital():
    """Case must be invisible to audit.py, or every card it fixes is rejected."""
    bare = words_of("i genuinely think i have the hardest valorant games")
    restored = _restore_punctuation(
        bare,
        [{"text": "I genuinely think I have the hardest Valorant games."}],
    )
    assert rendered(restored) != rendered(bare), "nothing was restored; test is vacuous"
    assert audit.meaningful(rendered(restored)) == audit.meaningful(rendered(bare))

    match = find_quote("i genuinely think i have the hardest valorant games", restored)
    assert match is not None
    assert audit.meaningful(match.verbatim_quote) == audit.meaningful(
        " ".join(w.text for w in restored))


def test_the_rails_that_read_capitals_see_them_again():
    """Two gates downstream treat a capital as evidence, so pin both.

    editorial.unknown_capitalised_names caught the three invented names on this
    deck (NoCom, Quintree, Thunderpik) and substance.speech_clauses breaks a
    clause on a mid-line capital. Both go blind on an all-lowercase card.
    """
    import substance  # noqa: PLC0415
    from editorial import unknown_capitalised_names  # noqa: PLC0415

    out = _restore_punctuation(
        words_of("it's a nocom dc quintree thunderpik just pick your poison brother"),
        [{"text": "It's a NoCom DC Quintree Thunderpik Just pick your poison brother"}],
    )
    body = rendered(out)
    assert unknown_capitalised_names(body) == ["NoCom", "Quintree", "Thunderpik"], body
    assert len(substance.speech_clauses(body)) > 1, body
