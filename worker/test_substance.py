"""The substance filter, tested against the editor's own verdicts.

Every case here is a card the editor accepted or rejected in review, with their
reason quoted. These are not invented examples: they are the standard.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import substance as sub  # noqa: E402
from substance import (  # noqa: E402
    _is_bare_callout,
    beat_evidence,
    count_pause_breaks,
    crosses_a_speaker_turn,
    crosses_into_live_comms,
    ends_mid_sentence,
    lacks_substance,
    lead_in_overreaches,
    reads_as_a_run_on,
    repeated_sentence_note,
    speech_clauses,
    substance_score,
    swallowed_question_note,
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


# --------------------------------------------------- one person, one thing
#
# George's deck of 15 October 2026 carried four cards that are not a quote.
# The verbatim text of each is below, from the batch files in the state
# bucket, because the exact words are the whole test:
#   gs://polymarketval-quote-state/work/c-subroza-2900689388.json
#   gs://polymarketval-quote-state/work/c-zellsis-2901016504.json
#   gs://polymarketval-quote-state/work/c-johnqtcs-2900291990.json

# Card 7. A rant about Riot's anti-cheat with two rounds of comms in the
# middle of it. The AWP has nothing to do with anti-cheat.
CARD_7_ANTI_CHEAT = (
    "They're not doing shit dude, every fucking game is shit Alright guys get "
    "up Get the AWP man, get the AWP I fucking hate that shit, it's so "
    "annoying, it's so annoying to open twitter and then I see them brag about "
    "how like, some shit they did And they're fucking useless, holy shit bro, "
    "no hate"
)

# Card 9. Two people talking about the Champions schedule, bylined to Zellsis.
CARD_9_SCHEDULE = (
    "Am I rooting for LOUD 🇧🇷 or 100 Thieves 🇺🇸 I'm rooting for LOUD in the "
    "upper final and then They sleep and then play the same day Yeah so they "
    "play at 12 a m finish sleep and then play at 11 Right Yeah but that's not "
    "the same time for them though is it That's going to be like a night time "
    "game and then a morning time game maybe Well yeah but it's the same shit "
    "though Yeah it has to be yeah"
)

# Card 11. A chat question read aloud and answered, then comms, then the take.
CARD_11_MAP_POOL = (
    "Thoughts on the map change You like them Nope Bro this might this might "
    "We didn't say we were rushing We said we were contacting This might "
    "become the worst This might become the worst And then I got pushed to mid "
    "The worst map pull ever lowkey"
)

# Card 2. Repeats itself, then turns on chat mid-thought.
CARD_2_RADIANT = (
    "Every game Every game is gonna be something Every game is gonna be "
    "something It's a NoCom DC Quintree Thunderpik Just pick your poison "
    "brother Why are you guys getting excited It's even possible for me to get "
    "Radiant this stream"
)

# The cards on the same deck that read fine. None of them may be touched by
# either rail: they are the standard, and a gate that costs these is worse
# than the defect it fixes.
GOOD_CARDS_15_OCT = [
    pytest.param(
        "I genuinely think I have the hardest Valorant games of all time Like "
        "no joke I have the hardest Valorant games I play this game on "
        "legendary mode every day",
        "his ranked games being cursed",
        id="card 1: repeats himself, which the auditor keeps on purpose",
    ),
    pytest.param(
        "I just can't Like this is why I hate playing Ecos Cause it's like Like "
        "next time every time I play Ecos I'm gonna just go and fight and just "
        "play like a moron",
        "why he hates eco rounds",
        id="card 3: first person throughout",
    ),
    pytest.param(
        "This agent is so shit. What does my agent even do? My abilities are so "
        "bad.",
        "his agent feeling useless",
        id="card 5: asks his OWN question and answers it",
    ),
    pytest.param(
        "Honestly playing this Agent when I don't even want to play the game is "
        "like questionable Like He nades Why would I buy any of his utility Why "
        "should I even do it",
        "refusing to buy the agent utility",
        id="card 6: rhetorical questions, all first person",
    ),
    pytest.param(
        "Oh my god bro These guys belong to the fucking Taliban I swear Who "
        "actually made this Agent The worst part they actually were testing it "
        "for months They were like yeah shape this shit This is good I'm "
        "surprised they Haven't buffed him at all",
        "Riot shipping a bad agent",
        id="card 8: 'bro' as a particle, and reported speech of Riot",
    ),
]

# Card 10. Read as "comms-flavoured words, still one voice" when this file was
# written, and shipped again on the rebuilt deck that evening. George looked at
# it and called it a splice, which it is: the middle beat is the round narrated
# in gerunds, and "It's on me" is him taking the death. Only the first sentence
# is about Skye, and on its own it is one line, so there is no card to save.
CARD_10_SKYE = (
    "Sky is just the most broken, broken agent in the game, possibly. "
    "Droning, droning, not breaking. It's on me, it's on me."
)


@pytest.mark.parametrize("quote,lead_in", GOOD_CARDS_15_OCT)
def test_the_good_cards_of_15_october_survive_both_rails(quote, lead_in):
    """Cards 1, 3, 5, 6 and 8 read fine and must not be rejected."""
    thin, why = lacks_substance(quote, lead_in, streamer="subroza")
    assert not thin, f"wrongly rejected ({why}): {quote[:60]}"
    assert crosses_into_live_comms(quote)[0] is False
    assert crosses_a_speaker_turn(quote)[0] is False, (
        f"wrongly read as two voices: {crosses_a_speaker_turn(quote)[1]}")


def test_a_rant_that_turns_into_comms_is_rejected():
    """Card 7: "Get the AWP man" is not part of a take about anti-cheat.

    Every word verifies against the transcript, so the auditor stays quiet and
    the reader gets a card that changes subject twice. This is the only one of
    the four bad cards on the deck whose fault can be proved from the words.
    """
    flagged, why = crosses_into_live_comms(CARD_7_ANTI_CHEAT)
    assert flagged
    assert why.startswith("live comms:")
    assert "AWP" in why or "get up" in why
    # and it reaches the caller through the rail the pipeline already runs
    thin, thin_why = lacks_substance(
        CARD_7_ANTI_CHEAT, "Riot anti-cheat staff being useless", streamer="subroza")
    assert thin and thin_why.startswith("live comms:")


def test_a_bare_round_callout_is_rejected():
    """Card 10: "Droning, droning, not breaking." is the round, not a take.

    Nothing here is imperative, so every rail built for card 7 was blind to
    it and the card shipped twice. A beat with no subject, no tense and no
    stance — only round actions — is the speaker calling what he can see.
    """
    flagged, why = crosses_into_live_comms(CARD_10_SKYE)
    assert flagged
    assert "round callout" in why
    thin, thin_why = lacks_substance(
        CARD_10_SKYE, "Skye being overpowered", streamer="zellsis")
    assert thin and thin_why.startswith("live comms:")


def test_comms_quoted_back_and_a_narrated_round_are_rejected():
    """Card 11: the comms argument, and him telling us where he died.

    "We didn't say we were rushing / We said we were contacting" is the round
    being argued about, and "And then I got pushed to mid" is what happened to
    him in it. Neither is about the map pool, which is what the card claims.
    """
    flagged, why = crosses_into_live_comms(CARD_11_MAP_POOL)
    assert flagged
    assert "comms argument quoted back" in why or "narrating his own round" in why
    thin, _ = lacks_substance(
        CARD_11_MAP_POOL, "the new map pool changes", streamer="zellsis")
    assert thin


@pytest.mark.parametrize("quote", [
    # The gerund list may not fire on a gerund used in ordinary speech. Each
    # of these carries a round action word inside a real take.
    "Just go back to rushing bombsites and praying Like I don't know what "
    "we're doing on these defaults",
    "I think holding that angle is the whole problem with how they play it",
    "Trading is the one thing this team has never been good at honestly",
    "We were contacting the org for weeks and nobody answered us",
    "I got dropped from the team and nobody told me why",
    "We got pushed around all series and I have no excuse for it",
])
def test_round_action_words_in_ordinary_speech_are_not_comms(quote):
    """A gerund is only comms when the clause is NOTHING but gerunds.

    Measured over 4,802 spans — 2,222 shipped cards, 740 candidate quotes and
    2,369 rejected samples — the three non-imperative rails fire on three, and
    all three are the cards they were written for.
    """
    flagged, why = crosses_into_live_comms(quote)
    assert flagged is False, f"wrongly read as comms ({why}): {quote[:60]}"


@pytest.mark.parametrize("quote", [
    # Roster, contract and transfer talk is the desk's own subject, and five
    # of the gerunds the comms rails read — trading, holding, saving,
    # breaking, crossing — are ordinary transfer vocabulary. Every one of
    # these is a take about a team, in three beats, and every one of them was
    # rejected as comms before the rails were bounded.
    "NRG are in a weird spot right now. They said they were trading aspas. "
    "It's the worst move they could make.",
    "I think Leaf is underrated honestly. He said they were holding onto him "
    "for a year. That is just bad management.",
    "The whole org is a mess. He told me they were saving him for Champions. "
    "I don't buy it at all.",
    "This is the best roster they have ever had. They said they were breaking "
    "the record. I think they do it.",
    "Honestly the org handled it badly. They said they were crossing the line "
    "with that. It's so annoying.",
    # "main" is the main ROSTER as often as it is the A main callout.
    "Sentinels are so inconsistent. I got moved to main and nobody told me. "
    "It's the worst feeling genuinely.",
    "The academy system is broken. We got promoted to main with no warning. "
    "I think it ruins players.",
    # One content word is not a callout. A filler in front of a lone gerund
    # cleared the two-word bar when it counted every word instead.
    "I feel like this team is done. Just rushing. It's the worst version of "
    "them honestly.",
    "They're so passive now. It is just baiting. I think the coach has to go.",
    "The whole series was tragic. Not holding. It's the worst defensive half "
    "I have seen.",
    # Real: coachmini, c-coachmini-2895006027.json. It escaped the unbounded
    # version only because it sat alone in its span with no second clause to
    # cross into — and a card has to render three beats, so a card carrying
    # this would always have had one.
    "NRG need a change honestly. I said yesterday I think they need some "
    "ideas to fall back on their attack side when things are breaking. "
    "It's the worst attack in the league.",
])
def test_roster_and_contract_takes_are_not_comms(quote):
    """The rails must be bounded by SHAPE, never by esports topic.

    Measured over 15,611 spans — 2,222 unique shipped cards from the 58
    archived decks, 3,208 accepted-at-build quotes and 10,181 rejected samples
    from the 357 candidate batches — the comms rail rejects 3, and all 3 are
    the 15 October 2026 defects. These eleven are the shapes that corpus does
    NOT contain, which is why they have to be asserted rather than counted:
    the unbounded version rejected all eleven.
    """
    flagged, why = crosses_into_live_comms(quote)
    assert flagged is False, f"wrongly read as comms ({why}): {quote[:60]}"


def test_a_bare_callout_needs_two_content_words():
    """Filler cannot carry a lone gerund over the bar.

    The floor is two CONTENT words. Counting every word instead let any of
    "just", "no", "not", "it", "is" or "like" stand in for the second one.
    """
    assert _is_bare_callout("Droning, droning, not breaking.") is True
    for filled in ("Just rushing", "No rushing", "Not holding", "I'm trading",
                   "It is just baiting", "Like, it is just trading"):
        assert _is_bare_callout(filled) is False, filled


def test_rhetorical_advice_to_a_team_is_not_comms():
    """Sideshow's whole quote IS the imperative, so nothing crossed.

    "Go back to B and never touch this damn site ever again", on EDG failing
    on A site, is advice to a team he is watching. One register, one topic, a
    good card. Requiring a command clause AND an opinion clause in the same
    span is what keeps it, and it is why this rail can reject at all.
    """
    assert crosses_into_live_comms(
        "Go back to B and never touch this damn site ever again")[0] is False


@pytest.mark.parametrize("quote", [
    # "Back in my days" is a date, not an order. These matched when the rail
    # allowed bare adverbs ("in", "out", "back", "up") after a command verb.
    "Dude, the prices are fucked, eh? The price of the GPUs and the RAM? "
    "They're so fucked. Back in my days, brother. For 2,000, 000 you had a "
    "supercomputer",
    "Just go back to rushing bombsites and praying Like I don't know what "
    "we're doing on these defaults",
    # "bro" and "man" are sentence-final particles in this scene, never
    # vocatives. Keying on a nearby vocative fired on 38 of 3240 real cards
    # and only about three of them were commands.
    "The teams just need to get better man the understanding is just not great",
    "They need to get rid of this agent, bro.",
    "I need stax back on Harbor bro. I think it's our only chance.",
    "I wonder how that one's going to turn out bro",
    "Every time I watch around this map bro I actually wanna fall asleep bro",
    "Look guys, I understand all of the positives of losing for NRG.",
])
def test_ordinary_speech_is_not_read_as_comms(quote):
    """The lexicon may not turn a discourse particle into an order."""
    flagged, why = crosses_into_live_comms(quote)
    assert flagged is False, f"wrongly read as comms ({why}): {quote[:60]}"


def test_a_real_command_is_still_caught_in_a_span_of_opinion():
    """The rail has to have teeth beyond the one card that produced it."""
    assert crosses_into_live_comms(
        "I think Riot's anti cheat is useless They do nothing about it "
        "Push mid now It's so annoying")[0] is True
    assert crosses_into_live_comms(
        "It's the worst meta we've had Save your ult I'm so tired of it")[0] is True


@pytest.mark.parametrize("quote,lead_in", [
    pytest.param(CARD_9_SCHEDULE, "Champions schedule forcing same-day turnaround",
                 id="card 9: tag question answered by a second voice"),
    pytest.param(CARD_11_MAP_POOL, "the new map pool changes",
                 id="card 11: chat question read aloud, answered 'Nope'"),
    pytest.param(CARD_2_RADIANT, "why Radiant is impossible today",
                 id="card 2: turns on chat mid-thought"),
])
def test_two_voices_are_noted_when_the_transcript_has_no_question_mark(quote, lead_in):
    """Cards 2, 9 and 11 carry no "?" at all, and used to go out silently.

    Whisper returned all three of those streams unpunctuated, so the rail that
    looks for a question mark could not see them. It fired on card 5 instead,
    which is johnqt asking his own question and a card the desk wanted.
    """
    assert "?" not in quote, "the point of this case is the missing mark"
    note = swallowed_question_note(quote)
    assert note and "two people" in note
    assert "listen to the clip" in note.lower()


@pytest.mark.parametrize("quote,lead_in", [
    pytest.param(CARD_9_SCHEDULE, "Champions schedule forcing same-day turnaround",
                 id="card 9"),
    pytest.param(CARD_2_RADIANT, "why Radiant is impossible today", id="card 2"),
])
def test_a_swallowed_question_alone_is_noted_and_not_rejected(quote, lead_in):
    """The turn-crossing signal NOTES; it never holds a card on its own.

    About half of the 46 this route found on the 339-batch corpus are the
    speaker's own rhetorical question to chat, so a hold would cost as many
    cards as it saved. Card 11 is not here because a SECOND rail reaches it —
    see the test below — not because this one changed its mind.
    """
    assert lacks_substance(quote, lead_in, streamer="zellsis")[0] is False


def test_the_punctuated_route_is_unchanged():
    """Card 5 still gets the original note, and still ships.

    "What does my agent even do?" is johnqt answering himself. The note says
    check who asked, which is the right amount of doubt for a signal this
    weak; rejecting it would cost a card the desk wanted.
    """
    note = swallowed_question_note(
        "This agent is so shit. What does my agent even do? My abilities are "
        "so bad.")
    assert note and "asks a question and then answers it" in note


def test_a_generic_you_is_not_somebody_being_addressed():
    """"You just get humbled sometimes" is an APPROVED card.

    Half of this scene's best takes use "you" to mean "one". Counting those as
    a second person would have cost the gate every one of them.
    """
    assert crosses_a_speaker_turn(
        "You just get humbled sometimes. It's a good thing to get humbled now. "
        "Better to do it now.")[0] is False
    assert crosses_a_speaker_turn(
        "When you play ranked you get smurfs every single game and it is "
        "killing the game for everybody")[0] is False


def test_a_question_that_is_the_last_thing_said_is_left_alone():
    """Nobody answered it, so nobody else has spoken."""
    assert crosses_a_speaker_turn("PRX are washed Do you see it")[0] is False


def test_clauses_do_not_split_on_a_team_name():
    """Team names are ALL CAPS, and splitting on them would break every card."""
    parts = speech_clauses("I think NRG and PRX and EDG are the best three here")
    assert len(parts) == 1
    # a capitalised ordinary word still starts a new beat
    assert len(speech_clauses("they are so bad Every game is the same")) == 2


# ------------------------------------------------- the roster names the teams


def test_a_full_team_name_is_a_subject():
    """George's Zikz clip died saying "100 Thieves" four times.

    NAMES_A_SUBJECT is hand-written and carries `100t` but not `100 thieves`.
    Checked against the roster it misses 71 names across 48 teams, so a take
    about any of them, written the way a person writes it, was rejected for
    naming nobody. The roster is the authority on who plays; the hand-written
    list stays the authority on scene nouns, agents, ranks and weapons.
    """
    from substance import _names_a_real_team
    quote = (
        "I think that, um, I know this isn't the majority of 100 Thieves fans, "
        "but there's definitely some hateful 100 Thieves fans out there, for "
        "sure. Like, some crazy ones. Ones that I have blocked."
    )
    assert lacks_substance(quote, "hateful 100 Thieves fans", "zikz")[0] is False
    for team in ("100 Thieves", "Cloud 9", "Leviatán", "Nongshim", "TYLOO",
                 "Natus Vincere", "Gentle Mates", "Edward Gaming"):
        assert _names_a_real_team(f"I think {team} are done"), team


@pytest.mark.parametrize("text", [
    # The roster's short codes are ordinary words and must not be taken:
    # GE, NS, TE, FS, AG, NV, EF, M8, TL. Only 4+ characters or a space.
    "You just get humbled sometimes. It's a good thing to get humbled now.",
    "This year I think I've had the most fun watching EMEA.",
    "I genuinely think I have the hardest Valorant games of all time",
    "We just need to be better in the mid round, that is the whole thing",
])
def test_ordinary_speech_does_not_name_a_team(text):
    from substance import _names_a_real_team
    assert _names_a_real_team(text) is False, text


# ------------------------------------------------------- the agent roster


def test_a_new_agent_is_a_subject_everywhere():
    """Hush shipped on 18 Oct 2026 and the desk had never heard of it.

    The agent list was written out four times in three files and each copy
    went stale on its own: a take naming only the new agent was rejected for
    naming nobody, read as off-topic, looked up as a player, and flagged "not
    in roster.json" on every card that survived. agents.py is now the one
    list. This test fails the next time somebody adds an agent in one place.
    """
    from agents import AGENTS, AGENT_NAMES
    from editorial import NOT_A_NAME_VOCABULARY
    from substance import VALORANT_TERMS

    assert "hush" in AGENTS
    for agent in AGENTS:
        assert substance_score(f"{agent} is the most broken agent in the game")["namesSubject"], agent
        assert VALORANT_TERMS.search(f"I think {agent} is overtuned"), agent
        assert agent in NOT_A_NAME_VOCABULARY, agent
    # the spellings people actually type
    for spelling in AGENT_NAMES:
        assert spelling in NOT_A_NAME_VOCABULARY, spelling


def test_an_agent_who_is_also_a_player_is_not_agent_only():
    """Neon plays for Leviatan and Skye for Team Secret.

    enrich_cards._AGENT_ONLY excludes a name from person lookup entirely, so
    putting those two in it would hide a real player. It is derived from the
    roster rather than hand-kept, which also covers the next player who takes
    an agent's name as a handle.
    """
    from enrich_cards import _AGENT_ONLY

    assert "hush" in _AGENT_ONLY
    assert "jett" in _AGENT_ONLY
    assert "neon" not in _AGENT_ONLY
    assert "skye" not in _AGENT_ONLY


def test_the_no_claim_rail_is_a_note_not_a_hold():
    """29 Oct 2026. Measured as the single largest source of rejections in the
    corpus, and wrong most of the time: of 30 sampled kills, 17 were clearly
    good cards and 5 more arguable. FNS's answer to the question his own clip
    was titled after died here."""
    q = ("After that, whoever's left over will join the orgs that are still "
         "remaining in Valorant that aren't in partner, okay? After that, the "
         "scraps that are left over after that will make it open qualifier "
         "team in play. That's what's gonna happen.")
    held, _ = sub.lacks_substance(q, "what happens to leftover free agents", "gofns")
    assert not held
    assert sub.claim_flag(q)          # it still says its piece on the card


def test_staccato_is_a_register_not_a_transcription_fault():
    """12 of the 14 samples this gate ever recorded were good cards. It also
    had no business inside reads_as_garbled: rhythm is an editorial judgement,
    not evidence the audio was lost."""
    q = "Trials? Probably. A partnered roster? Likely no. But possible. Very, very possible."
    garbled, _ = sub.reads_as_garbled(q)
    assert not garbled
    assert "fragments" in sub.fragment_flag(q)


def test_real_garble_is_still_held():
    """Demoting the fragment rail must not demote the rails that catch audio
    the transcriber actually lost. Note the johnqt line the fragment gate was
    written for is caught here anyway, by its mangled punctuation."""
    held, why = sub.reads_as_garbled("they just !? went for the retake")
    assert held and "mangled punctuation" in why
    held, why = sub.reads_as_garbled(
        "I actually Haven't had that much fun in a while.!")
    assert held and why


def test_the_scene_can_be_a_subject():
    """The subject rail had no word for partnership, qualifiers or util, so a
    take about who gets a 2027 slot "named nobody"."""
    assert sub.NAMES_A_SUBJECT.search("the partnership slots are going to the EU players")
    assert sub.NAMES_A_SUBJECT.search("Riot needs to look at the open qualifier format")
    # and the card-about-nothing it exists to stop is still nothing
    assert not sub.NAMES_A_SUBJECT.search("the game is in a weird spot right now")
    assert not sub.NAMES_A_SUBJECT.search("the fans are not going to like this")


def test_a_panel_question_supports_a_lead_in_but_never_triggers_the_check():
    """18 Dec 2026: the question "You left G2, obviously" made valyn's answer about FNATIC's culture
    look like it needed context it does not need, and the card was refused."""
    question = "this question is specifically for you, Valen. You left G2, obviously, how has it been"
    answer = ("I think having someone like myself for a new team is really good because I'm more "
              "than just an in game leader. I know how to build the systems of the team.")
    assert lead_in_overreaches("what he brings to new Fnatic", answer, support=question) == (False, "")
    # When the answer itself needs the context, the question may still supply it.
    left = "Honestly the management was the biggest reason I left, I didn't believe in it."
    over, _ = lead_in_overreaches("on leaving Gentle Mates for Fnatic", left,
                                  support="Martin, how did you go from Gentle Mates to Fnatic?")
    assert not over
    over, _ = lead_in_overreaches("on leaving Gentle Mates for Fnatic", left)
    assert over
