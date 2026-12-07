"""One guest per segment: where an introduction binds a voice, for how long, and
every way the desk refuses rather than guess. All synthetic: no model, no audio.

Shapes come from real Sunday shows and podcasts measured on 10 Nov 2026; names
are real only where the roster or a title would carry them in real life.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from politics import speakers  # noqa: E402
from politics.models import Episode, Turn, TWord  # noqa: E402

INTERVIEW = {"id": "show", "show": "Sunday Show", "anchor": "host_introduction"}
VERDICT = {"id": "verdict-cruz", "show": "Verdict with Ted Cruz", "anchor": "self_introduction", "principal": "Ted Cruz"}
FILLER = "and so the question this morning is really about what happens next in the country"

CRUZ = {"name": "Ted Cruz", "aliases": ["Senator Ted Cruz", "Senator Cruz"], "verified": True,
        "office": "United States Senator from Texas"}
NEWSOM = {"name": "Gavin Newsom", "aliases": ["Governor Gavin Newsom"], "verified": True, "office": "Governor of California"}
JEFFRIES = {"name": "Hakeem Jeffries", "aliases": ["Leader Jeffries", "Rep. Hakeem Jeffries"], "verified": True}
SANDERS = {"name": "Bernie Sanders", "aliases": ["Senator Bernie Sanders"], "verified": True}
RUBIO = {"name": "Marco Rubio", "aliases": ["Secretary Rubio"], "verified": True, "office": "United States Secretary of State"}
TRUMP = {"name": "Donald Trump", "aliases": ["President Trump", "President Donald Trump"], "verified": True,
         "office": "President of the United States"}
BASH = {"name": "Dana Bash", "aliases": [], "byline": False, "verified": True}
BEN = {"name": "Ben Ferguson", "aliases": [], "byline": False, "verified": False, "role": "host"}
PATEL = {"name": "Kash Patel", "aliases": ["Director Patel", "FBI Director Kash Patel"], "verified": True,
         "office": "Director of the Federal Bureau of Investigation"}
THUNE = {"name": "John Thune", "aliases": ["Majority Leader Thune", "Senate Majority Leader John Thune"], "verified": True}
MODI = {"name": "Narendra Modi", "aliases": ["PM Modi"], "verified": True}
KHAMENEI = {"name": "Ali Khamenei", "aliases": ["Ayatollah Khamenei", "Ayatollah Ali Khamenei"], "verified": True}
HARRIS = {"name": "Kamala Harris", "aliases": [], "verified": True}
LONG = " ".join([FILLER] * 3)


def W(text: str, start: float, step: float = 0.4) -> list[TWord]:
    return [TWord(w, round(start + i * step, 3), round(start + (i + 1) * step, 3)) for i, w in enumerate(text.split())]


def build(*parts, start: float = 5.0):
    """(speaker, text, hold): the text at 0.4s a word, then that voice keeps the floor `hold` seconds more."""
    words, turns, t = [], [], start
    for speaker, text, hold in parts:
        spoken = W(text, t) if text else []
        end = (spoken[-1].end if spoken else t) + hold
        words += spoken
        turns.append(Turn(speaker, t, end))
        t = end + 1.0
    return words, turns


def episode(title: str = "Sunday", description: str = "", show: str = "Sunday Show") -> Episode:
    return Episode(id="e1", feed="show", show=show, title=title, published="2026-11-09", lang="en",
                   page_url="https://example.org/e", media_url="https://example.org/a", description=description)


def bound(found):
    return [(b.name, b.cluster) for b in found if b.name]


def refusals(found) -> str:
    return " | ".join(b.refusal for b in found if b.refusal)


def at(words, text: str) -> float:
    return next(w.start for w in words if w.text == text)


# --- one guest per segment ----------------------------------------------------------


def test_two_guests_in_turn_are_each_bound_to_their_own_segment():
    words, turns = build(
        ("SPK_0", "Joining me now is Pete Aguilar of California.", 30),
        ("SPK_1", FILLER, 200),
        ("SPK_0", "Here with me now is Bernie Sanders of Vermont.", 30),
        ("SPK_2", FILLER, 200),
    )
    found = speakers.bind_all(episode(description="Pete Aguilar and Bernie Sanders on the week."), words, turns, INTERVIEW, [])
    assert bound(found) == [("Pete Aguilar", "SPK_1"), ("Bernie Sanders", "SPK_2")]
    first, second = [b for b in found if b.name]
    assert first.start == at(words, "Joining") and second.start == at(words, "with")
    assert first.end <= second.start and second.end == turns[-1].end
    assert 'at 5.0s: "Joining me now is Pete Aguilar"' in first.evidence


def test_a_window_of_zero_is_the_whole_episode_for_official_and_self_introduced_feeds():
    official = {"id": "wh", "show": "White House", "anchor": "official_single_speaker", "principal": "Donald Trump"}
    words, turns = build(("SPK_0", FILLER, 600))
    [b] = speakers.bind_all(episode(), words, turns, official, [])
    assert b.name == "Donald Trump" and (b.start, b.end) == (0.0, 0.0) and not b.windowed and b.holds(0, 1e9)
    words, turns = build(("SPK_2", "I'm Nate Silver and we have a lot of data today", 600))
    feed = {"id": "sc", "show": "Still Counting", "anchor": "self_introduction", "principal": "Nate Silver"}
    [b] = speakers.bind_all(episode(), words, turns, feed, [])
    assert b.name == "Nate Silver" and not b.windowed


def test_a_panel_binds_nobody_and_the_guest_after_it_still_binds():
    words, turns = build(
        ("SPK_0", "My panel is here with me. Hello everybody.", 30),
        ("SPK_1", FILLER, 100),
        ("SPK_2", FILLER, 100),
        ("SPK_0", "Joining me now is Pete Aguilar of California.", 30),
        ("SPK_3", FILLER, 200),
    )
    found = speakers.bind_all(episode(description="Pete Aguilar on the week."), words, turns, INTERVIEW, [])
    assert bound(found) == [("Pete Aguilar", "SPK_3")]
    [panel] = [b for b in found if "panel" in b.refusal]
    assert panel.start == 5.0 and panel.end == at(words, "Joining")


@pytest.mark.parametrize("intro", [
    "Joining me now are Lara Burns and Dalia Ziada.",
    "Lara Burns, Dalia Ziada, welcome to the show.",
    "My guests today are Lara Burns and Dalia Ziada.",
    "Brent Orrell and Keith Humphreys join us now.",
])
def test_two_guests_introduced_together_bind_nobody(intro):
    words, turns = build(("SPK_0", intro, 60), ("SPK_1", FILLER, 300), ("SPK_2", FILLER, 300))
    title = "with Lara Burns, Dalia Ziada, Brent Orrell and Keith Humphreys"
    found = speakers.bind_all(episode(title), words, turns, INTERVIEW, [])
    assert bound(found) == [] and "several" in refusals(found)


def test_one_voice_answering_two_introductions_binds_neither():
    """The real Meet the Press: one cluster held two NBC correspondents in different segments."""
    words, turns = build(
        ("SPK_0", "Joining me now is Pete Aguilar of California.", 30),
        ("SPK_1", FILLER, 200),
        ("SPK_0", "Here with me now is Bernie Sanders of Vermont.", 30),
        ("SPK_1", FILLER, 200),
    )
    found = speakers.bind_all(episode(description="Pete Aguilar and Bernie Sanders on the week."), words, turns, INTERVIEW, [])
    assert bound(found) == []
    # The first is refused as one voice answering two introductions; the second also because
    # that voice was heard before its own introduction.
    assert "one voice cannot be two people" in refusals(found)


def test_a_voice_that_talks_at_length_where_nobody_introduced_it_is_refused():
    words, turns = build(
        ("SPK_0", "Joining me now is Pete Aguilar of California.", 30),
        ("SPK_1", FILLER, 200),
        ("SPK_0", "and now a long report from our team in the field", 400),
        ("SPK_1", FILLER, 200),
    )
    found = speakers.bind_all(episode(description="Pete Aguilar on the week."), words, turns, INTERVIEW, [])
    assert bound(found) == [] and "may be two people merged" in refusals(found)


def test_a_farewell_answered_by_the_last_guest_never_names_the_next_voice():
    """The real State of the Union: "Adam Hamilton, thank you so much" and then the next guest speaks."""
    words, turns = build(
        ("SPK_0", "Joining me now is Pete Aguilar of California.", 30),
        ("SPK_1", FILLER, 200),
        ("SPK_0", "Pete Aguilar, thank you for being here.", 30),
        ("SPK_1", "Thank you so much for having me.", 0),
        ("SPK_0", "after the break something different", 1),
        ("SPK_2", FILLER, 200),
    )
    found = speakers.bind_all(episode(description="Pete Aguilar on the week."), words, turns, INTERVIEW, [])
    assert bound(found) == [("Pete Aguilar", "SPK_1")]
    assert "a farewell closes their segment and names nobody new" in refusals(found)
    first = next(b for b in found if b.name)
    assert first.end == at(words, "Pete") or first.end <= turns[2].start + 1e-6


def test_a_teaser_answered_by_a_clip_binds_nobody_and_the_real_introduction_does():
    words, turns = build(
        ("SPK_0", "Later my guest Michael Oren joins us.", 30),
        ("SPK_3", FILLER, 20),
        ("SPK_0", "but first the news of the week", 120),
        ("SPK_0", "Welcome back. Joining me now is Michael Oren.", 30),
        ("SPK_1", FILLER, 300),
    )
    found = speakers.bind_all(episode("Michael Oren on Iran"), words, turns, INTERVIEW, [])
    assert bound(found) == [("Michael Oren", "SPK_1")]
    assert "teaser or a clip" in refusals(found)
    assert next(b for b in found if b.name).start == at(words, "Joining")


def test_a_clip_of_someone_else_inside_the_segment_is_never_the_guest():
    words, turns = build(
        ("SPK_0", "Joining me now is Michael Oren.", 30),
        ("SPK_1", FILLER, 150),
        ("SPK_0", "let us listen to what the President said", 1),
        ("SPK_3", FILLER, 25),
        ("SPK_0", "your reaction", 1),
        ("SPK_1", FILLER, 150),
    )
    found = speakers.bind_all(episode("Michael Oren on Iran"), words, turns, INTERVIEW, [])
    assert bound(found) == [("Michael Oren", "SPK_1")]


def test_the_host_turning_to_another_guest_before_the_first_answer_refuses():
    """The real Fareed Zakaria GPS: Cass is introduced first, then "So Abby, what's the headline?"."""
    words, turns = build(
        ("SPK_0", "Joining me now is Oren Cass. He is a conservative thinker. And Abby McCloskey, a columnist. "
                  "So Abby, what is the headline?", 30),
        ("SPK_2", FILLER, 200),
        ("SPK_0", "Oren, what do you make of it?", 1),
        ("SPK_1", FILLER, 200),
    )
    found = speakers.bind_all(episode("The right", "Oren Cass and Abby McCloskey on the right."), words, turns, INTERVIEW, [])
    assert bound(found) == [] and 'turns to "Abby"' in refusals(found)


def test_a_guest_whose_answer_is_shared_with_another_voice_refuses():
    words, turns = build(
        ("SPK_0", "Joining me now is Michael Oren.", 30),
        ("SPK_1", FILLER, 150),
        ("SPK_2", FILLER, 140),
    )
    found = speakers.bind_all(episode("Michael Oren on Iran"), words, turns, INTERVIEW, [])
    assert bound(found) == [] and "is not the hosts'" in refusals(found)


def test_a_refused_segment_never_stops_the_next_one():
    words, turns = build(
        ("SPK_0", "Joining me now is Robert Garcia.", 30),      # not in the title, description or roster
        ("SPK_1", FILLER, 200),
        ("SPK_0", "Here with me now is Bernie Sanders.", 30),
        ("SPK_2", FILLER, 200),
    )
    found = speakers.bind_all(episode("Sunday"), words, turns, INTERVIEW, [SANDERS])
    assert bound(found) == [("Bernie Sanders", "SPK_2")]
    assert "Robert Garcia, found in neither the title, the description nor the verified roster" in refusals(found)


# --- corroboration --------------------------------------------------------------------


def test_a_verified_roster_person_corroborates_a_name_the_episode_text_lacks():
    words, turns = build(("SPK_0", "Joining me now is Senator Ted Cruz of Texas.", 30), ("SPK_1", FILLER, 300))
    [b] = [b for b in speakers.bind_all(episode("Sunday"), words, turns, INTERVIEW, [CRUZ]) if b.name]
    assert (b.name, b.cluster) == ("Ted Cruz", "SPK_1") and "verified roster" in b.evidence


def test_an_unverified_roster_person_corroborates_nothing():
    words, turns = build(("SPK_0", "Joining me now is Senator Ted Cruz of Texas.", 30), ("SPK_1", FILLER, 300))
    found = speakers.bind_all(episode("Sunday"), words, turns, INTERVIEW, [{**CRUZ, "verified": False}])
    assert bound(found) == [] and "no spoken introduction" in refusals(found)


def test_a_roster_alias_that_is_a_title_and_a_surname_names_nobody():
    index = speakers._roster_index([JEFFRIES, TRUMP])
    assert ("jeffries",) not in index and ("leader", "jeffries") not in index and ("trump",) not in index
    assert index[("hakeem", "jeffries")] == "Hakeem Jeffries"
    words, turns = build(("SPK_0", "Joining me now is Leader Jeffries.", 30), ("SPK_1", FILLER, 300))
    assert bound(speakers.bind_all(episode("Sunday"), words, turns, INTERVIEW, [JEFFRIES])) == []


def test_a_roster_host_introduced_as_a_guest_is_never_bylined():
    words, turns = build(("SPK_0", "Joining me now is Dana Bash.", 30), ("SPK_1", FILLER, 300))
    found = speakers.bind_all(episode("Sunday", "With Dana Bash."), words, turns, INTERVIEW, [BASH])
    assert bound(found) == [] and "hosts are never bylined" in refusals(found)


def test_a_bare_mr_president_names_nobody_even_with_the_title_and_the_roster():
    """The real 60 Minutes: an honorific, the title "President Trump", and no full name ever said."""
    words, turns = build(
        ("SPK_0", "Mr. President, thank you so much for doing this. We are going to start with the midterms.", 30),
        ("SPK_1", FILLER, 600),
    )
    found = speakers.bind_all(episode("Extended Interview: President Trump"), words, turns, INTERVIEW, [TRUMP])
    assert bound(found) == [] and "no spoken introduction" in refusals(found)


def test_a_job_written_in_lowercase_in_the_description_is_not_a_name():
    source = speakers._Sources(episode("x", "Trita Parsi, executive vice president of the Quincy Institute"), {})
    assert source.locate(("executive", "vice", "president")) is None
    assert source.locate(("trita", "parsi")).written == "Trita Parsi"


def test_a_name_reached_only_through_a_description_is_refused():
    """"is the top Democrat on the committee, Robert Garcia": who the description is about stays open."""
    words, turns = build(
        ("SPK_0", "Here with me now is the top Democrat on the House Oversight Committee, Congressman Robert Garcia.", 30),
        ("SPK_1", FILLER, 300),
    )
    found = speakers.bind_all(episode("Sunday", "Robert Garcia on oversight."), words, turns, INTERVIEW, [])
    assert bound(found) == [] and "only after a description" in refusals(found)


def test_a_name_ending_somebody_elses_sentence_is_not_greeted():
    words, turns = build(
        ("SPK_0", "She is the woman who beat Bernie Sanders. Thank you for joining us.", 30),
        ("SPK_1", FILLER, 300),
    )
    assert bound(speakers.bind_all(episode("Sunday"), words, turns, INTERVIEW, [SANDERS])) == []


# --- titled introductions --------------------------------------------------------------


@pytest.mark.parametrize("intro, roster, name", [
    ("Joining me now is Senator Ted Cruz.", [CRUZ], "Ted Cruz"),
    ("Joining me now is Secretary of State Marco Rubio.", [RUBIO], "Marco Rubio"),
    ("Governor Josh Shapiro, thank you for being here.", [], "Josh Shapiro"),
    ("Here with me now is independent Senator Bernie Sanders of Vermont.", [SANDERS], "Bernie Sanders"),
    ("Here with me now is Reverend and Senator elect Adam Hamilton.", [], "Adam Hamilton"),
    ("Here with me now is Attorney General Todd Blanche.", [], "Todd Blanche"),
])
def test_a_title_before_a_full_name_introduces_that_name(intro, roster, name):
    words, turns = build(("SPK_0", intro, 30), ("SPK_1", FILLER, 300))
    # A bare greeting counts for a name the title carries; the description lists three people.
    ep = episode("Sunday with Josh Shapiro", "Josh Shapiro, Adam Hamilton and Todd Blanche this week.")
    assert bound(speakers.bind_all(ep, words, turns, INTERVIEW, roster)) == [(name, "SPK_1")]


@pytest.mark.parametrize("intro", ["Joining me now is the Senator.", "Senator, thank you for being here."])
def test_a_bare_title_names_nobody_on_a_feed_without_a_principal(intro):
    words, turns = build(("SPK_0", intro, 30), ("SPK_1", FILLER, 300))
    assert bound(speakers.bind_all(episode("Ted Cruz on the week"), words, turns, INTERVIEW, [CRUZ])) == []


# --- a greeting by one name, completed from the full name said just before ---------------


def test_a_greeting_by_forename_completes_the_full_name_said_just_before():
    """The real Face the Nation: "a former official named Calley Means ... Calley, thank you"."""
    words, turns = build(
        ("SPK_0", "A former official named Calley Means made allegations this week. We spoke to him. "
                  "Calley, thank you for coming in.", 30),
        ("SPK_1", FILLER, 600),
    )
    [b] = [b for b in speakers.bind_all(episode("Extended Interview: Calley Means"), words, turns, INTERVIEW, []) if b.name]
    assert (b.name, b.cluster) == ("Calley Means", "SPK_1") and 'greeted as "Calley"' in b.evidence


def test_a_greeting_by_title_and_surname_completes_a_verified_name():
    """The real This Week: "Hakeem Jeffries. Leader Jeffries, thank you for joining us"."""
    words, turns = build(
        ("SPK_0", "We begin with the man expected to become Speaker, Hakeem Jeffries. Leader Jeffries, thank you for joining us.", 30),
        ("SPK_1", FILLER, 600),
    )
    [b] = [b for b in speakers.bind_all(episode("Full Episode"), words, turns, INTERVIEW, [JEFFRIES]) if b.name]
    assert (b.name, b.cluster) == ("Hakeem Jeffries", "SPK_1") and 'greeted as "Leader Jeffries"' in b.evidence


def test_a_one_word_greeting_that_two_full_names_could_complete_names_nobody():
    words, turns = build(
        ("SPK_0", "We spoke to Calley Means and to Calley Jones this week. Calley, thank you for coming in.", 30),
        ("SPK_1", FILLER, 600),
    )
    found = speakers.bind_all(episode("Calley Means and Calley Jones"), words, turns, INTERVIEW, [])
    assert bound(found) == []


# --- a show's own host, introduced by a co-host ---------------------------------------------


def test_the_show_name_is_no_introduction_but_the_title_said_to_the_principal_after_it_is():
    """The real Verdict opening (8f51c9356e): the show's name, then "And Senator, ..." to the senator."""
    words, turns = build(
        ("SPK_1", "Welcome, it is Verdict with Senator Ted Cruz, Ben Ferguson with you. And Senator, what happened?", 1),
        ("SPK_2", FILLER, 900),
        ("SPK_1", "a question from the co-host", 200),
    )
    [b] = speakers.bind_all(episode("It Begins"), words, turns, VERDICT, [CRUZ, BEN])
    assert (b.name, b.cluster, b.anchor) == ("Ted Cruz", "SPK_2", "host_introduction")
    assert not b.windowed and "bare title" in b.evidence and '"Senator,"' in b.evidence


