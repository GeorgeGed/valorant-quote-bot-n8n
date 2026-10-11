"""Ranking cards by how checkable they are.

Shelf life alone got this wrong in a way that mattered. The card the editor
called "good, perfect quote" — dgzin vs aspas, three comparisons you could
look up — is tagged "weeks" rather than "evergreen", so a 1.2 multiplier put
it BELOW a card that reads "G2 has never not made. It to a stage finals", and
a per-speaker cap then dropped it entirely.
"""

from __future__ import annotations

import pytest

from collect_batches import (
    collection_score,
    editor_approved,
    evidence_multiplier,
    final_priority_multiplier,
    names_someone,
)

DGZIN = ("dgzin, actually on paper, is looking better. He's played less matches "
         "than aspas throughout this year. Has had more first kills versus aspas. "
         "And even averages more kills per map than aspas so far.")
PRX = ("Too many mistakes that they're making individually. Like, if I had to "
       "pinpoint one thing, it's the same thing that's held them back this whole "
       "time, which is overheating.")
BROKEN_G2 = "G2 has never not made. It to a stage finals. They are the Kings of America."
MOOD = ("This is why I'm washed up as fuck. Right here. These kids are way "
        "ahead of me.")


# --------------------------------------------------------------- named subject

def test_lowercase_handles_count_as_naming_someone():
    """The first attempt pattern-matched handle SHAPES and missed both names
    in the editor's favourite card, while matching 'It' in a broken one."""
    assert names_someone(DGZIN), "dgzin and aspas were not recognised"


def test_team_codes_count():
    assert names_someone(BROKEN_G2)


def test_a_quote_naming_nobody_gets_no_bonus():
    assert not names_someone(MOOD)
    assert evidence_multiplier(MOOD) == 1.0


def test_common_words_are_not_mistaken_for_names():
    """Roster handles that are ordinary words must not fire on ordinary use."""
    assert not names_someone("we need to turn over a new leaf this split")


# ----------------------------------------------------------- the editor's word

@pytest.mark.parametrize("text", [DGZIN, PRX])
def test_editor_approved_cards_are_recognised(text):
    assert editor_approved(text)


def test_editor_verdict_outranks_the_models_confidence():
    """The model scored the dgzin card 0.833 — below average — while the
    editor called it perfect. His verdict has to win."""
    assert evidence_multiplier(DGZIN) > evidence_multiplier(BROKEN_G2)


def test_an_ordinary_card_is_not_treated_as_approved():
    assert not editor_approved(BROKEN_G2)
    assert not editor_approved(MOOD)


# ------------------------------------------------------------------ ordering

def test_the_perfect_quote_outranks_the_broken_one():
    """The whole point: this ordering is what the cap acts on."""
    assert evidence_multiplier(DGZIN) > evidence_multiplier(BROKEN_G2)


def test_a_comparison_counts_even_without_a_digit():
    """'more first kills than aspas' is a number stated in words."""
    plain = "They played better than the other team in that series."
    assert evidence_multiplier(plain) > 1.0


def test_bonuses_stay_modest():
    """These reorder accepted cards; they must not overwhelm the ranking.

    A card the editor blessed may lead, but nothing should score so far ahead
    that shelf life and the model's rank stop mattering at all.
    """
    assert evidence_multiplier(DGZIN) < 2.0
    assert evidence_multiplier(MOOD) == 1.0


def test_model_written_lead_in_cannot_invent_a_vct_priority_signal():
    plain = {
        "verbatimQuote": "I feel good about tomorrow and want to keep improving",
        "leadIn": "his mood",
        "_rank": 1.0,
    }
    embellished = dict(plain, leadIn="the VCT format and pro scene")

    assert collection_score(embellished, 1.0, "tenz") == collection_score(
        plain, 1.0, "tenz"
    )


def test_collection_score_is_preference_neutral_before_final_ordering():
    quote = {"verbatimQuote": "I think Asuna is better than most duelists", "_rank": 1.0}
    assert collection_score(quote, 1.0, "gofns") == collection_score(
        quote, 1.0, "tenz"
    )


def test_direct_vct_analysis_outranks_generic_fns_but_fns_vct_is_highest():
    generic = "I think Asuna is better than most duelists"
    vct = "VCT Masters playoffs should use this map pool"
    generic_fns = final_priority_multiplier("gofns", generic)
    direct_vct = final_priority_multiplier("tenz", vct)
    fns_vct = final_priority_multiplier("gofns", vct)

    assert generic_fns < direct_vct < fns_vct
