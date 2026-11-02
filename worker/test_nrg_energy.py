"""The transcriber writes NRG as "energy", and the word is ordinary English.

A card went out on 22 October quoting sliggytv as saying "Lots of energy
dropping Kiko" — two mistakes in six words: the org was rendered as a common
noun, and the player's name as someone who does not exist. These tests pin
both halves of the repair, and, just as importantly, pin the cases that must
be left alone: rewriting "their energy" would put a team name in a sentence
about a crowd.
"""

from editorial import repair_nrg, repair_player_names, repair_team_names

STREAM_MENTIONS_NRG = "NRG vs. T1 — VALORANT Champions Shanghai"


class TestStructural:
    """Positions where the ordinary noun cannot fit, so no evidence is needed."""

    def test_roster_verb_after(self):
        out, notes = repair_nrg("Lots of energy dropping keiko", "")
        assert out == "Lots of NRG dropping keiko"
        assert notes == ["energy → NRG"]

    def test_listed_beside_another_team(self):
        out, _ = repair_nrg("fundamentally sound like 100 Thieves and Energy", "")
        assert out.endswith("100 Thieves and NRG")

    def test_after_probably(self):
        out, _ = repair_nrg("100 Thieves are favourite. Still probably Energy", "")
        assert out.endswith("Still probably NRG")

    def test_opponent(self):
        out, _ = repair_nrg("You're playing against Energy", "")
        assert out == "You're playing against NRG"

    def test_and_energy_drink_is_not_the_org(self):
        out, notes = repair_nrg("a sponsor and energy drinks for the team", "")
        assert out == "a sponsor and energy drinks for the team"
        assert notes == []


class TestCorroborated:
    """Standing uses, only once the stream has demonstrably named NRG."""

    def test_sentence_initial(self):
        out, _ = repair_nrg("Energy will always go this way", STREAM_MENTIONS_NRG)
        assert out == "NRG will always go this way"

    def test_possessive(self):
        out, _ = repair_nrg("I think energy's comp slaughters it", STREAM_MENTIONS_NRG)
        assert out == "I think NRG's comp slaughters it"

    def test_without_corroboration_the_speakers_word_stands(self):
        out, notes = repair_nrg("Energy will always go this way", "")
        assert out == "Energy will always go this way"
        assert notes == []


class TestOrdinaryEnglishSurvives:
    """The noun lives after a determiner, possessive or quantifier."""

    def test_possessive_pronoun(self):
        out, _ = repair_nrg("Could you feel their energy?", STREAM_MENTIONS_NRG)
        assert out == "Could you feel their energy?"

    def test_compound_noun(self):
        out, _ = repair_nrg("convert crowd energy into performance", STREAM_MENTIONS_NRG)
        assert "crowd energy" in out

    def test_determiner(self):
        out, _ = repair_nrg("the energy in the building was unreal", STREAM_MENTIONS_NRG)
        assert out.startswith("the energy")

    def test_quantifier(self):
        out, _ = repair_nrg("He plays with so much energy", STREAM_MENTIONS_NRG)
        assert out.endswith("so much energy")

    def test_following_noun(self):
        out, _ = repair_nrg("thank you for the energy shift", STREAM_MENTIONS_NRG)
        assert "energy shift" in out


class TestTheCardThatStartedIt:
    def test_both_repairs_together(self):
        card = (
            "Lots of energy dropping Kiko, it makes sense I would say. "
            "I think Kiko played well."
        )
        body, player_notes = repair_player_names(card, "")
        body, team_notes = repair_team_names(body, "")
        assert "NRG dropping keiko" in body
        assert "I think keiko played well." in body
        assert "Kiko" not in body
        assert "kiko → keiko" in player_notes
        assert "energy → NRG" in team_notes

    def test_hiko_is_left_alone(self):
        """Hiko spelled correctly is a different person and is not touched."""
        out, notes = repair_player_names("Hiko was on that roster", "")
        assert out == "Hiko was on that roster"
        assert notes == []


class TestJohnIsFNS:
    """s0m called FNS "John" for an hour and the desk heard a stranger.

    George, 28 October 2026: "add the real names as aliases so john matches fns". FNS is Pujan
    Mehta, and Pujan is what the transcriber heard as John — so this is a mangling, not an alias,
    and it belongs with the other ordinary words that are also names.
    """

    VOD = "Why doesn't FNS want to stream? Isn't that the whole point of a stream team?"

    def test_john_becomes_fns_when_the_stream_said_fns(self):
        out, notes = repair_player_names(
            "But John also wants to take it like somewhat seriously.", self.VOD)
        assert out == "But FNS also wants to take it like somewhat seriously."
        assert "john → FNS (corroborated)" in notes

    def test_pujan_becomes_fns_too(self):
        out, _ = repair_player_names("Pujan is the one who won't stream", self.VOD)
        assert out.startswith("FNS is the one")

    def test_an_ordinary_john_is_left_alone(self):
        """One of the commonest names in the language: no corroboration, no repair."""
        text = "John said he'd be late to the lobby."
        out, notes = repair_player_names(text, "")
        assert out == text and notes == []

    def test_a_john_on_a_stream_that_never_says_fns_is_left_alone(self):
        text = "My mate John is coming over to watch the game."
        transcript = "we queued ranked all night and got bots every game"
        out, notes = repair_player_names(text, transcript)
        assert out == text and notes == []