def test_the_show_name_read_aloud_alone_introduces_nobody():
    """The real 67d06728e3 opening: "It is Vertic with Senator Ted Cruz, Ben Ferguson with you", and no
    address to the senator after it. Ben reads the same words with the senator away."""
    words, turns = build(
        ("SPK_1", "Welcome. It is Vertic with Senator Ted Cruz, Ben Ferguson with you. It is the week in review.", 1),
        ("SPK_2", FILLER, 900),
        ("SPK_1", "a question from the co-host", 200),
    )
    b = speakers.bind(episode("The Road Back", show="Verdict with Ted Cruz"), words, turns, VERDICT, [CRUZ, BEN])
    assert not b.name and "show's own name read aloud is not an introduction" in b.refusal


def test_the_principal_saying_the_show_name_does_not_make_the_cohost_the_principal():
    words, turns = build(
        ("SPK_2", "Welcome to Verdict with Ted Cruz.", 1),
        ("SPK_1", FILLER, 100),
        ("SPK_2", FILLER, 900),
    )
    b = speakers.bind(episode("x"), words, turns, VERDICT, [CRUZ])
    assert not b.name and "show's own name" in b.refusal
    # Cruz reads the show name and Ben is the main voice: Ben is never bound as Cruz.
    words, turns = build(
        ("SPK_2", "Welcome to Verdict with Ted Cruz, and here is Ben.", 5),
        ("SPK_1", LONG, 900),
        ("SPK_2", FILLER, 500),
    )
    assert speakers.bind_all(episode("x"), words, turns, VERDICT, [CRUZ, BEN])[0].name == ""


