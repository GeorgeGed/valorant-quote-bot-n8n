"""Short names and transcriber manglings, against George's own card.

9 November, reading a Sideshow card: "oxy = OXY, Cain = Canezerra, John =
JohnQT — but where's the flags?" Three names, three different causes, and the
measurements that separate them are in spoken_forms' docstring.
"""

import sys
from pathlib import Path

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

from editorial import HANDLES_THAT_ARE_WORDS, apply_casing, find_person  # noqa: E402
from spoken_forms import (CONTEXT_FORMS, licensing_evidence,  # noqa: E402
                          repair_spoken_forms, transcriber_forms)

CARD = ("The skuba thing I think adds weight to your conspiracy, but I don't "
        "think keiko is part of it.\n\nOxy brought Cain keiko.\n\nAnd then "
        "John, right?\n\nJohn is confirmed. It is a crazy team.")
LEAD = "on the strange rumored Sentinels roster"


def test_oxy_is_no_longer_gated_as_an_english_word():
    """17 of 17 occurrences in the clip corpus are the player, none English.

    Dropping it from `handles` was not enough: the gate is that list UNION the
    host dictionary, and this Mac's web2 carries "oxy" while the production
    image's wamerican may not — the machine-dependent split word_handles.json
    exists to end. `not_words` is subtracted after the dictionary pass.
    """
    assert "oxy" not in set(HANDLES_THAT_ARE_WORDS)
    assert apply_casing("I think oxy is a generational talent") == \
        "I think OXY is a generational talent"


def test_cain_is_not_aliased_because_cain_is_someone_else():
    """The fifth measured dead end for respelling by similarity.

    "cain" resolves to a different real person, so a global alias would move
    one player's flag onto another's name.
    """
    assert find_person("cain").handle == "Cain"
    assert find_person("cain").handle != "canezerra"
    assert "cain" not in transcriber_forms()


def test_the_spelling_whisper_actually_produces_is_aliased():
    """"Kayn Zera" appears 4 times in the transcripts and "canezerra" never."""
    assert find_person("kayn zera").handle == "canezerra"
    repaired, notes = repair_spoken_forms("get Kayn Zera and then just lock in")
    assert "canezerra" in repaired
    assert any("canezerra" in note for note in notes)


def test_a_short_form_fires_only_inside_its_own_context():
    """1 of 37 "john" occurrences is JohnQT. The other 36 must not move."""
    repaired, notes = repair_spoken_forms(CARD, LEAD)
    assert "johnqt" in repaired and "John" not in repaired
    assert "canezerra" in repaired and "Cain" not in repaired
    assert any("names sentinels" in note for note in notes)


def test_the_same_name_reads_the_same_way_every_time():
    """"And then johnqt, right? John is confirmed." looks broken.

    One flag per card is the desk's rule for FLAGS. It is not a rule about
    spelling: the name is either his or it is not.
    """
    repaired, notes = repair_spoken_forms(CARD, LEAD)
    assert repaired.count("johnqt") == 2
    assert any("(2x)" in note for note in notes)


def test_the_handle_whisper_split_in_two_is_put_back_together():
    """"Zekin duelist, Oxy duelist John, QT, Sentinels slash smokes" — the
    model breaks the handle on its capital, so repairing "John" alone leaves
    "johnqt, QT"."""
    repaired, _ = repair_spoken_forms(
        "Zekin duelist, Oxy duelist John, QT, Sentinels slash smokes",
        "Sentinels rebuild")
    assert "johnqt" in repaired
    assert "QT" not in repaired


def test_a_different_john_is_left_alone():
    for line in ("Team vacation, John, let's go somewhere",
                 "I feel bad for John, you know, the coach of the team",
                 "where were you when I was messaging John",
                 "He raised Cain about the patch"):
        repaired, notes = repair_spoken_forms(line)
        assert repaired == line, line
        assert notes == []


def test_leetspeak_handles_are_repaired_without_context():
    """A speech model cannot produce ZE1SH, N4RRATE or minibo0 at all.

    ZE1SH came back five different ways across five press conferences. All 48
    occurrences of these spellings in 146,661 words are people, which is why
    they need no context licence.
    """
    for spoken, handle in (("Zeich", "ZE1SH"), ("Zaysh", "ZE1SH"),
                           ("Abes", "Avez"), ("Narate", "N4RRATE"),
                           ("Sugetsu", "SUYGETSU"), ("Luxio", "lukxo"),
                           ("Cryo", "Cryocells"), ("Zekin", "zekken")):
        repaired, notes = repair_spoken_forms(f"my question is for {spoken}")
        assert repaired == f"my question is for {handle}", spoken
        assert any(handle in note for note in notes)


def test_the_licence_is_read_from_the_roster_not_written_down():
    """A transfer has to change the answer without a code change."""
    assert licensing_evidence("johnqt", "the Sentinels rebuild") != ""
    assert licensing_evidence("johnqt", "a quiet day in ranked") == ""


def test_every_context_entry_names_a_real_person():
    for handle in CONTEXT_FORMS:
        assert find_person(handle) is not None, handle
