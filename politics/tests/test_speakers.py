"""Speaker turns and the rules for naming a voice. All synthetic: no model, no audio."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from politics import speakers  # noqa: E402
from politics.models import ANCHORS, Binding, Episode, Turn, TWord  # noqa: E402
from politics.speakers import (  # noqa: E402
    answer_turn_words,
    bind,
    diarize,
    preceding_other_turn,
    spans_one_turn,
    turn_containing,
)

OFFICIAL = {"id": "wh", "show": "White House", "anchor": "official_single_speaker", "principal": "Donald Trump"}
INTERVIEW = {"id": "show", "show": "Morning Show", "anchor": "host_introduction"}
FILLER = "and so the question this morning is really about what happens next in the country"


HOSTS = [
    {"name": "Olivier Bost", "aliases": [], "byline": False},
    {"name": "Alexis Morel", "aliases": [], "byline": False},
    {"name": "Dan Senor", "aliases": [], "byline": False},
]


def W(text: str, start: float, step: float = 0.4) -> list[TWord]:
    return [TWord(w, round(start + i * step, 3), round(start + (i + 1) * step, 3)) for i, w in enumerate(text.split())]


def T(speaker: str, start: float, end: float) -> Turn:
    return Turn(speaker, start, end)


def episode(title: str = "An interview", description: str = "", show: str = "Morning Show", lang: str = "en") -> Episode:
    return Episode(id="e1", feed="show", show=show, title=title, published="2026-11-09", lang=lang,
                   page_url="https://example.org/e", media_url="https://example.org/a", description=description)


def conversation(intro: str, reply: str = FILLER, host_after: float = 300.0, guest_after: float = 300.0):
    """Host SPK_0 says `intro`, SPK_1 replies, then each talks for a stated time."""
    words = W(intro, 5.0)
    intro_end = words[-1].end
    answer = W(reply, intro_end + 1.0)
    answer_end = answer[-1].end
    words += answer
    turns = [T("SPK_0", 5.0, intro_end), T("SPK_1", answer[0].start, answer_end)]
    if host_after:
        turns.append(T("SPK_0", answer_end + 1, answer_end + 1 + host_after))
    if guest_after:
        last = turns[-1].end
        turns.append(T("SPK_1", last + 1, last + 1 + guest_after))
    return words, turns


# --- spans_one_turn ---------------------------------------------------------


def test_span_inside_one_turn():
    assert spans_one_turn([T("SPK_0", 0, 10), T("SPK_1", 10, 20)], 2, 8) == "SPK_0"


def test_span_across_a_speaker_change_is_nobodys():
    assert spans_one_turn([T("SPK_0", 0, 10), T("SPK_1", 10, 20)], 8, 12) is None


def test_span_threshold_is_ninety_percent():
    turns = [T("SPK_0", 0, 9), T("SPK_1", 9, 20)]
    assert spans_one_turn(turns, 0, 10) == "SPK_0"
    assert spans_one_turn(turns, 0, 10.2) is None


def test_someone_cutting_in_breaks_the_span_even_for_the_same_voice():
    turns = [T("SPK_0", 0, 10), T("SPK_1", 10, 10.5), T("SPK_0", 10.5, 20)]
    assert spans_one_turn(turns, 0, 20) is None


def test_empty_span_is_refused():
    assert spans_one_turn([T("SPK_0", 0, 10)], 5, 5) is None


def test_no_turns_no_span():
    assert spans_one_turn([], 1, 2) is None


def test_overlapping_voices_are_nobodys():
    assert spans_one_turn([T("SPK_0", 0, 10), T("SPK_1", 2, 8)], 1, 9) is None


# --- turn_containing -------------------------------------------------------


def test_turn_containing_finds_the_turn_and_gaps_find_nothing():
    turns = [T("SPK_0", 0, 5), T("SPK_1", 7, 9)]
    assert turn_containing(turns, 3).speaker == "SPK_0"
    assert turn_containing(turns, 6) is None


def test_turn_containing_on_a_shared_edge_takes_the_later_turn():
    assert turn_containing([T("SPK_0", 0, 5), T("SPK_1", 5, 9)], 5).speaker == "SPK_1"


def test_turn_containing_at_the_very_end():
    assert turn_containing([T("SPK_0", 0, 5)], 5).speaker == "SPK_0"


# --- answer_turn_words ------------------------------------------------------


def test_answer_turn_words_is_the_whole_run():
    words = W("what do you think", 0) + W("I think this and that and the other", 2)
    turns = [T("SPK_1", 0, 1.8), T("SPK_0", 2, 3.5), T("SPK_0", 3.5, 6)]
    assert [w.text for w in answer_turn_words(words, turns, 2.4, 3.0)] == "I think this and that and the other".split()


def test_answer_turn_words_stops_at_the_other_voice():
    words = W("one two", 0) + W("three four", 1) + W("five six", 2)
    turns = [T("SPK_0", 0, 0.9), T("SPK_1", 1, 1.9), T("SPK_0", 2, 3)]
    assert [w.text for w in answer_turn_words(words, turns, 1.1, 1.7)] == ["three", "four"]


def test_answer_turn_words_stops_at_a_long_silence():
    words = W("first answer", 0) + W("second answer", 10)
    turns = [T("SPK_0", 0, 0.8), T("SPK_0", 10, 10.8)]
    assert [w.text for w in answer_turn_words(words, turns, 10.1, 10.7)] == ["second", "answer"]


def test_answer_turn_words_empty_when_span_crosses_a_change():
    words = W("one two three four", 0)
    assert answer_turn_words(words, [T("SPK_0", 0, 0.8), T("SPK_1", 0.8, 1.6)], 0.2, 1.4) == []


# --- preceding_other_turn ---------------------------------------------------


def test_preceding_turn_is_the_question():
    words = W("is that true", 0) + W("yes it is", 2)
    turns = [T("SPK_1", 0, 1.2), T("SPK_0", 2, 3.2)]
    assert [w.text for w in preceding_other_turn(words, turns, 2.4)] == ["is", "that", "true"]


def test_preceding_turn_steps_over_the_same_voice():
    words = W("is that true", 0) + W("well", 2) + W("yes", 2.5)
    turns = [T("SPK_1", 0, 1.2), T("SPK_0", 2, 2.4), T("SPK_0", 2.5, 3.0)]
    assert [w.text for w in preceding_other_turn(words, turns, 2.6)] == ["is", "that", "true"]


def test_preceding_turn_empty_at_the_start():
    assert preceding_other_turn(W("hello there", 0), [T("SPK_0", 0, 1)], 0.2) == []


def test_off_mic_question_is_not_replaced_by_an_older_one():
    """The real gaggle: the answer at 150s followed a question nobody transcribed."""
    words = W("what about Dana", 50) + W("that was a joke go ahead", 55) + W("I have not spoken to him", 62)
    turns = [T("SPK_1", 50, 51.2), T("SPK_0", 55, 57.4), T("SPK_0", 62, 64.4)]
    assert preceding_other_turn(words, turns, 62.4) == []


def test_preceding_turn_empty_after_a_long_silence_from_the_other_voice():
    words = W("is that true", 0) + W("yes", 20)
    assert preceding_other_turn(words, [T("SPK_1", 0, 1.2), T("SPK_0", 20, 21)], 20.1) == []


def test_preceding_turn_allows_a_word_starting_just_before_the_cut():
    words = W("is that true", 0) + W("yes it is", 2)
    turns = [T("SPK_1", 0, 1.2), T("SPK_0", 2, 3.2)]
    assert [w.text for w in preceding_other_turn(words, turns, 1.8)] == ["is", "that", "true"]


# --- official_single_speaker ------------------------------------------------


def test_official_binds_the_dominant_voice():
    b = bind(episode(), [], [T("SPK_0", 0, 80), T("SPK_1", 80, 100)], OFFICIAL, [])
    assert (b.name, b.cluster, b.anchor, b.refusal) == ("Donald Trump", "SPK_0", "official_single_speaker", "")
    assert b.share == pytest.approx(0.8)
    assert "80%" in b.evidence


def test_official_binds_a_lone_voice():
    assert bind(episode(), [], [T("SPK_0", 0, 80)], OFFICIAL, []).name == "Donald Trump"


def test_official_refuses_below_the_share():
    b = bind(episode(), [], [T("SPK_0", 0, 54), T("SPK_1", 54, 74), T("SPK_2", 74, 100)], OFFICIAL, [])
    assert not b.name and "54%" in b.refusal and "55%" in b.refusal


def test_official_refuses_below_the_ratio():
    b = bind(episode(), [], [T("SPK_0", 0, 60), T("SPK_1", 60, 90), T("SPK_2", 90, 100)], OFFICIAL, [])
    assert not b.name and "2.0x" in b.refusal


def test_official_ratio_exactly_met_binds():
    b = bind(episode(), [], [T("SPK_0", 0, 62.5), T("SPK_1", 62.5, 87.5), T("SPK_2", 87.5, 100)], OFFICIAL, [])
    assert b.name == "Donald Trump"


def test_official_needs_a_principal():
    feed = {**OFFICIAL, "principal": ""}
    b = bind(episode(), [], [T("SPK_0", 0, 80)], feed, [])
    assert not b.name and "principal" in b.refusal


def test_official_refuses_without_turns():
    b = bind(episode(), [], [], OFFICIAL, [])
    assert not b.name and "no speaker turns" in b.refusal


# --- host_introduction: the patterns ----------------------------------------


@pytest.mark.parametrize("intro", [
    "today I am joined by Michael Oren who knows this better than anyone",
    "I'm joined once again by Senator Michael Oren so let's start",
    "my guest today is Michael Oren and we have a lot to cover",
    "my guest Michael Oren is here so let's begin at the beginning",
    "welcome Michael Oren it is good to have you with us",
    "welcome back to the show Michael Oren it is good to have you",
    "Michael Oren, thank you for being with us this morning",
    "Michael Oren thank you for being with us this morning",
])
def test_english_introductions(intro):
    words, turns = conversation(intro)
    b = bind(episode("Israel and Iran with Michael Oren"), words, turns, INTERVIEW, [])
    assert (b.name, b.cluster, b.anchor, b.refusal) == ("Michael Oren", "SPK_1", "host_introduction", "")
    assert b.share > 0.4


@pytest.mark.parametrize("intro", [
    "Bonjour Thierry Breton et merci d'être avec nous ce matin",
    "bonjour, Thierry Breton, merci d'être avec nous ce matin",
    "Notre invité ce matin Thierry Breton vous publiez un livre",
    "notre invité est Monsieur Thierry Breton et nous parlons de ce livre",
    "Vous êtes Thierry Breton et vous publiez un livre chez Plon",
    "Thierry Breton, bonjour et merci d'être avec nous",
    "Thierry Breton bonjour et merci d'être avec nous",
])
def test_french_introductions(intro):
    words, turns = conversation(intro)
    b = bind(episode('Thierry Breton : "Face aux empires"', lang="fr"), words, turns, INTERVIEW, [])
    assert (b.name, b.cluster, b.anchor, b.refusal) == ("Thierry Breton", "SPK_1", "host_introduction", "")


def test_transcript_with_no_punctuation_at_all():
    """whisper-1's word list is exactly this: the real France Inter opening."""
    words, turns = conversation("Radio France Bonjour Thierry Breton Bonjour Merci d être avec nous sur France Inter")
    b = bind(episode("Thierry Breton : les empires", lang="fr"), words, turns, INTERVIEW, [])
    assert b.name == "Thierry Breton"