def test_a_bare_title_fitting_the_principals_verified_office_counts_on_a_principal_feed():
    words, turns = build(
        ("SPK_1", "Welcome back to the show. Senator, what happened this week?", 1),
        ("SPK_2", FILLER, 900),
        ("SPK_1", "a question from the co-host", 200),
    )
    [b] = speakers.bind_all(episode("x"), words, turns, VERDICT, [CRUZ])
    assert (b.name, b.cluster) == ("Ted Cruz", "SPK_2") and "bare title" in b.evidence


def test_a_bare_title_that_does_not_fit_the_principals_office_names_nobody():
    feed = {**VERDICT, "id": "tign", "show": "This is Gavin Newsom", "principal": "Gavin Newsom"}
    words, turns = build(
        ("SPK_1", "Welcome back to the show. Senator, what happened this week?", 1),
        ("SPK_2", FILLER, 900),
    )
    b = speakers.bind(episode("x"), words, turns, feed, [NEWSOM])
    assert not b.name and "no voice can be shown" in b.refusal


@pytest.mark.parametrize("address", [
    "Welcome back to the show. Senator, what happened this week?",
    "Welcome back to the show. Senator Ted Cruz, good to have you with us.",
])
def test_an_address_to_the_principal_needs_the_answering_voice_to_hold_most_of_the_episode(address):
    """Whether by title or by name, the answer must come from the main voice by the official margins."""
    parts = [("SPK_2", FILLER, 500), ("SPK_1", "a long co-host segment", 350), ("SPK_3", "a long report", 200)]
    words, turns = build(("SPK_1", address, 1), *parts)
    b = speakers.bind(episode("x"), words, turns, VERDICT, [CRUZ])
    assert not b.name and "main voice" in b.refusal and "55%" in b.refusal
    words, turns = build(("SPK_1", address, 1), ("SPK_2", FILLER, 900), ("SPK_1", "a co-host", 200))
    assert speakers.bind(episode("x"), words, turns, VERDICT, [CRUZ]).name == "Ted Cruz"


