"""Matching the format the desk actually publishes.

Reference cards from the live account:

    🎙️ FNS 🇨🇦 on who wins Champions 🏆:

    "I think LEV 🇦🇷 are probably clear favorites to win the tournament.

    You can't say otherwise, I don't think, from an objective point of view."

    [FNS Stream, Aug 30]

    🎙️ johnqt 🇲🇦 on NRG 🇺🇸 and Nongshim 🇰🇷's chances at Champions: ...

Four gaps this closes, each found by comparing my output to those:

  SPEAKER FLAG MISSING. Two FNS cards shipped as "🎙️ FNS on ..." beside four
  reading "🎙️ FNS 🇨🇦 on ...". Both were YouTube clips composed while the
  speaker was still the literal string "youtube"; the byline was corrected
  afterwards, but the flag was gone by then and nothing went back for it.

  TEAM FLAGS ONLY IN THE LEAD-IN. The published cards carry them inside the
  quote too — "LEV 🇦🇷 are probably clear favorites".

  TEAM CASING. "on Lev's chances to win Champions" shipped. The desk rule is
  cased, never expanded: LEV.

  LEVIATÁN. TEAM_MANGLINGS had no entry, so "Leviathan" — the English sea
  monster — survived into quote bodies. It is now repaired, but only with
  corroboration, because it is also a real English word.
"""

from __future__ import annotations

import pytest

from card_polish import (
    add_team_flags,
    fix_team_casing,
    restore_speaker_flag,
    team_flag_map,
)
from editorial import repair_team_names


# ----------------------------------------------------------- speaker flag


def test_a_flagless_byline_gets_its_flag_back():
    """The exact card that shipped without 🇨🇦."""
    draft = ('🎙️ FNS on the value of watching lower-tier playoff games:\n\n'
             '"Masters and Champs games are way more fun to watch."\n\n'
             '[FNS Stream, Aug 30]')
    fixed, note = restore_speaker_flag(draft, "FNS")
    assert fixed.splitlines()[0] == (
        "🎙️ FNS 🇨🇦 on the value of watching lower-tier playoff games:")
    assert "🇨🇦" in note


def test_an_existing_flag_is_not_duplicated():
    draft = '🎙️ FNS 🇨🇦 on something:\n\n"q"\n\n[FNS Stream, Aug 30]'
    fixed, note = restore_speaker_flag(draft, "FNS")
    assert fixed == draft
    assert note == ""
    assert fixed.count("🇨🇦") == 1


def test_running_it_twice_changes_nothing():
    """Enrichment is re-run; the doubled credit line came from ignoring this."""
    draft = '🎙️ FNS on something:\n\n"q"\n\n[FNS Stream, Aug 30]'
    once, _ = restore_speaker_flag(draft, "FNS")
    twice, note = restore_speaker_flag(once, "FNS")
    assert twice == once
    assert note == ""


def test_an_unknown_speaker_gets_no_flag():
    """No flag beats a guessed one — the rule predates this module."""
    draft = '🎙️ somebodynew on something:\n\n"q"\n\n[x]'
    fixed, note = restore_speaker_flag(draft, "somebodynew")
    assert fixed == draft and note == ""


def test_a_quote_body_flag_is_not_mistaken_for_a_byline_flag():
    """"🎙️ FNS on LEV 🇦🇷's chances" still needs the speaker's own flag."""
    draft = '🎙️ FNS on LEV 🇦🇷\'s chances:\n\n"q"\n\n[FNS Stream, Aug 30]'
    fixed, note = restore_speaker_flag(draft, "FNS")
    assert fixed.startswith("🎙️ FNS 🇨🇦 on")
    assert note


def test_a_malformed_draft_is_left_alone():
    assert restore_speaker_flag("", "FNS") == ("", "")
    assert restore_speaker_flag("no microphone here", "FNS")[1] == ""


# ------------------------------------------------------------ team casing


