"""Who is the card about — and is that name a person at all?

Two failures the editor caught in one deck:

  * Cards about another PLAYER got two photos of the speaker, because
    about_team() only ever looked for teams. "zellsis is talking about keiko
    from NRG", "zellsis is talking about jawgemo".

  * The first fix then matched "Neon 🇦🇷's current balance in the meta" as a
    person and attached a flag to a VALORANT agent.

The obvious repair — exclude every agent name — is WRONG, and the editor said
so: "neon is also a player for leviatan - watch out". Neon plays for LEV and
skye plays for TS. Those are the only two collisions in the roster, and a
blanket ban would silently drop every genuine card about either of them.

So the name alone never decides. The lead-in does: balance, pick rate, meta,
abilities and roles describe a character; form, aim, entry fragging and a team
describe a person.
"""

from __future__ import annotations

import pytest

from enrich_cards import names_an_agent_not_a_player


@pytest.mark.parametrize("lead_in", [
    "Neon's current balance in the meta",
    "Neon's pick rate this split",
    "whether Neon is overpowered right now",
    "Neon as a duelist pick on Breeze",
])
def test_neon_the_agent_is_not_a_person(lead_in):
    assert names_an_agent_not_a_player("Neon", lead_in) is True


@pytest.mark.parametrize("lead_in", [
    "Neon's aim on Ascent this season",
    "Neon's form since joining LEV",
    "Neon's contract situation",
    "what Neon brings to Leviatan",
])
def test_neon_the_leviatan_player_is_a_person(lead_in):
    """The editor's correction: Neon plays for LEV.

    Excluding the name outright would drop every one of these.
    """
    assert names_an_agent_not_a_player("Neon", lead_in) is False


@pytest.mark.parametrize("lead_in,is_agent", [
    ("skye as a controller pick", True),
    ("skye's entry fragging for TS", False),
])
def test_skye_is_disambiguated_the_same_way(lead_in, is_agent):
    assert names_an_agent_not_a_player("skye", lead_in) is is_agent


@pytest.mark.parametrize("agent", ["Jett", "Sage", "Reyna", "Omen", "Cypher", "Gekko"])
def test_agents_with_no_player_of_that_name_are_always_agents(agent):
    """These are safe to exclude outright — no roster player shares them."""
    assert names_an_agent_not_a_player(agent, f"{agent}'s form this season") is True


@pytest.mark.parametrize("player", ["Oxy", "TenZ", "aspas", "Zellsis", "dgzin"])
def test_ordinary_player_handles_are_never_treated_as_agents(player):
    assert names_an_agent_not_a_player(player, f"{player}'s best fit") is False


def test_an_empty_lead_in_leaves_a_shared_name_as_a_person():
    """With no context, the roster is the better default.

    A missing lead-in should not silently reclassify a real player as a game
    character; the two-image rule still ships a photo either way.
    """
    assert names_an_agent_not_a_player("Neon", "") is False


# A NAME WHISPER MANGLED, RESOLVED BY THE TEAM THE CARD IS ABOUT.
#
# George, 27 September 2026, on "ardiis on Yampii being Vitality's best player":
# "he is talking about jamppi". Jamppi was in the roster the whole time; the
# caption spelled him with a Y, so the card named nobody real and the second
# photo was of the wrong man.
from enrich_cards import near_miss_on_team, _loose   # noqa: E402

ROSTER = {
    "teams": {
        "VIT": {"name": "Team Vitality", "aliases": ["Vitality"]},
        "PRX": {"name": "Paper Rex", "aliases": []},
    },
    "players": [
        {"handle": "Jamppi", "team": "VIT", "aliases": []},
        {"handle": "Derke", "team": "VIT", "aliases": []},
        {"handle": "Chronicle", "team": "VIT", "aliases": []},
        {"handle": "f0rsakeN", "team": "PRX", "aliases": []},
    ],
}


def test_a_mangled_name_is_read_as_the_player_on_that_team():
    assert near_miss_on_team("on Yampii being Vitality's best player",
                             "Team Vitality", ROSTER) == ("Jamppi", "Yampii")
    # the same sound, spelled the way a caption hears a Finnish J
    assert _loose("Yampii") == _loose("Jamppi")


def test_a_real_handle_is_left_alone():
    assert near_miss_on_team("on Derke being Vitality's best player",
                             "Team Vitality", ROSTER) == ("", "")


def test_no_repair_without_the_team_to_corroborate_it():
    # Yampii is only Jamppi when the card is about his team. On a Paper Rex
    # card the same token proves nothing, and guessing would be fabrication.
    assert near_miss_on_team("on Yampii being the best player",
                             "Paper Rex", ROSTER) == ("", "")
    assert near_miss_on_team("on Yampii being the best player", "", ROSTER) == ("", "")


def test_ordinary_words_in_a_lead_in_are_not_names():
    for lead_in in ("on Attack sides being stronger", "on Champions being wide open",
                    "on the Best map in the pool"):
        assert near_miss_on_team(lead_in, "Team Vitality", ROSTER) == ("", "")