def test_an_address_to_the_principal_needs_the_official_margin_over_the_next_voice():
    """A guest interviewed at length can hold 55% of a show; 2.5x over the next voice it rarely does."""
    words, turns = build(
        ("SPK_1", "Welcome back to the show. Senator, what happened this week?", 1),
        ("SPK_2", FILLER, 600),
        ("SPK_1", "a long co-host segment", 280),
    )
    b = speakers.bind(episode("x"), words, turns, VERDICT, [CRUZ])
    assert not b.name and "2.5x is needed" in b.refusal


def test_the_cohost_path_never_reads_past_the_cold_open():
    words, turns = build(("SPK_1", "a long cold open about the week", 250),
                         ("SPK_1", "Welcome, it is Verdict with Senator Ted Cruz.", 1), ("SPK_2", FILLER, 900))
    assert not speakers.bind(episode("x"), words, turns, VERDICT, [CRUZ]).name


def test_a_cohost_greeting_the_guest_is_not_taken_for_the_guest():
    """Two-host shows: "Good morning, Senator" from the co-host before the guest answers."""
    words, turns = build(
        ("SPK_0", "Joining me now is Senator Ted Cruz of Texas.", 30),
        ("SPK_2", "Good morning, Senator.", 0),
        ("SPK_1", FILLER, 300),
        ("SPK_2", "a question from the co-host about the week ahead in the Senate", 60),
    )
    assert bound(speakers.bind_all(episode("Sunday"), words, turns, INTERVIEW, [CRUZ])) == [("Ted Cruz", "SPK_1")]


