"""Corroboration cannot require the spelling the transcriber never produces.

The editor said "leviatan not leviathan". A repair table was added, and it
still did not fire: mixwell's Spanish watchparty produced three cards reading
"Leviathan", and the correction was a hand-fix for the second time.

The reason was circular. "leviathan" is ordinary English (the sea monster), so
it is only repaired when the surrounding transcript corroborates the team —
and the corroboration check searched for "Leviatán", the correct spelling. The
whole reason the repair is needed is that the transcriber NEVER writes that
spelling. mixwell's transcript: "leviathan" 11 times, "leviatán" 0.

Two forms of evidence now count:
  * an unambiguous mangling ("leviotan", "leviot") — cannot be anything else
  * repetition of the ambiguous form itself, in bulk

Nobody says "leviathan" eleven times on a VCT watchparty about the sea
monster. One or two mentions stay ambiguous; a run of them is a subject.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from editorial import _REPEAT_IS_EVIDENCE, repair_team_names  # noqa: E402


def test_the_real_mixwell_lead_in_is_repaired():
    """The published card said Leviathan. It should have said Leviatán."""
    transcript = " ".join(["blah leviathan jugando mal"] * 6)
    out, corrections = repair_team_names(
        "Leviathan's individual performance level", transcript)
    assert "Leviatán" in out
    assert corrections


def test_an_unambiguous_variant_corroborates():
    """'leviotan' cannot be the sea monster, so it proves the subject."""
    out, _ = repair_team_names(
        "the Leviathan is not playing well",
        "y el leviotan gasta un lobo aqui")
    assert "Leviatán" in out


def test_the_correct_spelling_still_corroborates():
    out, _ = repair_team_names("Leviathan won the map", "Leviatán played well")
    assert "Leviatán" in out


def test_a_single_mention_is_not_enough():
    """One use of an ordinary English word is not evidence of anything."""
    out, corrections = repair_team_names("the leviathan in the ocean", "")
    assert out == "the leviathan in the ocean"
    assert not corrections


def test_the_sea_monster_survives_a_long_unrelated_transcript():
    out, corrections = repair_team_names(
        "the leviathan in the ocean is huge",
        "a documentary about whales and the deep sea and marine biology")
    assert "Leviatán" not in out
    assert not corrections


def test_hobbes_survives():
    """'Leviathan is a great book' must not become an esports org."""
    out, _ = repair_team_names(
        "leviathan is a great book",
        "hobbes wrote leviathan, a book about the state")
    assert "Leviatán" not in out


def test_the_repeat_threshold_is_a_run_not_a_couple():
    """Two mentions ambiguous, many mentions a subject."""
    two = "leviathan something leviathan"
    many = " ".join(["leviathan"] * _REPEAT_IS_EVIDENCE)

    out_two, _ = repair_team_names("the Leviathan lost", two)
    assert "Leviatán" not in out_two

    out_many, _ = repair_team_names("the Leviathan lost", many)
    assert "Leviatán" in out_many


def test_the_ambiguous_form_alone_is_not_self_evidence():
    """A lead-in must not corroborate itself — that would be vacuous."""
    out, corrections = repair_team_names("Leviathan played badly", "")
    assert out == "Leviathan played badly"
    assert not corrections


def test_no_markdown_file_in_the_repo_says_leviathan_as_the_org():
    """The editor corrected this twice. It stays corrected.

    Lines that DISCUSS the misspelling are the documentation of this very
    rule, so a line naming both spellings is the rule being explained, not
    broken.
    """
    import re

    repo = Path(__file__).parent.parent
    offenders = []
    for md in list(repo.glob("knowledge/**/*.md")) + list(repo.glob("*.md")):
        for line in md.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not re.search(r"\bleviathan\b", line, re.I):
                continue
            discussing = ("Leviatán" in line
                          or "sea monster" in line.lower()
                          or "wrong" in line.lower())
            if not discussing:
                offenders.append(f"{md.name}: {line.strip()[:70]}")
    assert not offenders, "\n".join(offenders)
