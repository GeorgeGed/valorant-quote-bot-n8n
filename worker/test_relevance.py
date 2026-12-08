"""Topical relevance and mood filters, from the editor's second review pass.

Every case is a card the editor accepted or rejected by name, with their words
in the docstring. These are not invented examples; they are the standard.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from substance import is_mood_without_example, is_off_topic  # noqa: E402

# "subroza is mostly irrelevent since we want him to focus on his takes on
# valorant and vct" — plus card 23, "irrelevent to valorant".
OFF_TOPIC = [
    pytest.param(
        "I'm starting a faceless YouTube account and I'm gonna make millions of dollars.",
        "plans to create a faceless YouTube channel",
        id="faceless-youtube",
    ),
    pytest.param(
        "How do you even make a company worth like hundreds of millions, chat? "
        "Can you guys give me ideas?",
        "seeking ideas for a million-dollar company",
        id="company-ideas",
    ),
    pytest.param(
        "I can't get the love of my life back with 100K a month.",
        "money not buying love",
        id="love-and-money",
    ),
    pytest.param(
        "I stopped jimming, and jimming made me so tired and I was able to get "
        "better quality sleep because of it. So it's actually just my fault.",
        "why his sleep quality has declined recently",
        id="gym-and-sleep",
    ),
]

ON_TOPIC = [
    pytest.param(
        "Too many mistakes that they're making individually, which is overheating.",
        "what Paper Rex is struggling with",
        id="team-analysis",
    ),
    pytest.param(
        "There's got to be a level to personal responsibility, right? It's the "
        "same thing as eating fast food and complaining that you're obese.",
        "gambling and personal responsibility",
        id="gambling-editor-kept-this",
    ),
    pytest.param(
        "I think balance as a gamer is pretty difficult to do. It takes a lot "
        "of discipline.",
        "maintaining balance as a professional gamer",
        id="gamer-life-editor-kept-this",
    ),
    pytest.param(
        "Back in CSGO, there used to be a rule. If you want to make a good team, "
        "you have to have like one or two people who are overweight.",
        "an unwritten CSGO team-building rule",
        id="csgo-team-building",
    ),
    pytest.param(
        "I have more six-year-olds that watch than under 18 year olds",
        "his audience demographics justifying Kick deal",
        id="streamer-business",
    ),
]


def test_fifa_rank_talk_is_not_valorant_content():
    quote = (
        "The problem with FIFA is every time you play, I get to a certain rank "
        "where I just keep playing semi-pros and pros. You get to a point where "
        "it's no longer fun."
    )
    off, why = is_off_topic(quote, "the challenges of playing FIFA", streamer="ardiis")
    assert off
    assert "explicitly about FIFA" in why


def test_cross_game_comparison_that_names_valorant_survives():
    quote = "FIFA ranked is punishing, but VALORANT ranked is still much harder."
    off, why = is_off_topic(quote, "FIFA compared with VALORANT", streamer="ardiis")
    assert not off, why


@pytest.mark.parametrize("quote,lead_in", [
    ("The problem with FIFA is this controller feels inconsistent.",
     "ardiis on FIFA controller problems"),
    ("Apex controller aim assist is much stronger at close range.",
     "a take on Apex controller settings"),
    ("Minecraft agents can automate the whole build for you.",
     "a discussion of Minecraft agents"),
    ("The FIFA champ says this controller is inconsistent.",
     "a FIFA champion on controllers"),
    ("I reached Masters in Apex using a controller.",
     "an Apex ranked achievement"),
])
def test_generic_cross_game_terms_do_not_rescue_unrelated_games(quote, lead_in):
    off, why = is_off_topic(quote, lead_in)
    assert off, (quote, why)
    assert "explicitly about" in why


def test_lol_laughter_does_not_become_league_of_legends_for_tenz():
    off, why = is_off_topic(
        "Lol, this is the coolest shelf in my new house.",
        "TenZ on unpacking memorabilia after moving home",
        streamer="tenz",
    )
    assert not off, why


@pytest.mark.parametrize("quote,lead_in", OFF_TOPIC)
def test_off_topic_quotes_are_dropped(quote, lead_in):
    """A VALORANT account does not post takes about YouTube monetisation."""
    off, why = is_off_topic(quote, lead_in)
    assert off, f"should have been dropped: {lead_in}"
    assert "VALORANT" in why


@pytest.mark.parametrize("quote,lead_in", ON_TOPIC)
def test_scene_quotes_survive(quote, lead_in):
    """The filter must not cost cards the editor explicitly kept.

    Gambling and gamer-balance were both marked good in review, so a filter
    that cut them for not naming a team would be worse than no filter.
    """
    off, why = is_off_topic(quote, lead_in)
    assert not off, f"wrongly dropped ({why}): {lead_in}"


# "this has no info, what is the example? we aren't describing anything here"
MOOD_ONLY = [
    pytest.param(
        "This is why I'm washed up as fuck. Right here. These kids are way ahead of me.",
        "missing a tactical call",
        id="washed-up-no-example",
    ),
    pytest.param(
        "The game left me a long time ago. I don't know why I came back.",
        "his return to competitive VALORANT",
        id="game-left-me-no-referent",
    ),
]

HAS_EVIDENCE = [
    pytest.param(
        "I bang John 2nd, bang John zekken Neri on my team and everyone expects "
        "me to go plus 30.",
        "unrealistic expectations for his individual performance",
        id="names-teammates-and-a-number",
    ),
    pytest.param(
        "I've never hate watched Boaster. In my whole life, that's the one guy "
        "I've never hate watched.",
        "never hate watching Boaster",
        id="names-a-player",
    ),
    pytest.param(
        "I still think LEV is the best team in the world.",
        "his early pick to win Champions",
        id="names-a-team",
    ),
    pytest.param(
        "I think balance as a gamer is pretty difficult to do. It takes a lot "
        "of discipline to have good balance in your life.",
        "maintaining balance as a professional gamer",
        id="general-claim-not-self-assessment",
    ),
]


@pytest.mark.parametrize("quote,lead_in", MOOD_ONLY)
def test_moods_without_an_example_are_dropped(quote, lead_in):
    """A self-assessment with nothing to look at is a mood, not a take."""
    mood, why = is_mood_without_example(quote, lead_in)
    assert mood, f"should have been dropped: {quote[:50]}"
    assert "no example" in why


@pytest.mark.parametrize("quote,lead_in", HAS_EVIDENCE)
def test_self_quotes_with_evidence_survive(quote, lead_in):
    """Naming someone, or giving a number, is enough to earn the card."""
    mood, why = is_mood_without_example(quote, lead_in)
    assert not mood, f"wrongly dropped ({why}): {quote[:50]}"


# 22 September deck, card 18: "why was this a quote? useless info". It passed because "China" is on the
# topic list as a VCT region.
def test_a_country_name_alone_does_not_make_a_tangent_about_valorant():
    off, why = is_off_topic(
        "I think my credit score is actually much more important as a UK citizen. I'm trying to buy a house "
        "here. People be talking about social credit scores as if it's a big thing in China, when actually "
        "my financial credit score is a fucking nightmare",
        "UK credit scores versus China stereotype",
        streamer="sideshow",
    )
    assert off, why


@pytest.mark.parametrize("quote,lead_in", [
    ("I think america's have strength with the Phantom phoenix and Harbor", "Americas' regional strengths"),
    ("There is literally a new best team in the world every two weeks", "how unstable the top tier is"),
    ("Coaches don't need to be high level, no.", "whether coaches need high rank"),
])
def test_a_region_with_an_agent_or_any_everyday_scene_word_still_counts(quote, lead_in):
    off, why = is_off_topic(quote, lead_in)
    assert not off, (quote, why)


@pytest.mark.parametrize("quote,lead_in", [
    ("China is the best region in the world right now and it isn't close.", "on China's strength"),
    ("They won because they played the map better than anyone.", "on the final"),
    ("This team is going to win the whole thing.", "a prediction"),
])
def test_two_everyday_scene_words_or_a_clear_one_still_count(quote, lead_in):
    off, why = is_off_topic(quote, lead_in)
    assert not off, (quote, why)


# 22 September deck: trent on Dota, which never names the game. "this shouldve been blocked yes".
@pytest.mark.parametrize("quote,lead_in", [
    ("If those heroes hadn't been meta he would have been even more broken", "Techies surviving the TI meta"),
    ("Invoker is the hardest hero pool pick in the game", "on Invoker"),
    ("You have to control the creeps before you think about baron", "laning fundamentals"),
])
def test_another_games_vocabulary_is_blocked_even_unnamed(quote, lead_in):
    off, why = is_off_topic(quote, lead_in, streamer="trent")
    assert off, (quote, why)


def test_valorant_talk_that_sounds_heroic_still_counts():
    off, why = is_off_topic("He was the hero of that round, the clutch won them the map", "the final round")
    assert not off, why


def test_another_sport_is_as_off_topic_as_another_game():
    """ardiis on a footballer — "If he didn't have his height He might be one of the
    worst football players" — shipped on George's deck of 28 September 2026 because
    "players" is a scene word."""
    off, why = is_off_topic(
        "If he didn't have his height He might be one of the worst football players",
        "Quansah's level", streamer="ardiis")
    assert off is True
    assert "football" in why


def test_a_sport_comparison_that_anchors_to_valorant_still_passes():
    off, _ = is_off_topic(
        "Boaster plays like a footballer with his hands, it's why VALORANT suits him",
        "his style", streamer="ardiis")
    assert off is False


# 8 December 2026: George asked why one watch-party host had 47 of the deck's 61 cards. That week 316 takes were
# dropped as "not about VALORANT", 223 of them naming an agent, map, gun, player or team: the topic list is
# everyday scene words, and a take that only NAMES things has none of them. Real drops from that week's batches.
@pytest.mark.parametrize("quote,lead_in,streamer", [
    ("I just don't understand. How we got Robin, Kostya, and Fnatic. They suck now.",
     "on Fnatic falling off", "lftoxy_val"),
    ("No, bro. No, Timotino's S tier, bro. Like, I. Like, Timotino. I'd take Timotino over Alch right now.",
     "on Timotino versus Alch", "canezerraa"),
    ("People were talking about that in my chat yesterday. I don't care exactly how they nerf it, but they "
     "need to. Well, no, I do care to some degree actually.",
     "on Riot needing to nerf hush pull", "sideshow"),
    ("Make it 2 700, buff it to shit ton. People are just going to be slamming people with it all day. Yeah, "
     "I don't think you would use it over a guardian still.",
     "on how Riot could overtune Warden", "n4rrate"),
    ("I think Envy will be really happy about that. Considering that they played very badly. Are we going to "
     "get another comeback from Envy?",
     "on Envy playing badly despite comeback", "sideshow"),
    # The Warden was in no gun list, so eight of the week's takes about it were still dropped.
    ("I will say. I don't think they should touch the warden anymore. Because I feel like the warden is going to "
     "reach a point. If they buff it again. That it's going to be a problem.",
     "on Riot leaving Warden alone", "zikzlol"),
])
def test_a_take_that_names_a_team_player_agent_or_gun_is_about_valorant(quote, lead_in, streamer):
    off, why = is_off_topic(quote, lead_in, streamer=streamer)
    assert not off, (quote, why)


# The guards on that rule: a team name written as an everyday word, a contraction that spells a map, and player
# handles that are everyday words or quantities. The roster has players called Let and 10K, and "Let's be honest"
# fired the player rule in 286 of 5,407 random stretches of the week's chat. The 10k line is Zikz's, from that week.
@pytest.mark.parametrize("quote,lead_in", [
    ("I haven't slept properly in weeks and honestly my whole routine is cooked.", "his sleep schedule"),
    ("I envy people who can just switch off after work, I really do.", "switching off after work"),
    ("Let's be honest, this year I spent way too much money on takeout. Home cooking is so much cheaper anyway.",
     "on spending too much on takeout"),
    ("How are we supposed to get 10k steps? 10k steps? Are you kidding me?", "on hitting 10k steps a day"),
])
def test_everyday_words_that_spell_a_map_or_a_team_do_not_count(quote, lead_in):
    off, why = is_off_topic(quote, lead_in)
    assert off, (quote, why)