# --- review of 10 Nov 2026: shapes that put a name on the wrong voice -------------------------


def test_a_farewell_never_opens_a_segment_for_the_next_unannounced_guest():
    """The real This Week at 1080.5s: "Leader Hakeem Jeffries, thank you for joining us", then the next
    guest, whose own introduction was not understood, answers. The farewell binds nobody."""
    words, turns = build(
        ("SPK_0", "Joining me now is Adam Hamilton.", 30),
        ("SPK_1", FILLER, 300),
        ("SPK_0", "Adam Hamilton, thank you so much for being here this morning. Let's turn now to Vermont. "
                  "Good morning, sir.", 5),
        ("SPK_2", "Good morning, good to be with you. " + FILLER, 300),
        ("SPK_0", "And what about the House?", 30),
        ("SPK_2", FILLER, 200),
    )
    ep = episode("Nov. 8 - Adam Hamilton, Bernie Sanders", "Interviews with Adam Hamilton and Bernie Sanders.")
    found = speakers.bind_all(ep, words, turns, INTERVIEW, [])
    assert bound(found) == [("Adam Hamilton", "SPK_1")]
    assert "a farewell closes their segment and names nobody new" in refusals(found)
    assert next(b for b in found if b.name).end <= turns[2].start + 1e-6


def test_one_name_on_two_voices_is_refused_everywhere():
    """However it happens, a name bound to two voices in one episode is wrong at least once."""
    words, turns = build(
        ("SPK_0", "Joining me now is Pete Aguilar of California.", 30),
        ("SPK_1", FILLER, 200),
        ("SPK_0", "after the break something different", 200),
        ("SPK_0", "We are back with Pete Aguilar.", 30),
        ("SPK_2", FILLER, 200),
    )
    found = speakers.bind_all(episode(description="Pete Aguilar on the week."), words, turns, INTERVIEW, [])
    assert bound(found) == [] and refusals(found).count("one name is one voice") == 2


@pytest.mark.parametrize("greeting", [
    "Senator Amy Klobuchar, welcome to the program.",
    "Senator Amy Klobuchar, thank you for being here.",
])
def test_a_guest_phrase_never_outranks_a_different_person_greeted_after_it(greeting):
    """A teaser for one guest, then the first guest greeted by name: either could answer."""
    words, turns = build(
        ("SPK_0", "Coming up, my conversation with Pete Aguilar. Good morning and welcome. " + greeting, 30),
        ("SPK_1", "Good morning. " + FILLER, 400),
        ("SPK_0", "And what about the House?", 60),
        ("SPK_1", FILLER, 300),
        ("SPK_0", "Joining me now is Congressman Pete Aguilar.", 30),
        ("SPK_2", FILLER, 400),
        ("SPK_0", "And the Senate?", 30),
        ("SPK_2", FILLER, 100),
    )
    found = speakers.bind_all(episode("Sunday", "Pete Aguilar and Amy Klobuchar on the week."), words, turns, INTERVIEW, [])
    assert bound(found) == [("Pete Aguilar", "SPK_2")]
    assert "greeted before anyone answered" in refusals(found)


def test_a_teaser_answered_by_an_unannounced_guest_never_leaves_the_name_on_two_voices():
    words, turns = build(
        ("SPK_0", "Coming up, my conversation with Pete Aguilar. But first, let's bring in Senator Amy Klobuchar "
                  "of Minnesota. Senator, good morning.", 30),
        ("SPK_1", "Good morning. " + FILLER, 400),
        ("SPK_0", "And what about the House?", 60),
        ("SPK_1", FILLER, 300),
        ("SPK_0", "Joining me now is Congressman Pete Aguilar.", 30),
        ("SPK_2", FILLER, 400),
        ("SPK_0", "And the Senate?", 30),
        ("SPK_2", FILLER, 100),
    )
    found = speakers.bind_all(episode("Sunday", "Pete Aguilar and Amy Klobuchar on the week."), words, turns, INTERVIEW, [])
    assert ("Pete Aguilar", "SPK_1") not in bound(found)
    assert len({c for n, c in bound(found) if n == "Pete Aguilar"}) <= 1