def test_guest_phrase_may_rely_on_the_description():
    words, turns = conversation("my guest today is Michael Oren and we have a lot to cover")
    b = bind(episode("Iran", "We talk to Michael Oren about Iran."), words, turns, INTERVIEW, [])
    assert b.name == "Michael Oren"


def test_bare_greeting_of_a_roster_host_named_in_the_description_refuses():
    """The Grand Jury description names its presenter, not always its guest."""
    words, turns = conversation("Bonjour Olivier Bost merci d'être avec nous ce matin")
    b = bind(episode("Le journal", "Ecoutez le journal avec Olivier Bost"), words, turns, INTERVIEW, HOSTS)
    assert not b.name and "hosts are never bylined" in b.refusal


def test_greeting_the_audience_does_not_introduce_the_presenter():
    """The real Grand Jury opening: a voice-over, then the host says hello to everyone."""
    words, turns = conversation("Le Grand Jury présenté par Olivier Bost Bonjour à tous bienvenue dans ce Grand Jury")
    b = bind(episode("Olivier Bost reçoit"), words, turns, INTERVIEW, [])
    assert not b.name and "no spoken introduction" in b.refusal


def test_accents_and_hyphens_survive_a_transcriber_that_drops_them():
    words, turns = conversation("Bonjour Jean Noel Barrot merci d'être là")
    b = bind(episode("Le Grand Jury de Jean-Noël Barrot, ministre"), words, turns, INTERVIEW, [])
    assert b.name == "Jean-Noël Barrot"


def test_roster_supplies_the_verified_spelling():
    words, turns = conversation("welcome Mike Oren it is good to have you")
    roster = [{"name": "Michael Oren", "aliases": ["Mike Oren"], "office": "Former ambassador"}]
    assert bind(episode("Iran with Mike Oren"), words, turns, INTERVIEW, roster).name == "Michael Oren"


def test_evidence_shows_the_introduction_and_the_reply():
    words, turns = conversation("welcome Michael Oren it is good to have you")
    b = bind(episode("Michael Oren"), words, turns, INTERVIEW, [])
    assert "welcome Michael Oren" in b.evidence and "SPK_1" in b.evidence and FILLER.split()[0] in b.evidence


# --- host_introduction: what must refuse -------------------------------------


