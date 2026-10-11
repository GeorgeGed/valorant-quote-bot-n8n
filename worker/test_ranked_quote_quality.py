"""Ranked streams should yield rare durable takes, not lobby chatter.

The editor rejected most of the Sep 8 deck: TenZ, Shanks and s0m were playing
ranked, and lines about the current lobby/round/setup do not become card-worthy
because a model writes a broad lead-in. The quote itself must carry a durable
competitive, game-state, or genuinely generalizable equipment opinion.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import safety  # noqa: E402
import substance  # noqa: E402


def low_value(quote: str) -> bool:
    gate = getattr(safety, "is_low_value_ranked_play", None)
    assert gate is not None, "ranked-play quality gate is missing"
    return gate(quote)[0]


def test_user_rejected_loaded_into_the_game_quote():
    assert low_value("I think we lost them the minute we loaded into the game")


def test_user_approved_abyss_map_pool_quote():
    quote = (
        "This map is just as terrible. I can't believe they brought this map "
        "back into the pool. This is actually insane"
    )
    assert not low_value(quote)


@pytest.mark.parametrize("quote", [
    "Honestly I can barely see my crosshair. It's because I'm on 1440p. That's why my crosshairs are so small.",
    "You're purposely griefing me because you're petty right now. I hate when you get petty.",
    "I think we lost them the minute we loaded into the game.",
    "The capture card causes problems. The minute I unplug my capture card, everything works normally.",
    "You should never dash straight up without a smoke. Have I been on 270hz with the duplicated display?",
    "Bro, you guys are playing double ropes. If you break that dog, I just kill everyone for you guys.",
    "I'm going to start buying AWPs. I'm only going to pass by right now. My ultimate is ready.",
    "I don't even think he's ascendant. I genuinely think he's diamond.",
    "I should be killing these guys. I keep changing my crosshair. I don't like this.",
    "This is how you kill a Cypher defaulting on your B main every round.",
    "Why do we even have Fade on this map? How does he miss the eye?",
    "I feel like we should push. They were playing release, so we should get some space.",
    "For some strange reason, they're still doing the exact same setup.",
    "This team has good passion. I need a drop, give me the Judge.",
    "It's so weird playing on 1920. Can you align my monitor? I'm ready.",
    "We were cooked before agent select even finished.",
    "The vibes in this queue are terrible right now.",
    "Why are we running double duelist on this map?",
    "I'm buying an Operator this round. My ult is ready.",
    "They keep holding the same defense every round.",
    "We should hit A and then rotate.",
    "We lost in agent select.",
    "Cypher keeps defaulting B main in this game.",
    "Can you move the screen a little? I can't see.",
    "LOUD have momentum right now and they should push B.",
    "I think we lost them the minute we loaded into the game before VCT playoffs.",
    "Can you move my monitor before the VCT playoffs start?",
    "The vibes in this queue are terrible right now. VCT playoffs are next week.",
    "We lost this game because nobody would listen. Masters starts tomorrow.",
    "This lobby is cooked. Champions is next week.",
    "They are still playing badly in this match, but there is a roster announcement tomorrow.",
    "Can you move my screen? The VCT season starts next month.",
    "The vibes in this queue are terrible right now before VCT playoffs.",
    "Sentinels look strong. We lost this lobby because nobody listened.",
    "I don't think he's Ascendant. Matchmaking is broken.",
    "Teams should push B this round because their setup is weak.",
])
def test_delivered_lobby_round_and_setup_chatter_is_rejected(quote):
    assert low_value(quote)


@pytest.mark.parametrize("quote", [
    "This meta rewards Clove way too much and Riot have to nerf it.",
    "I think Phoenix is the most fun agent to play in every game.",
    "Why do people play Iso? I don't get it.",
    "Abyss should never have returned to the competitive map pool.",
    "The ranked system punishes support players because RR only rewards kills.",
    "Sentinels need to change this roster before the VCT playoffs.",
    "Our practice quality this split was genuinely terrible.",
    "I really want to play on 1920x1080. For competitive gaming it is so much better.",
    "A capture card adds too much latency for competitive VALORANT, so I would never use one.",
    "Players should never dry peek an Operator because it gives away the first duel.",
    "We should remove Abyss from the map pool before the next patch.",
    "They keep losing because their roster lacks a real IGL this season.",
    "They were terrible in this match because the roster has no IGL.",
    "I think he is Diamond in this ranked system because matchmaking is broken.",
    "We lost a 5v1 to qualify for Champs. At that point we did not deserve to go.",
    "NRG is better when the crowd is against them. We lost LOCK//IN because of the crowd.",
    "LOUD had great awareness. They've won the fight every time on the flank.",
    "Sentinels are the best team right now and they look unbeatable.",
    "Radiant lobbies right now are full of smurfs and it is killing the game.",
    "I'm never playing Icebox again. This map is terrible.",
    "Teams should push map control early every round because it limits defender rotations.",
    "You should never dry peek an Operator because they can always trade you.",
])
def test_durable_circuit_game_state_and_gear_takes_survive(quote):
    assert not low_value(quote)


def test_generic_i_think_we_is_not_a_durable_take_signal():
    assert low_value("I think we lost them the minute we loaded into the game")
    assert not low_value(
        "I think we lost confidence this season because the roster kept changing"
    )


def test_model_prompt_distinguishes_ranked_chatter_from_game_state():
    from quotes import BASE_PROMPT

    prompt = " ".join(BASE_PROMPT.lower().split())
    assert "lost them the minute we loaded into the game" in prompt
    assert "brought this map back into the pool" in prompt
    assert "ranked stream can correctly produce zero" in prompt
    assert "competitive circuit" in prompt


def test_vague_counter_strike_superiority_line_is_low_value():
    assert low_value(
        "This is why Counter Strike players are better bro. They don't need that shit."
    )


def test_competitive_esports_history_still_survives():
    quote = (
        "Back in CSGO, there used to be a rule. If you want to make a good team, "
        "you have to have one or two people who are overweight."
    )
    assert not low_value(quote)
    assert not substance.is_off_topic(
        quote,
        "an unwritten CSGO team-building rule",
    )[0]


def test_literal_cross_game_valorant_comparison_survives():
    off, _ = substance.is_off_topic(
        "Counter Strike players clear angles differently, but VALORANT utility changes the comparison.",
        "the difference between Counter Strike and VALORANT",
        streamer="s0mcs",
    )
    assert not off
