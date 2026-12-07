"""George, 25 Nov 2026: ranked and skins talk is not a card; the scene is."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import quotes  # noqa: E402
from enrich_cards import title_named_clip_note  # noqa: E402
from topic import NOT_A_CARD, not_a_card_subject, pub_game_or_cosmetics  # noqa: E402


def test_the_card_george_held_up_is_dropped():
    quote = ("Bro, you lowkey should be forced to have skins to be at this elo. Bro, that should "
             "lowkey be a fucking thing. So you have to spend a minimum 100 to be Radiant.")
    dropped, why = pub_game_or_cosmetics(quote, "forcing skins in Radiant", "demon1")
    assert dropped and "George" in why


def test_ranked_lobby_talk_is_dropped():
    for quote, lead in [
        ("Bro, that was like genuinely boring. Like there was no saving that game. Like nobody "
         "wanted to be in that server.", "a dead ranked lobby"),
        ("My teammates have no comms at all. Nobody says anything. It's every single game.",
         "his ranked teammates' comms"),
    ]:
        assert pub_game_or_cosmetics(quote, lead, "subroza")[0], lead


def test_the_scene_survives_even_when_ranked_comes_up():
    for quote, lead, speaker in [
        ("I feel like my goal is Champions for this roster. We got the MVP, we got the two "
         "superstar kids.", "Sentinels' goal for the 2027 roster", "zellsis"),
        ("Sentinels playing ranked together every night is why they look this good in scrims.",
         "Sentinels grinding ranked together", "tarik"),
        ("Riot needs to fix the servers at this event, it's embarrassing, chat.",
         "the servers at Kickoff", "zellsis"),
    ]:
        assert not pub_game_or_cosmetics(quote, lead, speaker)[0], lead


def test_a_quote_with_no_pub_or_skins_talk_is_not_this_rails_business():
    assert not pub_game_or_cosmetics("This map is terrible. I can't believe it came back.",
                                     "the map pool", "tarik")[0]


def test_the_model_labels_every_candidate_and_off_subjects_are_refused():
    props = quotes.CANDIDATE_SCHEMA["properties"]["candidates"]["items"]
    assert "subject" in props["required"]
    assert set(NOT_A_CARD) <= set(props["properties"]["subject"]["enum"])
    for s in NOT_A_CARD:
        assert not_a_card_subject(s) == s
    for s in ("event", "other_team", "own_team", "roster", "balance", ""):
        assert not_a_card_subject(s) == ""
    assert "pros talking about ranked or skins is just useless" in quotes.BASE_PROMPT


def _clip(**extra):
    card = {"sourceKind": "clip", "sourceHostUnverified": True, "voiceUnverified": True,
            "_streamer": "zikz", "_warnings": [
                "from a AloneVal clip — the stream date is unknown, so the credit line shows the clip's upload date",
                "original stream host unavailable — byline comes from a single watched speaker named in the "
                "curated clip title; verify the voice before publishing"]}
    card.update(extra)
    return card


def test_a_clip_titled_with_one_verified_person_ships_with_a_note():
    card = _clip()
    assert title_named_clip_note(card)
    assert card["voiceUnverified"] is False
    assert any("listen before posting" in w for w in card["_warnings"])
    assert not any("original stream host unavailable" in w for w in card["_warnings"])


def test_any_other_voice_doubt_keeps_the_hold():
    assert not title_named_clip_note(_clip(guestOn="gofns"))
    shared = _clip()
    shared["_warnings"].append("same words also appear in gofns's VOD; verify the speaker before attribution")
    assert not title_named_clip_note(shared)
    assert shared["voiceUnverified"] is True
    assert not title_named_clip_note(_clip(_streamer="somebody-not-on-the-roster"))
    assert not title_named_clip_note(_clip(sourceKind="vod"))
