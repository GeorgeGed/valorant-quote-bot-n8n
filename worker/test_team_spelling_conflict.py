"""One card, one team, two spellings.

George, 30 October 2026, on a published Shanks card whose lead-in read "Paper Rex
roster changes" and whose quote underneath said "Pooper Rex" twice. Every guard
that could have caught it either did not know that spelling (the two mangling
tables) or raised a note nothing reads (unknown_capitalised_names). The proof was
already inside the card: the same model wrote the team's name correctly one line
above.

These tests pin the comparison, and — just as importantly — pin that it tags
rather than repairs. "Pooper" is one word of a two-word name, so substituting it
would publish "Paper Rex Rex"; and "Pooper Rex" is a live derisive nickname, so a
speaker may one day mean it.
"""

import json
import pathlib

import pytest

from enrich_cards import team_compare_forms, team_spelling_conflicts
from image_roster import load_merged

BATCHES = pathlib.Path.home() / "vqd-data" / "batches"


@pytest.fixture(scope="module")
def roster():
    merged, _stars = load_merged()
    return merged


SHANKS_BODY = (
    "The only changes I'm really curious to see are Pooper Rex. "
    "I wonder what Pooper Rex are gonna do. "
    "And Vizel, well I've seen that Divide is looking for a team. "
    "PatMen, PatMen is so fucking good. "
    "I swear that guy is so good at Valorant. "
    "Every time I watch him, he's actually insane."
)


class TestTheCardThatStartedIt:
    def test_pooper_rex_is_tagged_against_the_lead_in(self, roster):
        hits = team_spelling_conflicts("Paper Rex roster changes", SHANKS_BODY, roster)
        assert ("Pooper", "Paper Rex") in hits

    def test_the_quote_is_not_rewritten(self, roster):
        """The check returns findings. It is handed the body and never edits it."""
        before = SHANKS_BODY
        team_spelling_conflicts("Paper Rex roster changes", SHANKS_BODY, roster)
        assert SHANKS_BODY == before

    def test_the_half_the_transcriber_got_right_is_not_a_conflict(self, roster):
        """'Rex' is spelled correctly inside 'Pooper Rex' and must not be tagged."""
        hits = team_spelling_conflicts("Paper Rex roster changes", SHANKS_BODY, roster)
        assert not any(stray == "Rex" for stray, _team in hits)

    def test_nothing_fires_when_the_lead_in_names_no_team(self, roster):
        """Without the lead-in's corroboration this is a bare guess, which is
        exactly what near_miss_on_team refuses to make."""
        assert team_spelling_conflicts("roster changes", SHANKS_BODY, roster) == []


class TestTheBackstopWhenTheLeadInNamesNoTeam:
    """The conflict check needs the lead-in to name the team. The suspect table
    is what is left when it does not."""

    def test_pooper_rex_is_flagged(self):
        from editorial import detect_name_manglings

        notes = detect_name_manglings(SHANKS_BODY)
        assert any("Pooper Rex" in note and "Paper Rex" in note for note in notes)

    def test_it_is_a_flag_and_not_a_repair(self):
        """A derisive nickname a speaker may have meant. Rewriting it to PRX
        would put a word in his mouth and still pass the verbatim guard."""
        from editorial import repair_team_names

        out, corrections = repair_team_names(SHANKS_BODY, "")
        assert out == SHANKS_BODY
        assert corrections == []


class TestTheArchiveHits:
    """The three the measurement found. All three are genuine manglings."""

    def test_nongsham(self, roster):
        hits = team_spelling_conflicts(
            "Nongshim's current form vs their Santiago win",
            "I think this version of Nongsham is better than what you saw "
            "earlier this year when we want Santiago.",
            roster,
        )
        assert any(stray == "Nongsham" for stray, _ in hits)

    def test_the_transcriber_disagreeing_with_itself_in_one_quote(self, roster):
        """This card spells it correctly two sentences before it spells it wrong."""
        hits = team_spelling_conflicts(
            "Nongshim's map veto strategy",
            "I think Nongshim's bands make a lot of sense, but ultimately for GE, "
            "I think they feel very good about the rest of this veto. "
            "Sunset, that's Nongshams pick here.",
            roster,
        )
        assert any(stray == "Nongshams" for stray, _ in hits)

    def test_a_team_name_fused_to_the_next_word(self, roster):
        hits = team_spelling_conflicts(
            "predicting Loud to make Champions",
            "I was the only one who said I thought Loudwood would win out and "
            "go to Champs. Of the four of us?",
            roster,
        )
        assert any(stray == "Loudwood" for stray, _ in hits)


class TestItDoesNotFireOnOrdinaryCards:
    def test_a_correctly_spelled_team_is_not_a_conflict(self, roster):
        assert team_spelling_conflicts(
            "Paper Rex roster changes",
            "I wonder what Paper Rex are gonna do this year.",
            roster,
        ) == []

    def test_a_generic_word_of_a_team_name_is_not_compared(self, roster):
        """'Gaming' and 'Esports' near-miss half the roster, so they are not
        forms worth comparing a stray against."""
        forms = team_compare_forms(roster)
        for spellings in forms.values():
            assert "Gaming" not in spellings
            assert "Esports" not in spellings

    @pytest.mark.parametrize("lead_in,body", [
        ("G2's roster move", "I think G2 are going to be really strong next year."),
        ("Sentinels after the reshuffle", "Sentinels have the best crowd in NA."),
        ("MIBR's form", "MIBR played well on Ascent but the comp is weird."),
    ])
    def test_clean_cards_stay_clean(self, roster, lead_in, body):
        assert team_spelling_conflicts(lead_in, body, roster) == []


@pytest.mark.skipif(not BATCHES.is_dir(), reason="the batch archive is not on this machine")
def test_the_measured_false_positive_floor(roster):
    """The whole archive, re-measured.

    The check is only worth having because it is quiet: on 30 October 2026 it
    tagged three of the 490 distinct cards the desk has ever built, and all three
    were real. If a roster or threshold change makes this noisy, this fails before
    a deck does.
    """
    seen, tagged = set(), []
    for path in sorted(BATCHES.glob("*.json")):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        rows = data if isinstance(data, list) else data.get("cards") or data.get("quotes") or []
        if isinstance(rows, dict):
            rows = list(rows.values())
        for entry in rows:
            if not isinstance(entry, dict):
                continue
            lead = entry.get("leadIn") or ""
            body = entry.get("verbatimQuote") or entry.get("quote") or ""
            if not body or (lead, body) in seen:
                continue
            seen.add((lead, body))
            if team_spelling_conflicts(lead, body, roster):
                tagged.append((lead[:40], body[:60]))
    assert len(tagged) <= 5, f"got noisy — {len(tagged)} of {len(seen)} tagged: {tagged[:8]}"
