"""The substance filter, tested against the editor's own verdicts.

Every case here is a card the editor accepted or rejected in review, with their
reason quoted. These are not invented examples: they are the standard.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from substance import (  # noqa: E402
    beat_evidence,
    count_pause_breaks,
    ends_mid_sentence,
    lacks_substance,
    lead_in_overreaches,
    reads_as_a_run_on,
    repeated_sentence_note,
    substance_score,
    unpunctuated_card_note,
)

# (quote, lead_in) pairs the editor REJECTED, with the reason they gave.
REJECTED = [
    pytest.param(
        "This is why I'm washed up as fuck. Right here. These kids are way ahead of me.",
        "missing a call during the match",
        id="no-referent: 'this has no info, what is the example?'",
    ),
    pytest.param(
        "The game left me a long time ago. I don't know why I came back.",
        "his return to competitive VALORANT",
        id="unresolved-referent: 'came back to what, when?'",
    ),
]

# Cards the editor APPROVED, in their words: "perfect example, more like this".
APPROVED = [
    pytest.param(
        "Too many mistakes that they're making individually. Like, if I had to "
        "pinpoint one thing, it's the same thing that's held them back this "
        "whole time, which is overheating.",
        "what Paper Rex is struggling with right now",
        id="named team + named flaw",
    ),
    pytest.param(
        "dgzin, actually on paper, is looking better. He's played less matches "
        "than aspas throughout this year. Has had more first kills versus "
        "aspas. And even averages more kills per map than aspas so far.",
        "dgzin vs aspas statistically this year",
        id="named players + numbers",
    ),
    pytest.param(
        "You just get humbled sometimes. It's a good thing to get humbled now. "
        "Better to do it now.",
        "Paper Rex being humbled pre-Champions",
        id="philosophy with a named subject in the lead-in",
    ),
    pytest.param(
        "Does anyone actually think VARREL is a bad team? Now, if they were "
        "playing like Team Secret and lost like this, I can understand concern.",
        "PRX's loss to VARREL not being alarming",
        id="comparative judgement naming two teams",
    ),
    pytest.param(
        "This year I think I've had the most fun watching EMEA. Even though I "
        "know they're not as good as the other regions.",
        "which region he enjoyed the most in 26'",
        id="region take with a concession",
    ),
]


@pytest.mark.parametrize("quote,lead_in", REJECTED)
def test_editor_rejections_are_filtered(quote, lead_in):
    """A card describing nothing a reader can see must not reach review."""
    thin, why = lacks_substance(quote, lead_in)
    over, why2 = lead_in_overreaches(lead_in, quote)
    assert thin or over, f"should have been rejected: {quote[:60]}"
    assert why or why2


@pytest.mark.parametrize("quote,lead_in", APPROVED)
def test_editor_approvals_survive(quote, lead_in):
    """The filter must not cost us the cards the editor actually wanted."""
    thin, why = lacks_substance(quote, lead_in)
    over, why2 = lead_in_overreaches(lead_in, quote)
    assert not thin, f"wrongly rejected ({why}): {quote[:60]}"
    assert not over, f"lead-in wrongly flagged ({why2}): {lead_in}"


def test_subject_may_come_from_the_lead_in():
    """"on what Paper Rex is struggling with" names the team, so "they" is fine."""
    quote = "They're making too many individual mistakes and it has held them back"
    assert lacks_substance(quote, "")[0] is True
    assert lacks_substance(quote, "what Paper Rex is struggling with")[0] is False


def test_a_lead_in_may_not_invent_context():
    """The heading must not assert a fact the quote never gave."""
    quote = "I don't know why I came back."
    over, why = lead_in_overreaches("his return to competitive VALORANT", quote)
    assert over and "does not contain" in why


def test_a_looped_line_is_flagged_not_cut():
    """A line repeated verbatim gets a Verify note, never a silent edit.

    Zellsis's card read "...but they just know what they're doing. But they
    just know what they're doing." The transcript really does contain it twice.
    From text alone there is no way to tell emphasis from a whisper loop, so
    the words stay and the reviewer is told to listen to the clip.
    """
    note = repeated_sentence_note(
        "I feel like EU's columns aren't great, but they just know what "
        "they're doing. But they just know what they're doing. Or like what "
        "each person needs to be doing."
    )
    assert note and "twice in a row" in note and "Listen to the clip" in note


def test_short_emphatic_repeats_are_not_flagged():
    """"Better to do it now" style emphasis is normal speech, not a loop."""
    assert repeated_sentence_note(
        "You just get humbled sometimes. It's a good thing to get humbled now. "
        "Better to do it now."
    ) is None


def test_a_quote_cut_short_of_its_object_is_rejected():
    """"there's anyone better in" leaves the reader hanging.

    ardiis's card ended one word short of the object. Every word is real, so
    the verbatim match was 0.9 and nothing upstream objected. Completing it
    would mean inventing words, so the card is dropped instead.
    """
    flagged, why = ends_mid_sentence(
        "On current form, I don't think there's anyone better in"
    )
    assert flagged and "unfinished" in why


def test_a_finished_quote_without_a_period_survives():
    """Not every real quote ends in punctuation."""
    assert ends_mid_sentence("PRX are the most consistent team in the world")[0] is False
    assert ends_mid_sentence("Better to do it now.")[0] is False


def test_score_reports_its_reasoning():
    """A rejection has to be explainable, not an opaque number."""
    s = substance_score("This is right here, that one, like this")
    assert s["deictic"] >= 4
    assert s["namesSubject"] is False


# ------------------------------------------------------------------ run-ons


def test_a_long_quote_with_no_sentence_break_is_rejected():
    """Sparse punctuation yields spans that pass verbatim but cannot be read.

    Sliggy's stream came back 7.6% punctuated against FNS's 17.2%, and the
    model returned thirty-word breaths with nothing to break on. Every word is
    real, so the auditor stays quiet — the card is simply unreadable.
    """
    run_on = (
        "Kicks has gone from been someone who i think was almost purely in "
        "that supportive element like i'm the smokes guy i'm the throwing the "
        "paranoia guy to actually putting up positive stat lines"
    )
    flagged, why = reads_as_a_run_on(run_on)
    assert flagged and "no sentence break" in why


def test_a_long_quote_with_beats_survives():
    """Length alone is fine: the editor's approved cards are long."""
    approved = (
        "Too many mistakes that they're making individually. Like, if I had to "
        "pinpoint one thing, it's the same thing that's held them back this "
        "whole time, which is overheating."
    )
    assert reads_as_a_run_on(approved)[0] is False


