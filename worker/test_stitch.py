"""Consecutive takes on one thought belong on one card.

George published deck cards 8 and 11 of 2 October as a single tweet. They were
six seconds apart in the same stream, from the same speaker, mid-thought. He did
the same with cards 24 and 26, and summed the batch up as:

    "we are missing context from a lot of these quotes to try and make them
    shorter, when really it's better to make them longer to include the full
    context"

These tests pin the join and, more importantly, pin every case where the join
must be refused — a merge that reaches too far would put words in a speaker's
mouth, which is the one failure this repo will not ship.

The bound came out of a dry run over 22 real batches rather than out of a
guess. The first version allowed a 20-word bridge and merged four cards on
ardiis's stream that absorbed his co-host ("No no I I mean yeah I agree") and
the broadcast ("Funneling these orbs over Goes for four") into quotes attributed
to him. Measured, the gaps are either 0-2 words of silence and filler or 8 words
and up of somebody else talking, with nothing in between.
"""

import editorial as ed
from matching import Word
from stitch import stitch_adjacent_quotes

SPEAKER = "tenz"


def words_from(text: str, start: float = 0.0, per_word: float = 0.4) -> list[Word]:
    """A transcript of evenly spaced word tokens."""
    out = []
    at = start
    for token in text.split():
        out.append(Word(text=token, start=at, end=at + per_word))
        at += per_word
    return out


def quote_at(words: list[Word], lo: int, hi: int, **extra) -> dict:
    """A pipeline quote covering words[lo:hi] — as the matcher would emit it."""
    quote = {
        "startSeconds": words[lo].start,
        "endSeconds": words[hi - 1].end,
        "verbatimQuote": " ".join(w.text for w in words[lo:hi]),
        "tweetDraft": "",
        "leadIn": "on the state of the meta",
        "corrections": [],
        "verify": [],
        "transcriptConfidence": 0.95,
        "shelfLife": "days",
        "_rank": 1.0,
    }
    quote.update(extra)
    return quote


# Two takes with nothing but a pause between them.
TAKE_A = "Jett is still the best duelist in the game right now"
TAKE_B = "and every single team that drops her is going to regret it by playoffs"
TRANSCRIPT = f"{TAKE_A} {TAKE_B}"
A_WORDS = len(TAKE_A.split())
B_WORDS = len(TAKE_B.split())

# ardiis, 3 October: two takes 2.8s apart with his co-host agreeing in the gap.
# Merging across this would quote the co-host as ardiis.
CO_HOST_A = (
    "I think a lot of European players would go but they just don't get the offers from China"
)
CO_HOST_BRIDGE = "No no I I mean yeah I agree"
CO_HOST_B = (
    "But the only people that would actually go to China is the people who can't make it in T1"
)
CO_HOST_TRANSCRIPT = f"{CO_HOST_A} {CO_HOST_BRIDGE} {CO_HOST_B}"
CO_A = len(CO_HOST_A.split())
CO_B_START = CO_A + len(CO_HOST_BRIDGE.split())


def test_two_takes_seconds_apart_become_one_card():
    words = words_from(TRANSCRIPT)
    first = quote_at(words, 0, A_WORDS)
    second = quote_at(words, A_WORDS, A_WORDS + B_WORDS)

    out, absorbed = stitch_adjacent_quotes(
        [first, second], words, speaker=SPEAKER, max_chars=280
    )

    assert absorbed == 1
    assert len(out) == 1
    card = out[0]
    assert "best duelist" in card["verbatimQuote"]
    assert "regret it by playoffs" in card["verbatimQuote"]
    assert card["endSeconds"] == second["endSeconds"]
    assert any("STITCHED" in note for note in card["verify"])


def test_the_merged_quote_is_the_transcript_not_a_concatenation():
    words = words_from(TRANSCRIPT)
    out, _ = stitch_adjacent_quotes(
        [quote_at(words, 0, A_WORDS), quote_at(words, A_WORDS, A_WORDS + B_WORDS)],
        words, speaker=SPEAKER, max_chars=280,
    )
    stitched = out[0]["verbatimQuote"]
    full = " ".join(w.text for w in words)
    assert stitched in full, "every word, in transcript order, with nothing invented"


def test_takes_far_apart_stay_separate():
    words = words_from(TRANSCRIPT) + words_from("and that is why Abyss should be removed", start=60.0)
    first = quote_at(words, 0, A_WORDS)
    far = quote_at(words, A_WORDS + B_WORDS, A_WORDS + B_WORDS + 7)  # a minute later: a different thought

    out, absorbed = stitch_adjacent_quotes(
        [first, far], words, speaker=SPEAKER, max_chars=280
    )
    assert absorbed == 0
    assert len(out) == 2


