"""A verdict beats a lesson.

20 September 2026. Three Coach Mini cards — mid space on Summit, playing against double duelist,
running a Chamber Sage — got one verdict from George: "these quotes about the game meta aren't really
that interesting - it's better when the streamers talk about the meta overall, or if a gun is broken or
overpowered or bad, or an agent is bad, or useless, or if it's overpowered, or more generally about the
esports itself, how healthy it is, teams performing, expectations, etc".

Of "I don't think PRX can keep this roster next year if they can't make top 4 in Shanghai at this
moment", he said: "this quote is perfect for example".

The rule is not meta against everything else — the desk exists to carry meta takes. It is a verdict a
reader can argue with, against instruction in how to play the game.
"""

from __future__ import annotations

import pytest

from collect_batches import (
    COACHING_DETAIL_PENALTY,
    final_priority_multiplier,
    topic_multiplier,
)

REJECTED = [
    ("mid space on Summit",
     "You can't plant mid I think mid space is as fake as Pearl water I think it's almost as fake"),
    ("smart teams solving double duelist",
     "Very smart teams are starting to figure out how to play against double duelist and having "
     "higher success rates with better comps"),
    ("VCT teams on Chamber Sage",
     "Most teams even in VCT don't really know how to run a Chamber Sage They're not very good at it"),
]

WANTED = [
    ("PRX roster pressure next year",
     "I don't think PRX can keep this roster next year if they can't make top 4 in Shanghai at this moment"),
    ("Neon Phoenix pairing being overrated",
     "Neon Phoenix in my opinion is vastly over overrated because on a lot of the maps it doesn't reward you"),
    ("the Outlaw", "The Outlaw is genuinely broken right now, they have to nerf it"),
    ("Chamber after the patch", "Chamber is completely useless now, nobody should be picking him"),
    ("EMEA this season", "The region is dying and nobody wants to admit it"),
]


@pytest.mark.parametrize("lead_in,quote", REJECTED)
def test_coaching_detail_sinks(lead_in, quote):
    assert topic_multiplier(quote, lead_in) == COACHING_DETAIL_PENALTY


@pytest.mark.parametrize("lead_in,quote", WANTED)
def test_a_verdict_is_preferred(lead_in, quote):
    assert topic_multiplier(quote, lead_in) > 1.0


def test_the_perfect_quote_outranks_every_rejected_one():
    """The ordering is what actually decides the deck, so assert the ordering."""
    good_lead, good = WANTED[0]
    best_rejected = max(
        final_priority_multiplier("coachmini", quote, lead_in)
        for lead_in, quote in REJECTED)
    assert final_priority_multiplier("coachmini", good, good_lead) > best_rejected * 2


def test_a_circuit_bonus_does_not_rescue_a_coaching_take():
    """"VCT" in the text earns the pro-scene bonus; the lesson still has to sink."""
    lead_in, quote = REJECTED[2]
    assert "VCT" in quote
    assert final_priority_multiplier("coachmini", quote, lead_in) < 1.0


def test_a_map_pool_judgement_is_not_read_as_coaching():
    """The prompt's own approved example: a verdict on a map-pool decision."""
    quote = ("This map is just as terrible. I can't believe they brought this map back into the pool. "
             "This is actually insane.")
    assert topic_multiplier(quote, "the return of Abyss to the map pool") >= 1.0


def test_balance_wins_when_a_take_carries_both():
    """"Double duelist is broken" is a balance verdict that happens to name a comp."""
    quote = "Double duelist is just broken right now, Riot have to nerf the entry duelists"
    assert topic_multiplier(quote, "double duelist being too strong") > 1.0