def test_a_short_unpunctuated_quote_survives():
    """A one-line quote needs no internal beat."""
    assert reads_as_a_run_on("PRX are the most consistent team in the world")[0] is False


def test_a_dropped_mid_clause_period_is_not_a_beat():
    """"punish teams that maybe. Have a permabands" is a fragment, not two lines.

    The transcriber drops periods mid-clause on sparse audio. Counting one as a
    sentence break let a run-on through wearing a full stop.
    """
    fragment = (
        "I think it's good to punish teams that maybe. Have a permabands but "
        "then if you're playing all the maps then you don't matter that much "
        "I think it's a good reward for going up a bracket"
    )
    assert reads_as_a_run_on(fragment)[0] is True


def test_a_real_beat_after_a_normal_word_still_counts():
    """The dangling-word rule must not reject genuine sentence breaks."""
    real = (
        "Kicks used to be purely a support player who threw utility and took "
        "no space at all. Now he puts up positive stat lines in most games."
    )
    assert reads_as_a_run_on(real)[0] is False


# ------------------------------------------- run-ons the TRANSCRIBER invented
#
# Four passes over the same 83-second FNS clip on 30 September 2026 returned 0,
# 1, 0 and 1 quotes. whisper-1 came back entirely lowercase with no full stop
# anywhere in 298 words, and up to five candidates a pass died on the run-on
# rail. The TenZ clip from the same channel, same settings, minutes later came
# back fully punctuated and produced two clean cards — so this was per-clip
# audio, and the rail was charging the speaker for the transcriber's failure.

# The real transcript of that clip, first 40 words, exactly as whisper returned
# it: no capitals, no commas, no full stops.
FNS_TRANSCRIPT = (
    "deserved is the wrong word you're right i shouldn't say they didn't "
    "deserve to win it if anything i should say paper x choked that map what "
    "happened to you promising to stay humble i am it's a good map from g2 man"
)

