"""More cards, without reopening the door to broken ones.

    "yes i need to see more than less - so fix, i want more quotes"

Rejection counts across seven batches showed where the volume was going:

    53  no_substance: neither quote nor lead-in names a team, player, or subject
    26  no_substance: makes no checkable claim and states no view
    12  model_flagged_not_standalone
    10  no_transcript_match

The top two are 79 of 105 rejections, and both were over-firing on shapes a
streamer uses constantly:

  * "Radiant lobbies are full of smurfs and it's killing the game" — rejected
    for naming no subject. Ranks, queue types, agents and weapons ARE
    subjects; NAMES_A_SUBJECT only knew teams and scene nouns.

  * "I don't think I'll ever go back to playing full time" — rejected for
    stating no view. A former pro talking about their own career is among the
    most postable things they say; STATES_A_VIEW only knew opinion markers
    like "I think" and "honestly".

The counts alone could not have shown this, which is the other half of the
change: rejected quotes are now kept in the batch file (rejectedSamples) so a
gate can be judged by what it throws away rather than by its tally.

The constraint: everything the editor already rejected must STAY rejected.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import safety  # noqa: E402
import substance  # noqa: E402


def blocked(quote: str, lead_in: str = "") -> str:
    """Which gate stops this card, or '' if it reaches the editor."""
    if safety.is_running_commentary(quote):
        return "live-game"
    if substance.reads_as_garbled(quote)[0]:
        return "garbled"
    if substance.ends_mid_sentence(quote)[0]:
        return "cut-short"
    thin, why = substance.lacks_substance(quote, lead_in, streamer="shanks")
    if thin:
        return f"thin: {why}"
    return ""


# ------------------------------------------------- volume the editor wanted

NOW_REACHES_THE_EDITOR = [
    pytest.param(
        "I don't think I'll ever go back to playing full time, the grind is "
        "not worth it.",
        id="former-pro-on-his-own-career"),
    pytest.param(
        "Radiant lobbies right now are just full of smurfs and it's killing "
        "the game.",
        id="rank-is-a-subject"),
    pytest.param(
        "Honestly I think Neon is the most broken agent they've ever released.",
        id="agent-is-a-subject"),
    pytest.param(
        "I'm never playing Icebox again, that map is genuinely the worst one "
        "in the pool.",
        id="never-again-is-a-view"),
    pytest.param(
        "The Vandal is just better than the Phantom at every range that "
        "actually matters.",
        id="weapon-is-a-subject"),
    pytest.param(
        "I used to grind ranked every single day and now I can barely play "
        "two games without wanting to stop.",
        id="i-used-to-is-a-view"),
]


@pytest.mark.parametrize("quote", NOW_REACHES_THE_EDITOR)
def test_a_real_take_is_not_thrown_away(quote):
    assert not blocked(quote), "a postable card was rejected before the editor saw it"


# ----------------------------------------- what must NOT come back with it

STILL_REJECTED = [
    pytest.param("I think if I was lose, I think I would rage more off stream.",
                 id="garble-copula-bare-verb"),
    pytest.param("I'd probably be voicemand every game.",
                 id="garble-nonword"),
    pytest.param("I feel like you retain it better when you're, like, doing "
                 "it. Though what",
                 id="cut-mid-word"),
    pytest.param("There's a black hole on A every split game. You can't stop us.",
                 id="live-map-control"),
    pytest.param("I expect better of the champion. The champion.",
                 id="live-verdict"),
    pytest.param("I swear we're in such a bad lobby. Like, I swear I have "
                 "like, ascendance on my team.",
                 id="live-teammate-complaint"),
]


@pytest.mark.parametrize("quote", STILL_REJECTED)
def test_widening_did_not_reopen_the_door(quote):
    assert blocked(quote), "a card the editor rejected is reaching him again"


# ------------------------------------------------------- seeing the rejects


def test_rejected_quotes_are_kept_not_just_counted():
    """"53 rejected for naming no subject" cannot be acted on.

    The samples are what showed both gates were wrong.
    """
    import pipeline
    assert hasattr(pipeline, "LAST_REJECTED_SAMPLES")

    samples: list = []
    counts: dict = {}
    pipeline._note(counts, "no_substance:test",
                   "the rejected quote text", "the lead-in", samples)

    assert counts["no_substance:test"] == 1
    assert samples[0]["quote"] == "the rejected quote text"
    assert samples[0]["reason"] == "no_substance:test"


def test_sample_capture_is_bounded():
    """A pathological VOD must not write a hundred-megabyte batch file."""
    import pipeline
    samples: list = []
    counts: dict = {}
    for i in range(200):
        pipeline._note(counts, "reason", f"quote {i}", "lead", samples)
    assert counts["reason"] == 200, "every rejection must still be counted"
    assert len(samples) <= 60, "samples must be capped"


def test_rejected_samples_are_persisted_in_the_batch_result():
    """Production had hundreds of rejects but every saved batch lost the samples."""
    import pipeline

    result = pipeline.PipelineResult(
        vod_id="1",
        streamer="gofns",
        stream_title="test",
        vod_url="https://www.twitch.tv/videos/1",
        processed_hours=1.0,
        rejected_samples=[{
            "reason": "no_transcript_match",
            "quote": "the proposed quote",
            "leadIn": "the subject",
        }],
    )

    assert result.rejected_samples[0]["quote"] == "the proposed quote"


# --------------------------------------------------------- name repairs


@pytest.mark.parametrize("garbled,correct", [
    ("zbroza", "Subroza"),
    ("marv", "Marved"),
    ("zander", "Xander"),
])
def test_mangled_player_names_are_repaired(garbled, correct):
    """shanks named four retired players and two came out wrong.

    The roster is the authority on both spelling and flag — note Subroza is
    Moroccan and Xander Colombian, which the editor's copy had as Canadian.
    """
    assert substance.MANGLED_NAMES.get(garbled) == correct


def test_repaired_names_exist_in_the_roster():
    """A repair that invents a handle is worse than the garble."""
    from editorial import find_person
    for correct in ("Subroza", "Marved", "Xander", "Asuna"):
        assert find_person(correct.lower()) is not None, \
            f"{correct} is not in roster.json"