@pytest.mark.parametrize("intro", [
    "Joining me now are Amy Walter of the Cook Political Report and David Brooks of the New York Times.",
    "I'm joined now by Amy Walter of the Cook Political Report and David Brooks of the New York Times.",
    "Joining me now is Amy Walter of the Cook Political Report and David Brooks of the New York Times.",
    "Let's bring in our political panel. Joining me now are Amy Walter and David Brooks.",
    "Joining me for insight and analysis are Amy Walter of Politico, David Brooks, a columnist for the paper, "
    "and Mark Short.",
])
def test_plural_introductions_bind_nobody(intro):
    """The real Meet the Press at 148.1s: "Joining me for insight and analysis are Jonathan Martin of
    Politico, Ashley Etienne, ... and Mark Short". The first to answer is not the first named."""
    words, turns = build(
        ("SPK_0", intro + " What do you make of Tuesday?", 5),
        ("SPK_2", FILLER, 300),
        ("SPK_0", "And what about the House?", 60),
        ("SPK_1", FILLER, 40),
        ("SPK_2", FILLER, 100),
    )
    found = speakers.bind_all(episode("Sunday", "Amy Walter and David Brooks on the midterms."), words, turns, INTERVIEW, [])
    assert bound(found) == [] and ("several" in refusals(found) or "panel" in refusals(found))


@pytest.mark.parametrize("intro", [
    "Joining me now are Pete Aguilar of California and Bernie Sanders of Vermont.",
    "Joining me now are Pete Aguilar from California and from Vermont Bernie Sanders.",
])
def test_are_introduces_more_than_one_guest_even_when_one_dominates(intro):
    words, turns = build(
        ("SPK_0", FILLER + ". " + intro, 60),
        ("SPK_2", LONG, 400),
        ("SPK_0", FILLER, 20),
        ("SPK_1", "I agree with all of that and I would add only this one small point here", 5),
        ("SPK_2", LONG, 300),
    )
    found = speakers.bind_all(episode("Sunday", "Pete Aguilar and Bernie Sanders on the week."), words, turns, INTERVIEW, [SANDERS])
    assert bound(found) == [] and "several" in refusals(found)


def test_our_adjective_panel_is_a_panel():
    words, turns = build(("SPK_0", "Let's bring in our political panel.", 30), ("SPK_1", FILLER, 300))
    scene = speakers._Scene(episode(), words, turns, INTERVIEW, [])
    events, _ = speakers._find_events(scene.tokens, scene.sources, [], scene.words, scene.voices)
    assert [e.kind for e in events] == ["panel"]


@pytest.mark.parametrize("cold_open, description", [
    # Cruz away: Ben reads the show name and hands over to a stand-in.
    ("Welcome, it is Verdict with Senator Ted Cruz, Ben Ferguson with you. The senator is on the road today, "
     "so I have a good friend of the show sitting in.", "Ben Ferguson talks to a friend."),
    # A guest who answers first and is the main voice.
    ("Welcome, it is Verdict with Senator Ted Cruz, Ben Ferguson with you, and today we have a very special "
     "guest in the studio. Sir, what a week it has been.", "Senator Ted Cruz and Ben Ferguson talk."),
    ("Welcome, it is Verdict with Senator Ted Cruz, Ben Ferguson with you. Joining me today is a special guest.",
     "Ben Ferguson talks."),
    ("Welcome, it is Verdict with Senator Ted Cruz, Ben Ferguson with you, and joining me today is Mike Lee. "
     "Senator, what happened?", "Ben Ferguson talks."),
    # The description announces a guest; Ben's "Senator," is said to that guest.
    ("Welcome, it is Verdict with Senator Ted Cruz, Ben Ferguson with you. And Senator, what a week.",
     "Senator Ted Cruz and Ben Ferguson welcome Senator Eric Schmidt for a wide-ranging discussion."),
    ("Welcome, it is Verdict with Senator Ted Cruz, Ben Ferguson with you. And Senator, what a week.",
     "Senator Ted Cruz and Ben Ferguson sit down with Sir Jacob Rees-Mogg."),
])
def test_a_principal_feed_with_a_guest_never_binds_the_principal_to_the_guest(cold_open, description):
    words, turns = build(
        ("SPK_0", "This is an iHeart podcast.", 1),
        ("SPK_1", cold_open, 10),
        ("SPK_3", "Thanks Ben. " + LONG, 900),
        ("SPK_1", FILLER, 200),
    )
    ep = episode("One-on-One" if "Rees" in description else "Week in review", description, show="Verdict with Ted Cruz")
    found = speakers.bind_all(ep, words, turns, VERDICT, [CRUZ, BEN])
    assert bound(found) == [], found


def test_the_voice_that_addresses_the_principal_never_answers_to_the_name():
    words, turns = build(
        ("SPK_1", "Welcome back to the show. Senator, what happened this week?", 1),
        ("SPK_2", FILLER, 60),
        ("SPK_2", "Well Senator, you tell me.", 1),
        ("SPK_1", FILLER, 60),
        ("SPK_2", LONG, 900),
    )
    b = speakers.bind(episode("x"), words, turns, VERDICT, [CRUZ])
    assert not b.name and "cannot be the principal" in b.refusal


def test_a_guest_greeting_someone_mid_answer_never_names_the_host():
    """A host's uncorroborated introduction, then the guest says "Joe Biden, thank you for your service"."""
    parts = [("SPK_0", "Joining me now is Kelly Smith.", 1),
             ("SPK_1", "Thanks for having me. Joe Biden, thank you for your service, that is what I would say to him.", 20)]
    for _ in range(5):
        parts += [("SPK_0", LONG, 40), ("SPK_1", LONG, 40)]
    words, turns = build(*parts)
    found = speakers.bind_all(episode("A conversation"), words, turns, INTERVIEW, [{**TRUMP, "name": "Joe Biden", "aliases": []}])
    assert bound(found) == []


@pytest.mark.parametrize("line", [
    "And I just want to say Donald Trump, thank you for the leadership.",   # mid-sentence
    "Donald Trump, thank you for the leadership.",                          # opens the sentence
])
def test_a_guest_thanking_someone_absent_never_names_the_voice_that_answers(line):
    words, turns = build(
        ("SPK_0", "Welcome back to the show. " + FILLER, 30),
        ("SPK_1", LONG + ". " + line, 30),
        ("SPK_0", LONG, 150),
        ("SPK_1", FILLER, 40),
        ("SPK_0", LONG, 150),
    )
    assert bound(speakers.bind_all(episode("A conversation"), words, turns, INTERVIEW, [TRUMP])) == []