# One of the five quotes the rail threw away. Five complete statements.
FNS_QUOTE = (
    "this is the first time their team is dead so they're not dipping in form "
    "anymore they're not looking for perfection they're trialing for other "
    "teams and therefore all their individual capabilities are going to be at "
    "their best"
)


def _flat_times(text: str, step: float = 0.22) -> list[tuple[float, float]]:
    """Word timings with no silence in them, as that clip's really were.

    Every one of the clip's 297 word gaps was 0.0s except a single 0.1s: the
    audio that lost the punctuation flattened the alignment too.
    """
    return [(i * step, (i + 1) * step) for i in range(len(text.split()))]


def _paused_times(text: str, pause_after: set[int]) -> list[tuple[float, float]]:
    """Word timings with a half-second of silence after the given indices."""
    times: list[tuple[float, float]] = []
    clock = 0.0
    for index in range(len(text.split())):
        times.append((clock, clock + 0.22))
        clock += 0.22 + (0.5 if index in pause_after else 0.0)
    return times


def test_an_unpunctuated_transcript_does_not_cost_a_quote_its_beats():
    """The clip that started this: five statements, rejected for no full stop.

    The transcript has no punctuation and no pauses, so it can prove nothing
    either way about where the speaker stopped. The rail must not read that
    silence as evidence against the quote.
    """
    evidence = beat_evidence(FNS_TRANSCRIPT, _flat_times(FNS_TRANSCRIPT))
    assert evidence.punctuated is False
    assert evidence.timed is False
    assert evidence.silent is True

    flagged, why = reads_as_a_run_on(
        FNS_QUOTE,
        word_times=_flat_times(FNS_QUOTE),
        evidence=evidence,
    )
    assert flagged is False, why
    # And the old, evidence-free call still rejects it, so the difference is
    # the evidence and nothing else.
    assert reads_as_a_run_on(FNS_QUOTE)[0] is True


def test_an_unpunctuated_transcript_with_pauses_is_segmented_on_them():
    """Where whisper kept the timings, the speaker's own pauses are the beats."""
    quote = (
        "these players have always been talented but through constantly "
        "wanting this perfection that they strive for as a team individually "
        "they dip in form"
    )
    evidence = beat_evidence(quote, _paused_times(quote, {7, 18}))
    assert evidence.punctuated is False
    assert evidence.timed is True
    assert count_pause_breaks(_paused_times(quote, {7, 18})) == 2

    flagged, why = reads_as_a_run_on(
        quote,
        word_times=_paused_times(quote, {7, 18}),
        evidence=evidence,
    )
    assert flagged is False, why


def test_a_genuine_run_on_is_still_rejected_when_the_transcript_can_show_it():
    """Standing the rail down is about evidence, not about giving up.

    The Kicks quote is one continuous breath. On a punctuated transcript the
    missing full stop still convicts it, and on an unpunctuated transcript
    whose timings survived, so does the missing pause.
    """
    run_on = (
        "Kicks has gone from been someone who i think was almost purely in "
        "that supportive element like i'm the smokes guy i'm the throwing the "
        "paranoia guy to actually putting up positive stat lines"
    )

    # The transcript around it has punctuation, so the absent mark is a signal.
    punctuated = beat_evidence(
        "He was the smokes guy. Now he puts up numbers. That is the change.",
        _paused_times("He was the smokes guy Now he puts up numbers", {4, 9}),
    )
    flagged, why = reads_as_a_run_on(
        run_on, word_times=_flat_times(run_on), evidence=punctuated
    )
    assert flagged is True and "no sentence break" in why

    # No punctuation, but the alignment does report silence elsewhere — and
    # there is none inside this span. One unbroken breath.
    timed = beat_evidence(run_on + " and that is the change", _paused_times(run_on + " and that is the change", {34}))
    flagged, why = reads_as_a_run_on(
        run_on, word_times=_flat_times(run_on), evidence=timed
    )
    assert flagged is True and "no pause" in why