def test_title_alone_names_nobody():
    words, turns = conversation("good morning everyone and let us get straight to the news")
    b = bind(episode("Michael Oren on Iran"), words, turns, INTERVIEW, [])
    assert not b.name and "no spoken introduction" in b.refusal


def test_spoken_name_missing_from_title_and_description_refuses():
    words, turns = conversation("welcome Michael Oren it is good to have you")
    b = bind(episode("Iran tonight", "A conversation about the region."), words, turns, INTERVIEW, [])
    assert not b.name and "no spoken introduction" in b.refusal


def test_honorific_in_the_title_stays_out_of_the_byline():
    words, turns = conversation("Senator Tom Cotton, thank you for being with us this morning")
    assert bind(episode("Senator Tom Cotton on Iran"), words, turns, INTERVIEW, []).name == "Tom Cotton"


def test_first_name_only_is_not_enough():
    words, turns = conversation("welcome Michael it is good to have you with us")
    b = bind(episode("Michael Oren on Iran"), words, turns, INTERVIEW, [])
    assert not b.name and b.refusal


def _late_intro(at: float):
    words = W("good morning everybody", 10) + W("welcome Michael Oren it is good to have you", at)
    reply = W(FILLER, words[-1].end + 1)
    turns = [T("SPK_0", 10, words[-1].end), T("SPK_1", reply[0].start, reply[-1].end + 900)]
    return words + reply, turns


@pytest.mark.parametrize("at", [421.0, 2000.0])
def test_an_introduction_anywhere_in_the_episode_counts_from_where_it_is_said(at):
    """Sunday shows introduce their third guest forty minutes in."""
    words, turns = _late_intro(at)
    b = bind(episode("Michael Oren"), words, turns, INTERVIEW, [])
    assert (b.name, b.cluster) == ("Michael Oren", "SPK_1")
    assert b.start == pytest.approx(at) and b.end > b.start
    assert f"at {at:.1f}s" in b.evidence


def test_introduction_after_a_long_cold_open_counts():
    words, turns = _late_intro(400)
    assert bind(episode("Michael Oren"), words, turns, INTERVIEW, []).name == "Michael Oren"


def test_guest_share_below_forty_percent_refuses():
    words, turns = conversation("welcome Michael Oren it is good to have you", host_after=340, guest_after=60)
    b = bind(episode("Michael Oren"), words, turns, INTERVIEW, [])
    assert not b.name and "40%" in b.refusal


def test_several_guests_announced_refuses():
    words, turns = conversation("my guests Lara Burns and Dalia Ziada join me this morning")
    b = bind(episode("The Brotherhood with Lara Burns and Dalia Ziada"), words, turns, INTERVIEW, [])
    assert not b.name and "several guests" in b.refusal


def test_plural_guest_phrase_refuses_even_with_one_name_understood():
    words, turns = conversation("my guests Lara Burns and someone else join me this morning")
    b = bind(episode("The Brotherhood with Lara Burns"), words, turns, INTERVIEW, [])
    assert not b.name and "several guests" in b.refusal


def test_someone_introducing_themselves_is_not_a_guest():
    """The Grand Jury opens with exactly this, an ad read by another presenter."""
    words, turns = conversation("Bonjour c'est Marc Fogiel je vous propose mon nouveau podcast")
    b = bind(episode("Un podcast", "Avec Marc Fogiel"), words, turns, INTERVIEW, [])
    assert not b.name and "no spoken introduction" in b.refusal


def test_refusal_reports_a_name_that_is_not_the_one_in_the_text():
    words, turns = conversation("Bonjour Jean Noël Durand vous êtes ministre de l'Europe")
    b = bind(episode("Le Grand Jury de Jean-Noël Barrot, ministre"), words, turns, INTERVIEW, [])
    assert not b.name and "Jean Noël Durand" in b.refusal


@pytest.mark.parametrize("title", ["Le grand jury d'Olivier Faure", "Le Grand Jury d’Olivier Faure, ministre"])
def test_a_name_straight_after_an_elision_is_whole(title):
    """How five real Grand Jury titles write their guest."""
    words, turns = conversation("Bonjour Olivier Faure merci d'être avec nous ce matin")
    assert bind(episode(title, lang="fr"), words, turns, INTERVIEW, []).name == "Olivier Faure"


def test_the_end_of_a_name_after_an_apostrophe_inside_it_is_not_whole():
    words, turns = conversation("Bonjour Brien Smith merci d'être avec nous ce matin")
    assert not bind(episode("An hour with Conan O'Brien Smith"), words, turns, INTERVIEW, []).name


def test_compound_first_name_alone_is_not_a_full_name():
    words, turns = conversation("Bonjour Jean Noël merci d'être avec nous ce matin")
    b = bind(episode("Le Grand Jury de Jean-Noël Barrot"), words, turns, INTERVIEW, [])
    assert not b.name


def test_second_half_of_a_compound_name_is_not_a_name():
    words, turns = conversation("Bonjour Noël Barrot merci d'être avec nous ce matin")
    b = bind(episode("Le Grand Jury de Jean-Noël Barrot"), words, turns, INTERVIEW, [])
    assert not b.name


def test_half_a_hyphenated_surname_is_not_a_name():
    words, turns = conversation("Bonjour Nicolas Dupont merci d'être avec nous")
    b = bind(episode("Le Grand Jury de Nicolas Dupont-Aignan"), words, turns, INTERVIEW, [])
    assert not b.name and "Nicolas Dupont" in b.refusal


def test_misheard_end_of_a_hyphenated_surname_gives_the_whole_name():
    words, turns = conversation("Bonjour Nicolas Dupont Agnan merci d'être avec nous")
    b = bind(episode("Le Grand Jury de Nicolas Dupont-Aignan"), words, turns, INTERVIEW, [])
    assert b.name == "Nicolas Dupont-Aignan" and "Nicolas Dupont Agnan" in b.evidence


def test_two_names_greeted_both_in_the_title_refuses():
    words, turns = conversation("Bonjour Emmanuelle Mignon Bonjour Gilles Finkelstein merci d'être là")
    b = bind(episode("Le débat Emmanuelle Mignon Gilles Finkelstein"), words, turns, INTERVIEW, [])
    assert not b.name and "several people" in b.refusal


def test_two_guest_phrases_for_different_people_refuses():
    words, turns = conversation("my guest Lara Burns is here and I am also joined by Dalia Ziada today")
    b = bind(episode("Lara Burns and Dalia Ziada"), words, turns, INTERVIEW, [])
    assert not b.name and "several" in b.refusal


def test_several_hosts_and_no_identifiable_guest_refuses():
    """Two presenters greet each other; nobody the title carries is ever introduced."""
    words = W("Bonjour Olivier Bost bonjour", 5) + W("Bonjour Thomas Despre et bienvenue à tous", 8) + W(FILLER, 12)
    turns = [T("SPK_0", 5, 7.6), T("SPK_1", 8, 11), T("SPK_2", 12, 300)]
    b = bind(episode("Le journal du matin", "Avec Olivier Bost et Thomas Despre"), words, turns, INTERVIEW, [])
    assert not b.name and "only in the description" in b.refusal