@pytest.mark.parametrize("text,expected", [
    ("on Lev's chances to win Champions", "on LEV's chances to win Champions"),
    ("prx looked strong", "PRX looked strong"),
    ("g2 and nrg both improved", "G2 and NRG both improved"),
    ("Mibr had a rough year", "MIBR had a rough year"),
])
def test_team_acronyms_are_cased(text, expected):
    assert fix_team_casing(text)[0] == expected


@pytest.mark.parametrize("text", [
    "the level of play was high",
    "he was clever about it",
    "a legendary run",
])
def test_ordinary_words_are_not_teams(text):
    """"lev" inside "level" must never be touched."""
    assert fix_team_casing(text)[0] == text


def test_correct_casing_reports_no_change():
    """A no-op must not generate a warning on every rebuild."""
    assert fix_team_casing("LEV beat PRX")[1] == []


# ------------------------------------------------------------- team flags


def test_the_published_fns_quote_is_reproduced():
    quote = ("I think LEV are probably clear favorites to win the tournament. "
             "You can't say otherwise, I don't think, from an objective point "
             "of view.")
    out, _ = add_team_flags(quote)
    assert out.startswith("I think LEV 🇦🇷 are probably clear favorites")


def test_the_published_johnqt_quote_is_reproduced():
    quote = ("I think NRG are gonna do good. They are just a well-rounded team. "
             "And Nongshim. I think Nongshim is peaking again.")
    out, _ = add_team_flags(quote)
    assert "NRG 🇺🇸" in out
    assert "Nongshim 🇰🇷" in out


def test_a_team_is_flagged_only_on_first_mention():
    """A flag on every mention reads as noise."""
    out, _ = add_team_flags("Nongshim played well. Nongshim are peaking. Nongshim!")
    assert out.count("🇰🇷") == 1


def test_loud_the_adjective_is_not_the_team():
    """Case-insensitive matching on acronyms would ruin this."""
    out, changes = add_team_flags("he was really loud about it")
    assert changes == []
    assert "🇧🇷" not in out


def test_loud_the_team_is_flagged():
    out, _ = add_team_flags("LOUD are still a top team")
    assert "LOUD 🇧🇷" in out


def test_an_already_flagged_team_is_not_double_flagged():
    out, changes = add_team_flags("MIBR 🇧🇷 had a rough year")
    assert out.count("🇧🇷") == 1
    assert changes == []


def test_the_number_of_flags_is_capped():
    """A quote naming six teams should not become a flag salad."""
    quote = "LEV, NRG, MIBR, PRX, G2 and LOUD all showed up"
    out, changes = add_team_flags(quote, limit=3)
    assert len(changes) <= 3


def test_the_map_only_contains_verified_flags():
    flags = team_flag_map()
    assert flags["LEV"] == "🇦🇷"
    assert flags["PRX"] == "🇸🇬"
    # VARREL is a Yokohama org despite a Korean roster — org, not players.
    assert flags.get("VARREL") == "🇯🇵"


# --------------------------------------------------------------- Leviatán


def test_leviathan_is_repaired_when_the_transcript_corroborates():
    out, changes = repair_team_names(
        "Leviathan gasta um lobo", "a Leviatán ganhou o mapa contra MIBR")
    assert "Leviatán" in out and "Leviathan" not in out


def test_the_sea_monster_is_left_alone():
    """It is a real English word; a quote must not gain a team name."""
    out, changes = repair_team_names(
        "the leviathan in the ocean", "we were talking about sea creatures")
    assert out == "the leviathan in the ocean"
    assert changes == []


@pytest.mark.parametrize("wrong", ["leviatan", "levitan", "leviotan"])
def test_impossible_spellings_are_repaired_unconditionally(wrong):
    """These cannot be any English word, so no corroboration is needed."""
    out, changes = repair_team_names(f"{wrong} looked strong")
    assert "Leviatán" in out
    assert changes


def test_the_accent_is_not_dropped():
    """The org is Leviatán. 'Leviatan' is not an acceptable rendering."""
    out, _ = repair_team_names("leviatan won", "leviatan won")
    assert "Leviatán" in out