def test_no_evidence_is_not_a_licence_for_any_length():
    """The ceiling is a limit on unbroken text, not a run-on test.

    Length cannot separate the two cases — the five good FNS quotes ran 25-40
    words and the genuine run-on is 34 — so length is not asked to. It only
    stops a card carrying more unbroken text than the prompt ever asks for.
    """
    long_blob = " ".join(["word"] * 60)
    evidence = beat_evidence(long_blob, _flat_times(long_blob))
    flagged, why = reads_as_a_run_on(
        long_blob, word_times=_flat_times(long_blob), evidence=evidence
    )
    assert flagged is True and "no beats at all" in why


def test_the_punctuated_path_is_untouched_without_evidence():
    """Every existing caller keeps the behaviour it had."""
    assert reads_as_a_run_on(FNS_QUOTE, evidence=None)[0] is True
    approved = (
        "Too many mistakes that they're making individually. Like, if I had to "
        "pinpoint one thing, it's the same thing that's held them back this "
        "whole time, which is overheating."
    )
    assert reads_as_a_run_on(approved, evidence=None)[0] is False


def test_a_beatless_card_tells_the_reviewer_why_it_has_no_line_breaks():
    """A card the rail now passes has no beats. George reviews every card."""
    evidence = beat_evidence(FNS_TRANSCRIPT, _flat_times(FNS_TRANSCRIPT))
    note = unpunctuated_card_note(FNS_QUOTE, evidence)
    assert note and "no punctuation at all" in note
    # Nothing to warn about where the transcript punctuated itself.
    assert unpunctuated_card_note(
        "PRX are the most consistent team in the world. Nobody is close.",
        beat_evidence("PRX are consistent. Nobody is close.", []),
    ) is None
    # A short card reads fine as one line, so it gets no note.
    assert unpunctuated_card_note("prx are the most consistent team", evidence) is None


def test_the_reason_label_is_stable_whatever_the_quote_length():
    """The caller tallies rejections by reason, so the key must not vary.

    A word count in the label would give every dropped quote a bucket of its
    own, and "rejected: run_on=5" — the thing that makes a silent drop visible
    at all — would degrade into five buckets of one.
    """
    labels = set()
    for length in (23, 30, 40, 80):
        blob = " ".join(["word"] * length)
        for evidence in (
            # punctuated transcript / unpunctuated but timed / no evidence
            None,
            beat_evidence(blob, _paused_times(blob, {3})),
            beat_evidence(blob, _flat_times(blob)),
        ):
            flagged, why = reads_as_a_run_on(
                blob, word_times=_flat_times(blob), evidence=evidence
            )
            if flagged:
                labels.add(why.split(":")[0])
    assert labels == {"no sentence break", "no pause", "no beats at all"}, labels



# ------------------------------------------------- swallowed questions


def test_a_question_answered_inside_the_quote_is_flagged_for_the_editor():
    """Two of 26 measured cards bylined the host's question to the guest.

    These transcripts carry no speaker markers, and asking for three sentences
    makes a span cross a turn more often than one sentence did.
    """
    from substance import swallowed_question_note
    card = (
        "What makes brawk so good? Why is he not highly rated by the "
        "community? The community does highly rate brawk. He isn't a flashy "
        "player."
    )
    note = swallowed_question_note(card)
    assert note and "Check who asked" in note


def test_a_question_with_nothing_after_it_is_left_alone():
    """Nobody answered, so nobody else has spoken."""
    from substance import swallowed_question_note
    assert swallowed_question_note(
        "PRX are overheating again. Do you think they can fix it?") is None


def test_a_quote_with_no_question_is_left_alone():
    from substance import swallowed_question_note
    assert swallowed_question_note(
        "They are the best team in the world. Nobody is close.") is None


def test_the_note_does_not_reject_a_rhetorical_question():
    """It fires on the speaker's own rhetorical question too, and that is why
    it is a NOTE. No text rule separates "Why is that? Because they overheat"
    from an interview turn, and the last attempt to gate on a signal this weak
    reached 40% precision against a 19% base rate. The card still ships."""
    from substance import swallowed_question_note, lacks_substance
    rhetorical = (
        "Why is that? Because they overheat every single time they get an "
        "advantage."
    )
    assert swallowed_question_note(rhetorical) is not None
    assert lacks_substance(rhetorical, "why PRX keep losing won rounds")[0] is False