def test_team_member_greeted_does_not_displace_the_titled_guest():
    """France Inter lists the whole team in the description; only the guest is in the title."""
    words, turns = conversation("Bonjour Benjamin Duhamel. Bonjour Thierry Breton, merci d'être là")
    ep = episode("Thierry Breton : les empires", "équipe : Benjamin Duhamel - invités : Thierry Breton", lang="fr")
    assert bind(ep, words, turns, INTERVIEW, []).name == "Thierry Breton"


def test_guest_phrase_outranks_a_greeted_colleague_named_in_the_title():
    words, turns = conversation("Bonjour Olivier Bost. Notre invité Thierry Breton est là ce matin")
    ep = episode("Le Grand Jury avec Olivier Bost", "Thierry Breton était interrogé")
    assert bind(ep, words, turns, INTERVIEW, []).name == "Thierry Breton"


def test_expert_on_a_famous_name_is_not_an_introduction_of_that_name():
    words, turns = conversation("my guest today is an expert on Donald Trump and the region")
    b = bind(episode("Donald Trump and the Gulf"), words, turns, INTERVIEW, [])
    assert not b.name and "no spoken introduction" in b.refusal


def test_show_name_is_not_a_person():
    words, turns = conversation("bonjour France Inter nous sommes en direct ce matin")
    b = bind(episode("France Inter en direct"), words, turns, {**INTERVIEW, "show": "France Inter"}, [])
    assert not b.name


def test_host_named_in_the_show_is_not_the_guest():
    words, turns = conversation("welcome Dan Senor it is good to be here today")
    b = bind(episode("Dan Senor on Iran", show="Call Me Back (Dan Senor)"), words, turns, INTERVIEW, [])
    assert not b.name


def test_courtesy_reply_is_skipped_for_the_first_substantial_one():
    words = W("Bonjour Thierry Breton", 5) + W("Bonjour", 6.5) + W("Merci d'être là", 7.5) + W(FILLER, 9.5)
    turns = [T("SPK_0", 5, 6.2), T("SPK_1", 6.5, 6.9), T("SPK_0", 7.5, 9.0), T("SPK_1", 9.5, 300), T("SPK_0", 300, 500)]
    assert bind(episode("Thierry Breton"), words, turns, INTERVIEW, []).cluster == "SPK_1"


def test_cohost_addressing_the_guest_is_not_the_reply():
    words = W("Bonjour Thierry Breton", 5)
    cohost = W("Alors Thierry Breton on commence par ce livre que vous publiez chez Plon aujourd'hui", 7)
    guest = W(FILLER, cohost[-1].end + 1)
    words = words + cohost + guest
    turns = [T("SPK_0", 5, 6.2), T("SPK_1", 7, cohost[-1].end), T("SPK_2", guest[0].start, 300), T("SPK_0", 300, 400)]
    assert bind(episode("Thierry Breton"), words, turns, INTERVIEW, []).cluster == "SPK_2"


def test_only_voices_that_address_the_guest_means_no_guest():
    words = W("Bonjour Thierry Breton", 5)
    cohost = W("Alors Thierry Breton on commence par ce livre que vous publiez chez Plon aujourd'hui", 7)
    turns = [T("SPK_0", 5, 6.2), T("SPK_1", 7, cohost[-1].end), T("SPK_0", cohost[-1].end + 1, 60)]
    b = bind(episode("Thierry Breton"), words + cohost, turns, INTERVIEW, [])
    assert not b.name and "substantial reply" in b.refusal


def test_no_reply_at_all_refuses():
    words = W("welcome Michael Oren it is good to have you", 5)
    b = bind(episode("Michael Oren"), words, [T("SPK_0", 5, words[-1].end)], INTERVIEW, [])
    assert not b.name and "substantial reply" in b.refusal


def test_reply_too_late_refuses():
    words = W("welcome Michael Oren it is good to have you", 5)
    reply = W(FILLER, 300)
    turns = [T("SPK_0", 5, 100), T("SPK_1", 300, 700)]
    b = bind(episode("Michael Oren"), words + reply, turns, INTERVIEW, [])
    assert not b.name and "substantial reply" in b.refusal


def test_voice_over_intro_refuses():
    words, turns = conversation("welcome Michael Oren it is good to have you", host_after=0, guest_after=0)
    turns += [T("SPK_2", 40, 300), T("SPK_1", 300, 700)]
    b = bind(episode("Michael Oren"), words, turns, INTERVIEW, [])
    assert not b.name and "voice-over" in b.refusal


def test_louder_rival_than_the_first_reply_refuses():
    """A co-host answers first and gets 41%, but someone else talks more."""
    words, turns = conversation("welcome Michael Oren it is good to have you", host_after=0, guest_after=0)
    turns += [T("SPK_0", 40, 180), T("SPK_1", 180, 590), T("SPK_2", 590, 1040)]
    b = bind(episode("Michael Oren"), words, turns, INTERVIEW, [])
    assert not b.name and "several hosts" in b.refusal


def test_no_turns_refuses():
    words = W("welcome Michael Oren it is good to have you", 5)
    b = bind(episode("Michael Oren"), words, [], INTERVIEW, [])
    assert not b.name and "no speaker turns" in b.refusal


def test_no_words_refuses():
    b = bind(episode("Michael Oren"), [], [T("SPK_0", 0, 100)], INTERVIEW, [])
    assert not b.name and "no spoken introduction" in b.refusal


# --- anchors ---------------------------------------------------------------


def test_voiceprint_is_reserved():
    b = bind(episode(), [], [T("SPK_0", 0, 100)], {"anchor": "voiceprint", "principal": "Donald Trump"}, [])
    assert not b.name and b.anchor == "" and "reserved" in b.refusal


@pytest.mark.parametrize("anchor", ["title", "", "guess"])
def test_unknown_anchors_refuse(anchor):
    b = bind(episode("Donald Trump speaks"), [], [T("SPK_0", 0, 100)], {"anchor": anchor, "principal": "Donald Trump"}, [])
    assert not b.name and b.refusal


def test_refusals_never_claim_anything():
    refused = [
        bind(episode(), [], [], OFFICIAL, []),
        bind(episode("x"), [], [], INTERVIEW, []),
        bind(episode(), [], [], {"anchor": "voiceprint"}, []),
    ]
    for b in refused:
        assert b == Binding(refusal=b.refusal) and b.refusal


def test_binding_anchors_are_in_the_contract():
    assert "voiceprint" in ANCHORS and "title" not in ANCHORS
    assert "self_introduction" in ANCHORS


# --- near spellings at the introduction --------------------------------------


