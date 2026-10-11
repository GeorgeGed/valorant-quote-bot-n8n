"""TenZ's life is content; everyone else's is noise.

    "if tenz is showing something cool its still applicable, he's a big former
     valorant pro - so anything tenz lifestyle related is useful"

His "FINALLY BACK HOME!!! *LIFE UPDATES*" stream produced ZERO cards. The
transcript is 10,637 words and "valorant" appears once — a house tour, a
trophy shelf, a story about moving. The topicality gate rejected all of it,
which was the gate working exactly as written and the rule being wrong.

The exemption is deliberately narrow. It is not "big streamer"; it is "the
audience follows this person, not only his opinions on the meta". Applied
broadly it would turn a VALORANT quote account into a lifestyle feed, which is
the failure the topicality gate exists to prevent.

Two places had to change, and only fixing one would have looked fine while
producing nothing:

  * the GATE, or lifestyle quotes are rejected after the model finds them
  * the PROMPT, or the model never proposes them in the first place

Widening what ships also widened what must be blocked. A "life updates" stream
is where family and illness come up, and family_faith_health matched "my
mother" but not "my mom", "my sister", or "my grandma". Those quotes were only
being caught by the topicality filter — luck, not a rule — and that luck has
now been removed.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import editorial as ed  # noqa: E402
from substance import LIFESTYLE_STREAMERS, is_off_topic  # noqa: E402

# Real lines from TenZ's 2 Sep stream.
SHELF = ("I guess this is my streaming awards, competitive gamer 2023. "
         "Look at that. Some cool stuff on the shelf.")
HOUSE = "I finally moved into the new house and the setup took three weeks."
CAR = "The car was way more expensive than I thought but honestly worth it."


@pytest.mark.parametrize("quote,lead_in", [
    (SHELF, "on his trophy shelf"),
    (HOUSE, "on moving into the new house"),
    (CAR, "on the car he just bought"),
])
def test_tenz_lifestyle_content_passes(quote, lead_in):
    """THE regression: his house-tour stream returned nothing."""
    off, why = is_off_topic(quote, lead_in, streamer="tenz")
    assert not off, f"rejected TenZ lifestyle content: {why}"


def test_the_same_quote_from_another_streamer_is_still_off_topic():
    """The exemption is per-person, not a general relaxation."""
    off, why = is_off_topic(CAR, "on his new car", streamer="ardiis")
    assert off
    assert "VALORANT" in why


def test_an_unknown_streamer_gets_the_strict_rule():
    off, _ = is_off_topic(CAR, "on his new car", streamer="")
    assert off


def test_valorant_content_still_passes_for_everyone():
    """The exemption must not be load-bearing for normal cards."""
    quote = "I think LEV are clear favourites to win the whole tournament."
    for who in ("tenz", "ardiis", "", "someone-new"):
        off, why = is_off_topic(quote, "on who wins Champions", streamer=who)
        assert not off, f"{who}: {why}"


def test_the_exemption_list_stays_small():
    """One name today. A long list here is the account losing its subject."""
    assert len(LIFESTYLE_STREAMERS) <= 3
    assert "tenz" in LIFESTYLE_STREAMERS


def test_genuinely_unrelated_talk_is_still_dropped_for_tenz():
    """Not a blank cheque — it must still be ABOUT something."""
    off, why = is_off_topic(
        "The tariffs are going to wreck the economy next year, I think.",
        "on the economy", streamer="tenz")
    assert off
    assert "lifestyle" in why


# ------------------------------------------------- the blocks that widened


@pytest.mark.parametrize("quote", [
    "My mom has been really sick this year and it has been hard.",
    "My sister came to visit the new house last weekend.",
    "My girlfriend picked the colour scheme for the whole room.",
    "I was in the hospital for a few days last month.",
    "My grandma still lives back home and I miss her.",
])
def test_family_and_health_are_blocked_even_on_a_lifestyle_stream(quote):
    """A life-updates stream is exactly where these come up."""
    assert "family_faith_health" in ed.scan_hard_blocks(quote)


def test_mental_health_is_still_blocked():
    assert "mental_health" in ed.scan_hard_blocks(
        "I have been in therapy all year and it helped a lot.")


@pytest.mark.parametrize("quote", [
    SHELF,
    HOUSE,
    CAR,
    "I'm playing Phantom only today, by the way, no vandal at all.",
    "This character was actually so broken during its peak.",
])
def test_the_widened_block_does_not_eat_real_content(quote):
    """Widening a block is how you quietly lose the material you wanted."""
    assert ed.scan_hard_blocks(quote) == []


def test_a_lifestyle_card_composes_and_is_postable():
    """End to end: the gate lets it through AND the composer ships it."""
    card = ed.compose_card(
        speaker="tenz",
        lead_in="on his trophy shelf",
        quote=SHELF,
        speaker_confident=True,
    )
    assert card.postable
    assert card.text.startswith("🎙️ TenZ 🇨🇦 on ")


def test_a_family_card_never_composes_even_for_tenz():
    card = ed.compose_card(
        speaker="tenz",
        lead_in="on his year",
        quote="My mom has been really sick this year and it was hard.",
        speaker_confident=True,
    )
    assert not card.postable
    assert "family_faith_health" in card.blocks