def test_a_bridge_holding_the_co_hosts_voice_is_refused():
    """The case that shipped in the dry run, kept as a test.

    The gap is 2.8 seconds — well inside the time window — and holds eight
    words of ardiis's co-host agreeing with him. The transcript has no marker
    for the change of voice, so the only defence is the length of the bridge.
    """
    words = words_from(CO_HOST_TRANSCRIPT)
    first = quote_at(words, 0, CO_A)
    second = quote_at(words, CO_B_START, len(words))

    out, absorbed = stitch_adjacent_quotes(
        [first, second], words, speaker=SPEAKER, max_chars=600
    )
    assert absorbed == 0, "merging here attributes the co-host's words to the speaker"
    assert len(out) == 2
    assert all("I agree" not in q["verbatimQuote"] for q in out)


def test_a_short_bridge_of_filler_is_allowed_through():
    # "I'm like," between two takes is the speaker's own stumble, not a voice.
    words = words_from(
        "G2 looked completely lost out there I'm like, they have no idea what to do on defence"
    )
    out, absorbed = stitch_adjacent_quotes(
        [quote_at(words, 0, 6), quote_at(words, 8, 17)],
        words, speaker=SPEAKER, max_chars=600,
    )
    assert absorbed == 1
    assert len(out) == 1


def test_a_merge_that_will_not_fit_the_card_is_refused():
    words = words_from(TRANSCRIPT)
    out, absorbed = stitch_adjacent_quotes(
        [quote_at(words, 0, A_WORDS), quote_at(words, A_WORDS, A_WORDS + B_WORDS)],
        words, speaker=SPEAKER, max_chars=100,
    )
    assert absorbed == 0
    assert len(out) == 2


def test_a_speaker_turn_in_the_bridge_is_refused():
    # The gap is where another voice shows up. Merging across it would quote
    # someone else under this speaker's name.
    text = "Jett is still the best " + ed.SPEAKER_TURN + " no she is not " + ed.SPEAKER_TURN + " she absolutely is"
    words = words_from(text)
    first = quote_at(words, 0, 5)
    last = quote_at(words, len(words) - 3, len(words))

    out, absorbed = stitch_adjacent_quotes(
        [first, last], words, speaker=SPEAKER, max_chars=280
    )
    assert absorbed == 0
    assert len(out) == 2


def test_no_more_than_three_takes_land_on_one_card():
    words = words_from(" ".join(f"word{i}" for i in range(60)))
    quotes = [quote_at(words, i, i + 5) for i in range(0, 40, 5)]
    out, absorbed = stitch_adjacent_quotes(
        [dict(q) for q in quotes], words, speaker=SPEAKER, max_chars=280
    )
    assert absorbed <= len(quotes) - 2, "a five-take run must not collapse into one card"
    assert all(
        sum(1 for note in q.get("verify", []) if "STITCHED FROM" in note) <= 1
        for q in out
    )


def test_a_single_quote_or_no_transcript_is_returned_untouched():
    words = words_from(TRANSCRIPT)
    one = [quote_at(words, 0, A_WORDS)]
    assert stitch_adjacent_quotes(one, words, speaker=SPEAKER, max_chars=280) == (one, 0)
    pair = [quote_at(words, 0, A_WORDS), quote_at(words, A_WORDS, A_WORDS + B_WORDS)]
    assert stitch_adjacent_quotes(pair, [], speaker=SPEAKER, max_chars=280) == (pair, 0)


def test_the_callers_ranking_order_survives_the_merge():
    words = words_from(TRANSCRIPT)
    # Deliberately out of transcript order, as a rank-sorted list arrives.
    later = quote_at(words, A_WORDS, A_WORDS + B_WORDS, _rank=9.0)
    earlier = quote_at(words, 0, A_WORDS, _rank=1.0)
    out, absorbed = stitch_adjacent_quotes(
        [later, earlier], words, speaker=SPEAKER, max_chars=280
    )
    assert absorbed == 1
    assert out[0]["_rank"] == 9.0, "the merged card keeps the stronger rank"
    assert "_stitch_pos" not in out[0], "bookkeeping must not leak into the batch"


def test_the_merged_card_keeps_both_corrections():
    words = words_from(TRANSCRIPT)
    first = quote_at(words, 0, A_WORDS, corrections=["jet → Jett"])
    second = quote_at(words, A_WORDS, A_WORDS + B_WORDS, corrections=["playofs → playoffs"])
    out, _ = stitch_adjacent_quotes(
        [first, second], words, speaker=SPEAKER, max_chars=280
    )
    assert "jet → Jett" in out[0]["corrections"]
    assert "playofs → playoffs" in out[0]["corrections"]