@pytest.mark.parametrize("heard", ["Barraud", "Barreau", "Barot"])
def test_a_french_homophone_of_the_surname_binds(heard):
    words, turns = conversation(f"Bonjour Jean Noël {heard} vous êtes ministre de l'Europe")
    b = bind(episode("Le Grand Jury de Jean-Noël Barrot, ministre", lang="fr"), words, turns, INTERVIEW, [])
    assert (b.name, b.cluster, b.anchor) == ("Jean-Noël Barrot", "SPK_1", "host_introduction")
    assert f"Jean Noël {heard}" in b.evidence and "sounds the same in French" in b.evidence


def test_an_english_near_spelling_binds_and_says_what_was_heard():
    words, turns = conversation("welcome Mark Halpern it is good to have you back on the show")
    b = bind(episode("A BLUE TSUNAMI - with Mark Halperin"), words, turns, INTERVIEW, [])
    assert b.name == "Mark Halperin" and 'heard "Mark Halpern"' in b.evidence
    assert "sounds the same in English" in b.evidence


def test_two_letters_away_binds_and_three_does_not():
    assert speakers._surname_match("kaplan", "kaplin")
    assert speakers._surname_match("gottfried", "gotfreid")
    assert not speakers._surname_match("barrot", "barbier")
    words, turns = conversation("welcome Dalia Ziyada it is good to have you with us")
    assert bind(episode("Egypt with Dalia Ziada"), words, turns, INTERVIEW, []).name == "Dalia Ziada"
    words, turns = conversation("welcome Dalia Zimmer it is good to have you with us")
    assert not bind(episode("Egypt with Dalia Ziada"), words, turns, INTERVIEW, []).name


@pytest.mark.parametrize("written, heard", [("roy", "ray"), ("lee", "lea"), ("bay", "boy")])
def test_short_surnames_are_never_near_each_other(written, heard):
    assert not speakers._surname_match(written, heard)


def test_back_with_after_an_ad_break_introduces_the_guest():
    """The real Call Me Back: the first introduction has a job title in the way."""
    lead = W("we are joined by longtime political journalist and analyst Mark Halpern", 200.0)
    back = W("And we are back with Mark Halpern. OK Mark quite a night", 390.0)
    guest = W(FILLER, back[-1].end + 1)
    last = guest[-1].end + 600
    turns = [T("SPK_0", 200.0, back[-1].end), T("SPK_1", guest[0].start, last), T("SPK_0", last + 1, last + 300)]
    b = bind(episode("A BLUE TSUNAMI - with Mark Halperin"), lead + back + guest, turns, INTERVIEW, [])
    assert (b.name, b.cluster) == ("Mark Halperin", "SPK_1") and 'heard "Mark Halpern"' in b.evidence


def test_back_with_must_be_followed_directly_by_the_name():
    words, turns = conversation("and we are back with more on Mark Halperin after a very long night")
    assert not bind(episode("with Mark Halperin"), words, turns, INTERVIEW, []).name


@pytest.mark.parametrize("intro", [
    "we are joined by Donald Trump's lawyer who has a lot to say this morning",
    "and we are back with Donald Trump's former lawyer to talk about all of this",
])
def test_a_possessive_is_not_an_introduction(intro):
    words, turns = conversation(intro)
    assert not bind(episode("Donald Trump and the law"), words, turns, INTERVIEW, []).name


def test_an_exact_spelling_records_no_mishearing():
    words, turns = conversation("Bonjour Jean Noël Barrot vous êtes ministre de l'Europe")
    b = bind(episode("Le Grand Jury de Jean-Noël Barrot"), words, turns, INTERVIEW, [])
    assert b.name == "Jean-Noël Barrot" and "heard" not in b.evidence


def test_the_forename_must_match():
    words, turns = conversation("Bonjour Pierre Barraud vous êtes ministre de l'Europe")
    b = bind(episode("Le Grand Jury de Jean-Noël Barrot"), words, turns, INTERVIEW, [])
    assert not b.name


def test_near_spelling_needs_a_spoken_full_name():
    words, turns = conversation("Bonjour Barraud vous êtes ministre de l'Europe")
    assert not bind(episode("Le Grand Jury de Jean-Noël Barrot"), words, turns, INTERVIEW, []).name


def test_near_spelling_never_matches_a_lowercase_word():
    words, turns = conversation("Bonjour Marc Parle merci d'être avec nous ce matin")
    assert not bind(episode("Un podcast", "Marc parle ce matin de la guerre"), words, turns, INTERVIEW, []).name


def test_two_people_near_the_spoken_name_is_no_evidence_for_either():
    words, turns = conversation("welcome Jean Barreau it is good to have you with us")
    b = bind(episode("Jean Barrot and Jean Barot"), words, turns, INTERVIEW, [])
    assert not b.name


def test_an_exact_name_beats_a_near_one():
    words, turns = conversation("welcome Jean Barrot it is good to have you with us")
    assert bind(episode("Jean Barrot and Jean Barrow"), words, turns, INTERVIEW, []).name == "Jean Barrot"


def test_a_near_spelling_of_a_roster_host_is_still_never_bylined():
    words, turns = conversation("welcome Olivier Bosc it is good to have you with us")
    b = bind(episode("Le journal d'Olivier Bost"), words, turns, INTERVIEW, HOSTS)
    assert not b.name and "hosts are never bylined" in b.refusal


def test_a_title_alone_still_names_nobody_when_the_spoken_name_is_near():
    words, turns = conversation("good morning everyone and let us get straight to the news")
    assert not bind(episode("Le Grand Jury de Jean-Noël Barrot"), words, turns, INTERVIEW, []).name


def test_a_cohost_addressing_the_guest_by_the_misheard_name_is_not_the_reply():
    intro = W("welcome Mark Halpern it is good to have you", 5.0)
    cohost = W("Halpern before we start tell us what you saw at the polling places this week", intro[-1].end + 1)
    guest = W(FILLER, cohost[-1].end + 1)
    last = guest[-1].end + 900
    turns = [T("SPK_0", 5.0, intro[-1].end), T("SPK_2", cohost[0].start, cohost[-1].end),
             T("SPK_1", guest[0].start, last), T("SPK_0", last + 1, last + 300)]
    b = bind(episode("with Mark Halperin"), intro + cohost + guest, turns, INTERVIEW, [])
    assert (b.name, b.cluster) == ("Mark Halperin", "SPK_1")


def test_the_voice_checks_still_apply_to_a_near_spelling():
    words, turns = conversation("welcome Mark Halpern it is good to have you back on the show", guest_after=60, host_after=340)
    b = bind(episode("with Mark Halperin"), words, turns, INTERVIEW, [])
    assert not b.name and "below the 40%" in b.refusal


# --- greeted, and named only in the description ------------------------------


def test_greeted_guest_who_is_the_only_person_described_binds():
    words, turns = conversation("Bonjour Pierre Gastineau merci d'être avec nous ce matin")
    description = "durée : 00:19:59 - Le 8h20 - Pierre Gastineau revient sur la guerre - équipe : Alexis Morel Vous aimez ce podcast ? Rendez-vous sur Radio France"
    b = bind(episode("La guerre du renseignement", description, lang="fr"), words, turns, INTERVIEW, HOSTS)
    assert (b.name, b.cluster, b.anchor) == ("Pierre Gastineau", "SPK_1", "host_introduction")
    assert "only greeted" in b.evidence and "not a roster host" in b.evidence


