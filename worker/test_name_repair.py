"""Repairing names the transcriber mangled, and rejecting words it invented.

Two different failures with two different answers:

  * A mangled name in the LEAD-IN is the model's own prose, not quoted speech,
    so "Leviathan" becomes "Leviatán" and the repair is reported. The rules say
    a name is never SILENTLY rewritten — reporting is what makes it not silent.

  * A garbled word in the QUOTE cannot be repaired, because repairing it would
    put words in someone's mouth. "double jewelist" is dropped instead.

The bar for both lists is the same: a spelling that CANNOT be correct.
"Valorant" and "duelist" are real and must never match. "fanatic" is a real
English word and was removed from the repair list for exactly that reason.
"""

from __future__ import annotations

import pytest

from substance import MANGLED_NAMES, reads_as_garbled, repair_names


@pytest.mark.parametrize("text,expected,note", [
    ("on Leviathan's adaptability", "Leviatán", "leviathan -> Leviatán"),
    ("on Sentinals form this split", "Sentinels", "sentinals -> Sentinels"),
    ("on G-2 depth", "G2", "g-2 -> G2"),
    ("on Team Liquide's map pool", "Team Liquid", "team liquide -> Team Liquid"),
])
def test_mangled_names_are_repaired_and_reported(text, expected, note):
    fixed, changes = repair_names(text)
    assert expected in fixed
    assert note in changes


def test_a_correct_name_is_left_alone():
    fixed, changes = repair_names("on Leviatán's adaptability")
    assert fixed == "on Leviatán's adaptability"
    assert changes == []


@pytest.mark.parametrize("text", [
    "a fanatic crowd in Toronto",
    "the fanatical support",
    "leviathans in the ocean are enormous",
])
def test_ordinary_english_is_not_rewritten(text):
    """The repair list must not contain real words.

    "fanatic" was in an early version of the list and would have rewritten
    ordinary speech into a team name.
    """
    fixed, changes = repair_names(text)
    assert fixed == text
    assert changes == []


def test_every_repair_target_is_reported():
    """No repair may happen without appearing in the returned list."""
    for wrong in MANGLED_NAMES:
        fixed, changes = repair_names(f"talking about {wrong} today")
        assert changes, f"{wrong} was repaired without being reported"


def test_empty_input_is_safe():
    assert repair_names("") == ("", [])
    assert repair_names(None) == (None, [])


@pytest.mark.parametrize("text,expected", [
    ("Valorant's declining viewership", "VALORANT's declining viewership"),
    ("the best valorant team in the world", "the best VALORANT team in the world"),
])
def test_the_game_is_written_in_full_caps(text, expected):
    """Riot style it VALORANT and the desk follows suit."""
    fixed, changes = repair_names(text)
    assert fixed == expected
    assert "valorant -> VALORANT" in changes


@pytest.mark.parametrize("already_right", [
    "VALORANT's declining viewership",
    "on Leviatán's adaptability",
    "Team Liquid's map pool",
])
def test_text_that_is_already_correct_reports_no_repair(already_right):
    """A case-insensitive match otherwise 'repairs' VALORANT into itself.

    That filed a warning on every correct card, which would train the editor
    to ignore the warning list.
    """
    fixed, changes = repair_names(already_right)
    assert fixed == already_right
    assert changes == []


@pytest.mark.parametrize("bad", [
    "their double jewelist Abyss experiments",
    "when you're playing double jewelists",
    "nothing about Valerant right there",
])
def test_invented_words_in_a_quote_are_rejected(bad):
    garbled, why = reads_as_garbled(bad)
    assert garbled is True
    assert why


@pytest.mark.parametrize("good", [
    "their double duelist Abyss experiments",
    "the best Valorant team in the world",
    "he is a duelist player at heart",
    "the the best team, like, in the world",  # a stutter is real speech
])
def test_real_speech_is_never_rejected(good):
    garbled, why = reads_as_garbled(good)
    assert garbled is False, why