def test_a_voice_that_answered_an_introduction_is_never_an_introducer_after_it():
    words, turns = build(
        ("SPK_0", "Joining me now is Pete Aguilar of California.", 30),
        ("SPK_1", FILLER + ".", 200),
        ("SPK_1", "Bernie Sanders, thank you for your leadership on this.", 2),
        ("SPK_0", LONG, 300),
    )
    found = speakers.bind_all(episode(description="Pete Aguilar on the week."), words, turns, INTERVIEW, [SANDERS])
    assert ("Bernie Sanders", "SPK_0") not in bound(found)
    assert "a guest mid-answer is not introducing anyone" in refusals(found)


@pytest.mark.parametrize("intro, binds", [
    ("Donald Trump is here in Davos this week and everyone wants to know what he will say. What do you expect?", False),
    ("Donald Trump is here to stay, whatever the courts say. What do you expect?", False),
    ("Doc Rivers is here with us in the studio.", True),
    ("Doc Rivers is here.", True),
])
def test_is_here_introduces_only_when_the_sentence_ends_there(intro, binds):
    words, turns = build(("SPK_0", "Good morning. " + intro, 30), ("SPK_1", LONG, 300), ("SPK_0", FILLER, 30), ("SPK_1", LONG, 120))
    roster = [TRUMP, {"name": "Doc Rivers", "aliases": [], "verified": True}]
    names = [n for n, _ in bound(speakers.bind_all(episode("Live"), words, turns, INTERVIEW, roster))]
    assert names == (["Doc Rivers"] if binds else [])


@pytest.mark.parametrize("intro", [
    "Joining me now is Bernie Sanders' former campaign manager.",
    "Here with me now is Bernie Sanders’ top adviser.",
    "My guest today is Kamala Harris' biographer.",
])
def test_a_possessive_ending_in_an_apostrophe_introduces_nobody(intro):
    words, turns = build(("SPK_0", FILLER + ". " + intro, 30), ("SPK_1", LONG, 300), ("SPK_0", FILLER, 30), ("SPK_1", LONG, 200))
    assert bound(speakers.bind_all(episode("Sunday"), words, turns, INTERVIEW, [SANDERS, HARRIS])) == []
    tokens = speakers._intro_tokens(speakers._Scene(episode(), words, turns, INTERVIEW, []).words)
    name_end = next(i for i, t in enumerate(tokens) if t.fold in ("sanders", "harris")) + 1
    assert speakers._possessive(tokens, name_end)


@pytest.mark.parametrize("intro", [
    "Director Patel, thank you for joining us.",
    "Majority Leader Thune, thanks for being here.",
    "Joining me now is Majority Leader Thune.",
    "PM Modi, thank you for joining us.",
    "Ayatollah Khamenei, thank you for joining us.",
])
def test_a_title_and_a_surname_bind_nobody_through_the_roster(intro):
    words, turns = build(("SPK_0", FILLER + ". " + intro, 20), ("SPK_1", LONG, 600), ("SPK_0", FILLER, 30))
    assert bound(speakers.bind_all(episode("Sunday"), words, turns, INTERVIEW, [PATEL, THUNE, MODI, KHAMENEI])) == []


def test_the_roster_index_holds_no_title_and_surname():
    index = speakers._roster_index([PATEL, THUNE, MODI, KHAMENEI])
    for key in [("director", "patel"), ("patel",), ("majority", "leader", "thune"), ("leader", "thune"),
                ("pm", "modi"), ("modi",), ("ayatollah", "khamenei"), ("khamenei",)]:
        assert key not in index and speakers._without_titles(key) not in index
    assert index[("kash", "patel")] == "Kash Patel" and index[("ali", "khamenei")] == "Ali Khamenei"


@pytest.mark.parametrize("title, intro", [
    ("Director Patel on the FBI", "Director Patel, thank you for joining us."),
    ("Chief Justice Roberts speaks", "Joining me now is Chief Justice Roberts."),
])
def test_a_title_and_a_surname_bind_nobody_through_the_title(title, intro):
    words, turns = build(("SPK_0", FILLER + ". " + intro, 20), ("SPK_1", LONG, 600), ("SPK_0", FILLER, 30))
    assert bound(speakers.bind_all(episode(title), words, turns, INTERVIEW, [])) == []


def test_a_full_name_after_an_office_still_introduces_that_name():
    words, turns = build(("SPK_0", "Joining me now is FBI Director Kash Patel.", 30), ("SPK_1", LONG, 600), ("SPK_0", FILLER, 30))
    assert bound(speakers.bind_all(episode("Sunday"), words, turns, INTERVIEW, [PATEL])) == [("Kash Patel", "SPK_1")]


QUESTION = "And what about the tariffs he keeps talking about in every speech this year?"


@pytest.mark.parametrize("line", [
    "I remember my conversation with Donald Trump in 2019 about exactly this.",
    "I was joined by Donald Trump at the rally that night.",
    "Donald Trump, thank you for the leadership.",
])
def test_a_guest_naming_someone_mid_answer_never_names_the_host_who_answers(line):
    """The guest's own introduction was not understood, so nothing marks the host's voice as a host's."""
    words, turns = build(
        ("SPK_0", "Welcome back to the show. " + QUESTION, 5),
        ("SPK_1", LONG + ". " + line, 30),
        ("SPK_0", QUESTION, 150), ("SPK_1", LONG, 40), ("SPK_0", QUESTION, 150), ("SPK_1", LONG, 40),
    )
    found = speakers.bind_all(episode("A conversation"), words, turns, INTERVIEW, [TRUMP])
    assert bound(found) == []