def test_a_second_person_in_the_description_keeps_the_refusal():
    """The real Saturday debate: two guests, and the description names both."""
    words, turns = conversation("Bonjour Gilles Finkelstein merci d'être avec nous ce matin")
    description = "L'avocate Emmanuelle Mignon et Gilles Finkelstein sont les débatteurs du samedi."
    b = bind(episode("Le débat", description, lang="fr"), words, turns, INTERVIEW, HOSTS)
    assert not b.name and "only in the description" in b.refusal


def test_a_host_not_on_the_roster_counts_as_a_second_person():
    words, turns = conversation("Bonjour Pierre Gastineau merci d'être avec nous ce matin")
    description = "par : Florence Paracuellos - Pierre Gastineau revient sur la guerre"
    assert not bind(episode("La guerre", description, lang="fr"), words, turns, INTERVIEW, HOSTS).name


def test_france_inter_template_binds_the_one_guest():
    """The real shape: guest named in the text, staff under "équipe :", job after the name."""
    words, turns = conversation("Bonjour Laurent Joly merci d'être avec nous ce matin")
    description = (
        "durée : 00:21:07 - L'Invité de 8h20 : le grand entretien - Laurent Joly, directeur de recherche au CNRS, "
        "publie \"Le Piège\" (Tallandier). - équipe : Florence Paracuellos, Benjamin Duhamel, Clémentine Sabrié "
        "- invités : Laurent Joly Historien spécialiste de l'extrême droite"
    )
    b = bind(episode("Quand la droite joue la carte identitaire", description, lang="fr"), words, turns, INTERVIEW, [])
    assert (b.name, b.anchor) == ("Laurent Joly", "host_introduction") and "only greeted" in b.evidence


def test_a_greeted_team_member_is_never_the_guest():
    words, turns = conversation("Bonjour Florence Paracuellos merci d'être avec nous ce matin")
    description = "Laurent Joly publie un livre. - équipe : Florence Paracuellos, Clémentine Sabrié"
    b = bind(episode("La droite", description, lang="fr"), words, turns, INTERVIEW, [])
    assert not b.name


def test_people_described_skips_hosts_titles_and_places():
    source = speakers._Sources(episode("t", "Le Monsieur Thierry Breton parle sur France Inter avec Olivier Bost."), {})
    assert set(source.people_described(HOSTS)) == {("thierry", "breton")}


# --- self_introduction -------------------------------------------------------

SELF_FEED = {"id": "still-counting", "show": "Still Counting", "anchor": "self_introduction", "principal": "Nate Silver"}
NEWSOM_FEED = {"id": "tign", "show": "This is Gavin Newsom", "anchor": "self_introduction", "principal": "Gavin Newsom"}
OPENING = "Welcome to Still Counting. I'm Galen Druke. I'm Clare Malone. And I'm Nate Silver. On today's show we talk about what the data is telling us"


def self_opening(said: str, voice: str = "SPK_2", at: float = 12.0):
    words = W(said, at)
    return words, [T(voice, words[0].start, words[-1].end), T("SPK_0", words[-1].end + 1, words[-1].end + 600)]


def three_hosts():
    """The real Still Counting opener, each voice saying its own name."""
    words = W(OPENING, 5.0)
    index = {w.text.strip("."): i for i, w in enumerate(words)}
    galen_end = words[index["Druke"]].end
    clare_end = words[index["Malone"]].end
    nate_end = words[index["Silver"]].end
    turns = [T("SPK_0", 5.0, galen_end), T("SPK_1", galen_end, clare_end), T("SPK_2", clare_end, nate_end),
             T("SPK_0", nate_end, words[-1].end + 500)]
    return words, turns


def test_each_voice_only_ever_claims_itself():
    words, turns = three_hosts()
    b = bind(episode("Midterms"), words, turns, SELF_FEED, [])
    assert (b.name, b.cluster, b.anchor, b.refusal) == ("Nate Silver", "SPK_2", "self_introduction", "")
    assert "I'm Nate Silver" in b.evidence and "SPK_2" in b.evidence


@pytest.mark.parametrize("said, principal", [
    ("Hi everyone, I'm Nate Silver and we have a lot of data today", "Nate Silver"),
    ("I am Nate Silver and we have a lot of data today", "Nate Silver"),
    ("Hey, this is Nate Silver with a quick update on the polls", "Nate Silver"),
    ("Bonjour, je suis Thierry Breton et nous parlons de l'Europe", "Thierry Breton"),
    ("This is Governor Gavin Newsom. And I want to talk about housing", "Gavin Newsom"),
    ("I'm a relatively sleepless Nate Silver. We have a combined eleven hours", "Nate Silver"),
])
def test_a_voice_stating_its_own_name_binds(said, principal):
    words, turns = self_opening(said)
    feed = {**SELF_FEED, "principal": principal}
    b = bind(episode("Midterms"), words, turns, feed, [])
    assert (b.name, b.cluster, b.anchor) == (principal, "SPK_2", "self_introduction")


def test_real_newsom_cold_open_binds_him_and_not_his_guest():
    first = W("This is Gavin Newsom.", 10.0)
    second = W("And this is Mike Murphy.", first[-1].end + 0.2)
    turns = [T("SPK_1", first[0].start, first[-1].end), T("SPK_0", second[0].start, second[-1].end + 600)]
    b = bind(episode("Midterms"), first + second, turns, NEWSOM_FEED, [])
    assert (b.name, b.cluster) == ("Gavin Newsom", "SPK_1")


@pytest.mark.parametrize("said", [
    "Welcome to This is Gavin Newsom and today we talk about housing",
    "Thanks for having me on This is Gavin Newsom it is great to be here",
    "I'm a big Gavin Newsom fan and I have been for many years",
    "I'm a friend of Gavin Newsom. We go back a long way",
    "I'm not Gavin Newsom but I do know him pretty well by now",
    "This is Gavin Newsom's podcast and I am very glad to be on it",
])
def test_saying_the_name_is_not_claiming_it(said):
    words, turns = self_opening(said)
    b = bind(episode("Midterms"), words, turns, NEWSOM_FEED, [])
    assert not b.name and "no voice can be shown" in b.refusal


def test_a_self_introduction_after_240_seconds_does_not_count():
    words, turns = self_opening("I'm Nate Silver and we have a lot of data today", at=241.0)
    b = bind(episode("Midterms"), words, turns, SELF_FEED, [])
    assert not b.name and "240" in b.refusal


def test_a_self_introduction_keeps_its_cold_open_window_and_a_guest_introduction_has_none():
    assert speakers.SELF_INTRO_SECONDS == 240.0 and not hasattr(speakers, "INTRO_SECONDS")


def test_a_claim_split_across_two_voices_proves_nothing():
    words = W("I'm Nate Silver and we have a lot of data today", 10.0)
    turns = [T("SPK_0", 10.0, words[1].end), T("SPK_2", words[1].end, words[-1].end + 600)]
    b = bind(episode("Midterms"), words, turns, SELF_FEED, [])
    assert not b.name and "split across voices" in b.refusal


def test_two_voices_claiming_the_name_refuses():
    first = W("I'm Nate Silver and hello", 10.0)
    second = W("this is Nate Silver and hello", first[-1].end + 1)
    turns = [T("SPK_0", first[0].start, first[-1].end), T("SPK_1", second[0].start, second[-1].end + 600)]
    b = bind(episode("Midterms"), first + second, turns, SELF_FEED, [])
    assert not b.name and "several voices" in b.refusal


def test_one_voice_naming_two_people_refuses():
    """A cohost's "I'm Clare Malone, and this is Nate Silver" is not Nate talking."""
    words = W("I'm Clare Malone and this is Nate Silver with the numbers today", 10.0)
    turns = [T("SPK_1", 10.0, words[-1].end + 600)]
    b = bind(episode("Midterms"), words, turns, SELF_FEED, [])
    assert not b.name and "also Clare Malone" in b.refusal


def test_self_introduction_needs_a_principal():
    words, turns = self_opening("I'm Nate Silver and we have a lot of data today")
    b = bind(episode("Midterms"), words, turns, {"id": "x", "anchor": "self_introduction"}, [])
    assert not b.name and "names no principal" in b.refusal


def test_self_introduction_needs_turns():
    assert "no speaker turns" in bind(episode("x"), W("I'm Nate Silver", 1.0), [], SELF_FEED, []).refusal


def test_a_roster_host_is_never_bylined_by_self_introduction():
    words, turns = self_opening("I'm Olivier Bost et nous sommes en direct sur RTL")
    b = bind(episode("x"), words, turns, {**SELF_FEED, "principal": "Olivier Bost"}, HOSTS)
    assert not b.name and "never bylined" in b.refusal


def test_the_sentence_itself_is_measured_when_there_is_audio(monkeypatch):
    words, turns = self_opening("I'm Nate Silver. And we have a lot of data today")
    ep = episode("Midterms")
    ep.audio_path = "/tmp/a.mp3"
    seen = []

    def judge(path, spoken, voices, cluster, start, end, ceiling):
        seen.append((path, cluster, start, end, ceiling))
        return None

    monkeypatch.setattr(speakers, "voice_problem", judge)
    assert bind(ep, words, turns, SELF_FEED, []).name == "Nate Silver"
    assert seen == [("/tmp/a.mp3", "SPK_2", words[0].start, words[2].end, speakers.SELF_NAME_CEILING)]


def test_a_sentence_that_is_not_that_voice_refuses(monkeypatch):
    words, turns = self_opening("I'm Nate Silver. And we have a lot of data today")
    ep = episode("Midterms")
    ep.audio_path = "/tmp/a.mp3"
    monkeypatch.setattr(speakers, "voice_problem", lambda *a: "rail7_voice: sounds like SPK_0, not SPK_2")
    b = bind(ep, words, turns, SELF_FEED, [])
    assert not b.name and "own voice" in b.refusal


def test_the_rail_accepts_the_new_anchor():
    from politics import rails
    words, turns = three_hosts()
    assert rails.binding_problem(bind(episode("Midterms"), words, turns, SELF_FEED, [])) is None


# --- diarize, with the model replaced by known vectors -----------------------


def _voice(seed: int) -> np.ndarray:
    v = np.random.default_rng(seed).normal(size=192)
    return v / np.linalg.norm(v)


class FakeModel:
    """Each window gets the vector of whichever voice owns its midpoint, plus noise."""

    def __init__(self, monkeypatch, schedule, tmp_path):
        self.schedule = schedule
        self.calls = 0
        self.rng = np.random.default_rng(7)
        monkeypatch.setattr(speakers, "_load_pcm", lambda path: np.zeros(int(speakers.SAMPLE_RATE * 2000), dtype=np.float32))
        monkeypatch.setattr(speakers, "_embed", self.embed)
        monkeypatch.setattr(speakers, "DATA", tmp_path)
        self.audio = tmp_path / "ep.mp3"
        self.audio.write_bytes(b"not really audio")

    def embed(self, pcm, windows):
        self.calls += 1
        out = []
        for start, end in windows:
            mid = (start + end) / 2
            seed = next(s for s, a, b in self.schedule if a <= mid < b)
            v = _voice(seed) + self.rng.normal(scale=0.012, size=192)
            out.append(v / np.linalg.norm(v))
        return np.array(out)


def steady_words(start: float, end: float) -> list[TWord]:
    n = int((end - start) / 0.4)
    return [TWord(f"w{i}", round(start + i * 0.4, 3), round(start + (i + 1) * 0.4, 3)) for i in range(n)]


def test_diarize_finds_two_voices_and_their_boundary(monkeypatch, tmp_path):
    fake = FakeModel(monkeypatch, [(1, 0, 30), (2, 30, 60), (1, 60, 1000)], tmp_path)
    words = steady_words(0, 90)
    turns = diarize(fake.audio, words)
    assert [t.speaker for t in turns] == ["SPK_0", "SPK_1", "SPK_0"]
    assert turns[0].end == pytest.approx(30, abs=1.0)
    assert turns[1].end == pytest.approx(60, abs=1.0)


def test_diarize_one_voice_is_one_cluster(monkeypatch, tmp_path):
    fake = FakeModel(monkeypatch, [(1, 0, 1000)], tmp_path)
    turns = diarize(fake.audio, steady_words(0, 90))
    assert {t.speaker for t in turns} == {"SPK_0"} and len(turns) == 1


def test_diarize_counts_three_voices(monkeypatch, tmp_path):
    fake = FakeModel(monkeypatch, [(1, 0, 40), (2, 40, 70), (3, 70, 100), (1, 100, 1000)], tmp_path)
    turns = diarize(fake.audio, steady_words(0, 130))
    assert sorted({t.speaker for t in turns}) == ["SPK_0", "SPK_1", "SPK_2"]


def test_diarize_edges_sit_on_words(monkeypatch, tmp_path):
    fake = FakeModel(monkeypatch, [(1, 0, 30), (2, 30, 1000)], tmp_path)
    words = steady_words(0, 60)
    edges = {w.start for w in words} | {w.end for w in words}
    for turn in diarize(fake.audio, words):
        assert turn.start in edges and turn.end in edges


def test_diarize_splits_a_long_silence(monkeypatch, tmp_path):
    fake = FakeModel(monkeypatch, [(1, 0, 1000)], tmp_path)
    turns = diarize(fake.audio, steady_words(0, 30) + steady_words(40, 70))
    assert len(turns) == 2 and turns[0].speaker == turns[1].speaker