HOOVER = {"name": "Margaret Hoover", "aliases": [], "byline": False, "verified": True, "role": "host"}
FIRING_LINE = {"id": "firing-line", "show": "Firing Line with Margaret Hoover (PBS)", "anchor": "host_introduction"}


def _cold_open(host_line: str):
    """The real Firing Line opening: clips of the guest, the host's narration, then the welcome."""
    return build(
        ("SPK_0", "The president played people for being chumps and he told them he would never start wars.", 2),
        ("SPK_1", host_line + " Twenty years ago he led another blue wave as chair of the campaign committee.", 2),
        ("SPK_0", "in 2006 when I ran the effort to take the House there was exhaustion and disappointment.", 2),
        ("SPK_1", "Ambassador Rahm Emanuel, welcome to Firing Line.", 0),
        ("SPK_0", "Thank you. " + LONG, 300),
        ("SPK_1", QUESTION, 20),
        ("SPK_0", LONG, 300),
    )


def test_cold_open_clips_of_the_guest_count_once_the_host_has_said_whose_show_it_is():
    words, turns = _cold_open("I'm Margaret Hoover. This is the Firing Line podcast.")
    ep = episode("Rahm Emanuel on the blue wave", show="Firing Line with Margaret Hoover (PBS)")
    found = speakers.bind_all(ep, words, turns, FIRING_LINE, [HOOVER])
    assert bound(found) == [("Rahm Emanuel", "SPK_0")]


def test_cold_open_clips_of_the_guest_refuse_when_nobody_has_said_whose_show_it_is():
    words, turns = _cold_open("That was the former chief of staff.")
    ep = episode("Rahm Emanuel on the blue wave", show="Firing Line with Margaret Hoover (PBS)")
    found = speakers.bind_all(ep, words, turns, FIRING_LINE, [HOOVER])
    assert bound(found) == [] and "a guest is new at their introduction" in refusals(found)


def test_a_voice_that_says_it_hosts_the_show_is_never_the_guest():
    words, turns = build(
        ("SPK_0", "Joining me now is Pete Aguilar of California.", 30),
        ("SPK_1", "I'm Margaret Hoover and this is the Firing Line podcast. " + LONG, 300),
        ("SPK_0", FILLER, 30),
    )
    ep = episode("Pete Aguilar on the week", show="Firing Line with Margaret Hoover (PBS)")
    found = speakers.bind_all(ep, words, turns, FIRING_LINE, [HOOVER])
    assert bound(found) == [] and "a host's voice is never a guest's" in refusals(found)


# --- and the real shapes the guards above must leave bound ----------------------------------


@pytest.mark.parametrize("intro, title, roster, name", [
    # France 24: the sentence ends at the name; the next one is about someone else.
    ("Our guest this week is John Bolton. He served as National Security Advisor to Donald Trump. "
     "Thank you very much, Mr. Bolton.", "John Bolton says", [TRUMP], "John Bolton"),
    # Amanpour: a place after the name is not a second guest.
    ("Paul Krugman joins us from New York.", "Paul Krugman on affordability", [], "Paul Krugman"),
    # The Bill Simmons Podcast: a time of day before the name.
    ("All right, Thursday afternoon, Doc Rivers is here.", "With Doc Rivers", [], "Doc Rivers"),
    # Brian Tyler Cohen: a description, then the name set off by commas and greeted.
    ("I am so excited to be joined by the governor elect of the state of Georgia, Keisha Lance Bottoms, "
     "thanks so much for joining me.", "Keisha Lance Bottoms on her win", [], "Keisha Lance Bottoms"),
    # Meet the Press: a title and its tail before a surname completed from the full name just said.
    ("In Kansas, Adam Hamilton, a pastor, made history. And Senator elect Hamilton joins me now.",
     "Adam Hamilton, Bernie Sanders", [], "Adam Hamilton"),
])
def test_real_introductions_the_guards_leave_bound(intro, title, roster, name):
    words, turns = build(("SPK_0", intro, 30), ("SPK_1", "Thank you so much for having me. " + LONG, 400), ("SPK_0", FILLER, 30))
    assert bound(speakers.bind_all(episode(title), words, turns, INTERVIEW, roster)) == [(name, "SPK_1")]


def test_a_farewell_said_with_a_title_still_lets_the_next_introduced_guest_bind():
    """The real State of the Union at 1681s: "Senator elect Adam Hamilton, thank you so much for being
    here", a break, then "Here with me now is independent Senator Bernie Sanders"."""
    words, turns = build(
        ("SPK_0", "Here with me now is Reverend and Senator elect Adam Hamilton.", 30),
        ("SPK_1", LONG, 300),
        ("SPK_0", "Senator elect Adam Hamilton, thank you so much for being here this morning.", 0),
        ("SPK_1", "Thank you so much for having me.", 0),
        ("SPK_0", "After a quick break. Here with me now is independent Senator Bernie Sanders.", 30),
        ("SPK_2", LONG, 300),
    )
    ep = episode("Sunday", "Adam Hamilton and Bernie Sanders.")
    found = speakers.bind_all(ep, words, turns, INTERVIEW, [SANDERS])
    assert bound(found) == [("Adam Hamilton", "SPK_1"), ("Bernie Sanders", "SPK_2")]


def test_a_host_answering_an_ads_introduction_still_introduces_the_guest():
    """The real Decoder: an ad's "Jennifer Garner" answered by the host's voice is no earlier interview."""
    words, turns = build(
        ("SPK_9", "This episode is brought to you by Jennifer Garner and her new show.", 2),
        ("SPK_0", "Welcome to Decoder. " + FILLER, 30),
        ("SPK_0", "My guest today is Mitch Glazier.", 30),
        ("SPK_1", LONG, 400),
        ("SPK_0", FILLER, 30),
    )
    found = speakers.bind_all(episode("The man who fought napster", "Mitch Glazier of the RIAA."), words, turns,
                              {**INTERVIEW, "show": "Decoder"}, [])
    assert bound(found) == [("Mitch Glazier", "SPK_1")]