def test_diarize_caches_under_data_turns(monkeypatch, tmp_path):
    fake = FakeModel(monkeypatch, [(1, 0, 30), (2, 30, 1000)], tmp_path)
    words = steady_words(0, 60)
    first = diarize(fake.audio, words)
    second = diarize(fake.audio, words)
    assert first == second and fake.calls == 1
    assert list((tmp_path / "turns").glob("*.json"))


def test_diarize_cache_is_keyed_to_the_words(monkeypatch, tmp_path):
    fake = FakeModel(monkeypatch, [(1, 0, 30), (2, 30, 1000)], tmp_path)
    diarize(fake.audio, steady_words(0, 60))
    diarize(fake.audio, steady_words(0, 50))
    assert fake.calls == 2


def test_diarize_recovers_from_a_corrupt_cache(monkeypatch, tmp_path):
    fake = FakeModel(monkeypatch, [(1, 0, 30), (2, 30, 1000)], tmp_path)
    words = steady_words(0, 60)
    diarize(fake.audio, words)
    next((tmp_path / "turns").glob("*.json")).write_text("{ torn")
    assert diarize(fake.audio, words) and fake.calls == 2


def test_diarize_no_words_is_no_turns(monkeypatch, tmp_path):
    fake = FakeModel(monkeypatch, [(1, 0, 1000)], tmp_path)
    assert diarize(fake.audio, []) == [] and fake.calls == 0


def test_diarize_too_little_speech_is_no_turns(monkeypatch, tmp_path):
    fake = FakeModel(monkeypatch, [(1, 0, 1000)], tmp_path)
    assert diarize(fake.audio, W("hi", 1.0)) == [] and fake.calls == 0


def test_smoothing_removes_a_one_word_flip_only():
    words = steady_words(0, 8)
    labels = [0] * 5 + [1] + [0] * 5 + [1] * 8
    assert speakers._smooth(words, labels)[:11] == [0] * 11
    assert speakers._smooth(words, labels)[11:] == [1] * 8


def _greeting_episode(description="Strauss Zelnick, CEO of Take-Two Interactive, talks Grand Theft Auto."):
    from politics.models import Episode
    return Episode(id="bi-1", feed="bi", show="BI", title="The CEO Behind Grand Theft Auto", published="2026-11-05",
                   lang="en", page_url="https://x", media_url="https://x", description=description)


def _greeting_world(host_share=0.15):
    from politics.models import TWord, Turn
    said = "Strauss, thank you for joining me today. It is a big week for the game."
    words, t = [], 0.0
    for token in said.split():
        words.append(TWord(token, t, t + 0.3)); t += 0.35
    host_end = t
    answer = "Well it is great to be here and the game is coming soon."
    for token in answer.split():
        words.append(TWord(token, t, t + 0.3)); t += 0.35
    guest_end = host_end + (t - host_end) / host_share * (1 - host_share)
    turns = [Turn("SPK_0", 0.0, host_end), Turn("SPK_1", host_end, guest_end)]
    return words, turns


ZELNICK = {"name": "Strauss Zelnick", "aliases": [], "verified": True, "flag": "🇺🇸"}


def test_a_first_name_greeting_binds_the_one_verified_person_described():
    words, turns = _greeting_world()
    b = speakers._bind_first_name_greeting(_greeting_episode(), words, turns, [ZELNICK])
    assert b.name == "Strauss Zelnick" and b.cluster == "SPK_1"


def test_a_first_name_greeting_needs_a_verified_person_in_the_description():
    words, turns = _greeting_world()
    assert not speakers._bind_first_name_greeting(_greeting_episode("A talk about games."), words, turns, [ZELNICK]).name
    assert not speakers._bind_first_name_greeting(_greeting_episode(), words, turns, [{**ZELNICK, "verified": False}]).name


def test_two_described_people_with_one_first_name_bind_nobody():
    words, turns = _greeting_world()
    other = {"name": "Strauss Other", "aliases": [], "verified": True}
    ep = _greeting_episode("Strauss Zelnick and Strauss Other talk.")
    assert not speakers._bind_first_name_greeting(ep, words, turns, [ZELNICK, other]).name


def test_a_first_name_greeting_needs_the_answering_voice_to_dominate():
    words, turns = _greeting_world(host_share=0.45)
    assert not speakers._bind_first_name_greeting(_greeting_episode(), words, turns, [ZELNICK]).name


def _presser(title, shares=(0.8, 0.1, 0.1)):
    from politics.models import Episode, Turn
    ep = Episode(id="ars-1", feed="ars", show="Arsenal", title=title, published="2026-11-10", lang="en",
                 page_url="https://x", media_url="https://www.youtube.com/watch?v=abc")
    turns, t = [], 0.0
    for n, share in enumerate(shares):
        turns.append(Turn(f"SPK_{n}", t, t + share * 100)); t += share * 100
    return ep, turns


ARTETA = {"name": "Mikel Arteta", "aliases": [], "verified": True, "flag": "🇪🇸"}
TITLED = {"id": "ars", "anchor": "official_titled", "title_must_match": r"^(?P<name>[A-Z][\w'-]+(?: [A-Z][\w'-]+)+) press conference"}


def test_an_official_titled_presser_binds_the_verified_named_speaker():
    ep, turns = _presser("Mikel Arteta press conference | Arsenal v Spurs")
    b = speakers.bind_all(ep, [], turns, TITLED, [ARTETA])[0]
    assert b.name == "Mikel Arteta" and b.cluster == "SPK_0" and b.anchor == "official_titled"


def test_an_official_titled_presser_refuses_unverified_names_and_shared_videos():
    ep, turns = _presser("Mikel Arteta press conference | Arsenal v Spurs")
    assert not speakers.bind_all(ep, [], turns, TITLED, [{**ARTETA, "verified": False}])[0].name
    assert not speakers.bind_all(ep, [], turns, TITLED, [])[0].name
    ep2, shared = _presser("Mikel Arteta press conference | Arsenal v Spurs", (0.5, 0.45, 0.05))
    assert not speakers.bind_all(ep2, [], shared, TITLED, [ARTETA])[0].name
    ep3, turns3 = _presser("Highlights | Arsenal 2-0 Spurs")
    assert not speakers.bind_all(ep3, [], turns3, TITLED, [ARTETA])[0].name


def test_a_feed_can_name_the_full_name_behind_a_surname_only_title():
    feed = {"id": "che", "anchor": "official_titled", "title_must_match": r"^(?P<name>[A-Z][A-Z' -]+): ",
            "title_names": {"Alonso": "Xabi Alonso"}}
    alonso = {"name": "Xabi Alonso", "aliases": [], "verified": True, "flag": "🇪🇸"}
    ep, turns = _presser("ALONSO: We were brave tonight")
    b = speakers.bind_all(ep, [], turns, feed, [alonso])[0]
    assert b.name == "Xabi Alonso" and b.anchor == "official_titled"
    # the surname alone is still nobody on a feed that does not map it
    plain = {k: v for k, v in feed.items() if k != "title_names"}
    assert not speakers.bind_all(ep, [], turns, plain, [alonso])[0].name
