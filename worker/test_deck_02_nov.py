"""The defects George found on the deck of 2 November 2026.

Forty cards reached him. Seventeen of the fifty-five in the batch could not be
posted at all and none of them said so; one published a German city carrying a
Taiwanese player's nationality inside a verbatim quote; and forty-three roster
notes were spread across the deck, a quarter of them grammar.

Each class names the card on that deck that proves the defect.
"""

import pytest

import context_repair
from context_repair import repair_card
from test_context_repair import words_from
from editorial import (
    CLOSED_CLASS_WORDS,
    GAMING_ACRONYMS,
    TWEET_LENGTH_LIMIT,
    annotate_identified_players,
    annotate_players_with_flags,
    compose_card,
    roster_name_forms,
    unknown_capitalised_names,
    validated_identifications,
    weighted_tweet_length,
)


# Card 3, under Sliggy's byline, on the loss that taught him most. The only
# card on the deck with no notes at all.
CARD_3_RAW = (
    "Probably the qualifier for Berlin. I definitely could have had a better "
    "timeout there. Not that I called the timeout, the players called the timeout."
)


class TestAFlagTheDeterministicRailHadAlreadyRefused:
    """BerLIN is a hand-verified Taiwanese player. Berlin is where Masters was.

    annotate_players_with_flags gates every handle that is also ordinary English
    and refuses this one correctly. validated_identifications had no such gate,
    so the model rail published what the deterministic rail had declined, and
    because the spoken form and the handle agree once case is folded, not even
    the "confirm the person" note fired.
    """

    def test_the_deterministic_rail_never_flagged_it(self):
        out, _, flagged = annotate_players_with_flags(CARD_3_RAW)
        assert out == CARD_3_RAW
        assert not flagged

    def test_the_model_rail_no_longer_overrules_it(self):
        accepted, notes = validated_identifications(
            [{"spoken": "Berlin", "handle": "BerLIN"}], CARD_3_RAW)
        assert accepted == []
        assert any("uses it as a place" in note for note in notes)

    def test_the_quote_ships_without_the_flag(self):
        accepted, _ = validated_identifications(
            [{"spoken": "Berlin", "handle": "BerLIN"}], CARD_3_RAW)
        out, _ = annotate_identified_players(CARD_3_RAW, accepted)
        assert "🇹🇼" not in out

    def test_the_refusal_is_a_note_and_not_a_silence(self):
        """George has to be able to see the desk overruling the model."""
        _, notes = validated_identifications(
            [{"spoken": "Berlin", "handle": "BerLIN"}], CARD_3_RAW)
        assert notes and "BerLIN" in notes[0] and "by hand" in notes[0]

    def test_the_case_the_model_rail_exists_for_still_works(self):
        """"and OXY separate" is a bare list position with no grammatical signal.

        Refusing every ordinary-word handle would have cost the rail its reason
        to exist, so the refusal had to be narrower than that.
        """
        body = "They put Mada and OXY separate so the duelist pressure is split."
        accepted, _ = validated_identifications(
            [{"spoken": "OXY", "handle": "OXY"}], body)
        assert [spoken for spoken, _, _ in accepted] == ["OXY"]

    def test_the_same_word_used_as_a_name_still_earns_its_flag(self):
        body = "Berlin is popping off for JDG, honestly the best player on the server."
        accepted, _ = validated_identifications(
            [{"spoken": "Berlin", "handle": "BerLIN"}], body)
        assert [spoken for spoken, _, _ in accepted] == ["Berlin"]

    def test_one_place_mention_does_not_disarm_a_naming_one(self):
        """All mentions, not the first: a quote can do both."""
        body = ("We went to Berlin for that one. Berlin was the best player on "
                "the server that whole week.")
        accepted, _ = validated_identifications(
            [{"spoken": "Berlin", "handle": "BerLIN"}], body)
        assert [spoken for spoken, _, _ in accepted] == ["Berlin"]


# Cards 4, 7, 22, 26, 33, 54 and eleven more: the batch's longest card ran to
# 588 characters as X counts them, and carried nothing about it.
CARD_4 = (
    "I think the open qualifier is going to be crap to be honest until the "
    "franchise teams get involved Watching an open qualifier right now, "
    "especially if I just use EMEA as an example 16 of the best teams in EMEA "
    "are not even playing in the open qualifier It's not going to be a good "
    "watch The only team that's playing in it that's interesting is the Derka "
    "team Everyone else got invited"
)


class TestACardThatCannotBePostedSaysSo:
    """render_deck reddened the chip; nothing wrote the reason on the card.

    tweet_compose.draft_for has always raised it, but draft_for runs at the
    composer — long after the deck has been read and the card chosen.
    """

    def test_the_long_card_carries_the_note(self):
        card = compose_card(speaker="Sliggy", lead_in="EMEA open qualifiers",
                            quote=CARD_4, source_name="Sliggy Stream")
        assert weighted_tweet_length(card.text) > TWEET_LENGTH_LIMIT
        over = [n for n in card.verify if "OVER the" in n]
        assert len(over) == 1

    def test_the_note_counts_the_overshoot(self):
        """A card five over is a word; a card three hundred over is a rewrite."""
        card = compose_card(speaker="Sliggy", lead_in="EMEA open qualifiers",
                            quote=CARD_4, source_name="Sliggy Stream")
        note = next(n for n in card.verify if "OVER the" in n)
        overshoot = weighted_tweet_length(card.text) - TWEET_LENGTH_LIMIT
        assert str(overshoot) in note

    def test_the_note_forbids_rewording(self):
        card = compose_card(speaker="Sliggy", lead_in="EMEA open qualifiers",
                            quote=CARD_4, source_name="Sliggy Stream")
        note = next(n for n in card.verify if "OVER the" in n)
        assert "never by rewording" in note

    def test_a_card_that_fits_is_told_nothing(self):
        card = compose_card(
            speaker="tarik", lead_in="the new VALORANT UI",
            quote="It's probably because it's new for me but I don't like the "
                  "new UI. I have to get used to it maybe. I feel like it's too "
                  "much going on.",
            source_name="tarik Stream")
        assert weighted_tweet_length(card.text) <= TWEET_LENGTH_LIMIT
        assert not [n for n in card.verify if "OVER the" in n]

    def test_the_limit_comes_from_the_module_that_owns_it(self):
        """The deck and the composer cannot be allowed to disagree about 280."""
        import tweet_compose

        assert TWEET_LENGTH_LIMIT is tweet_compose.TWEET_LIMIT


class TestTheRosterRailStopsReportingGrammar:
    """Forty-three roster notes on the deck; ten of them were English.

    Widening NOT_A_NAME_VOCABULARY one word at a time cannot converge, because
    the thing being listed is unbounded. Closed classes are not.
    """

    @pytest.mark.parametrize("quote, word", [
        # Card 38: "It's like low mid tier 2 Depends on the team, depends on the map"
        ("low mid tier 2 Depends on the team, depends on the map", "Depends"),
        # Card 42: "I don't know Things will look dangerous ... close things out"
        ("I don't know Things will look dangerous and a clean shot to close "
         "things out there", "Things"),
        # Card 54: "Oh my days Yesterday ... This guy was crazy yesterday"
        ("Oh my days Yesterday I hid his vape. This guy was crazy yesterday",
         "Yesterday"),
    ])
    def test_a_word_the_same_quote_also_says_in_lower_case(self, quote, word):
        assert word not in unknown_capitalised_names(quote)

    @pytest.mark.parametrize("quote, word", [
        # Card 4 and three more across the archive.
        ("But I'll watch the closed qualifiers With all the partner teams in it",
         "With"),
        # Card 15: "at the moment From what I've seen, I have to say Nami"
        ("the best IGL at the moment From what I've seen I have to say so",
         "From"),
    ])
    def test_a_closed_class_word_is_grammar_not_a_name(self, quote, word):
        assert word not in unknown_capitalised_names(quote)

    @pytest.mark.parametrize("quote, word", [
        # Cards 15, 17 and thirteen more: IGL alone was 15 notes.
        ("You're the IGL, you have to be there every single time", "IGL"),
        # Card 43.
        ("we're gonna get an ELO refund but it's just so annoying", "ELO"),
    ])
    def test_shop_talk_in_capitals_is_not_a_name(self, quote, word):
        assert word not in unknown_capitalised_names(quote)

    def test_a_team_code_the_roster_is_missing_still_fires(self):
        """Deliberately not a rule about capitals: SRG is a real roster gap."""
        assert "SRG" in unknown_capitalised_names(
            "I think SRG take that series off the back of their sentinel play")

    def test_the_contraction_no_longer_leaks_its_stem(self):
        """Card 54: "Don't ever take GMd's vape" reported Don as a name."""
        quote = ("I literally had to give him his vape back. Don't ever take "
                 "his vape, I'll tell you that much.")
        assert "Don" not in unknown_capitalised_names(quote)

    def test_a_possessive_still_names_the_person(self):
        """"Ant's vape" really does name Ant. Only the n't family is excluded."""
        assert "Ant" in unknown_capitalised_names(
            "Yesterday I hid Ant's vape and he flipped the whole apartment up")

    def test_an_invented_word_still_fires(self):
        """Card 9: "Stomp into Stomp" is a transcription invention."""
        assert "Stomp" in unknown_capitalised_names(
            "I think this might be Stomp into Stomp and even though it's more "
            "community based")

    def test_a_real_name_the_roster_lacks_still_fires(self):
        """Card 15: Shopify Rebellion is a genuine roster gap, worth the note."""
        assert "Shopify" in unknown_capitalised_names(
            "I was super impressed with that Shopify game, to be honest")

    def test_no_closed_class_word_can_hide_a_roster_handle(self):
        """The roster check runs first, so a collision costs nothing.

        Thirteen of these words are roster handles today — after, all, her,
        let, may, never, nobody, none, nothing, something, who, will, you — and
        every one of them is cleared before this set is consulted.
        """
        known = roster_name_forms()
        for word in CLOSED_CLASS_WORDS & set(known):
            assert word in known

    def test_the_acronyms_are_shop_talk_and_not_team_codes(self):
        for code in ("srg", "tsm", "gcc", "bct", "prx", "nrg", "edg"):
            assert code not in GAMING_ACRONYMS


class TestARepairMayNotCostACardItsPostability:
    """Forty-one of the fifty repaired cards in the archive came out over 280.

    MAX_CARD_CHARS is 600 by design, for a card deliberately carrying its own
    setup. What it could not see was the card the repair started from, so the
    repair handed back an unpostable card four times out of five. George's deck
    of 2 November carried four repaired cards and every one of them was over.
    """

    # One continuous stretch of first person, because added_text_is_safe refuses
    # a long extension with no first-person voice in it — that rail is older
    # than this one and it is not relaxed here.
    TRANSCRIPT = (
        "i keep coming back to the open qualifier because i dont think it is "
        "going to be a good watch at all and i will tell you exactly why i "
        "personally feel that particular way about the whole situation sixteen "
        "of the strongest organisations i could possibly name are not even "
        "entered into the competition this year so i am honestly not going to "
        "pretend otherwise about any of it and i would rather wait"
    )
    SHORT = "i dont think it is going to be a good watch at all"
    # +10 words. Lands at 141 characters.
    MODEST = SHORT + " and i will tell you exactly why i personally feel"
    # +35 words, inside MAX_ADDED_WORDS. Lands at 300.
    GREEDY = (
        SHORT + " and i will tell you exactly why i personally feel that "
        "particular way about the whole situation sixteen of the strongest "
        "organisations i could possibly name are not even entered into the "
        "competition this year"
    )

    def _fixture(self):
        words = words_from(self.TRANSCRIPT)
        tokens = self.TRANSCRIPT.split()
        target = self.SHORT.split()
        for i in range(len(tokens) - len(target) + 1):
            if tokens[i:i + len(target)] == target:
                start, end = words[i].start, words[i + len(target) - 1].end
                break
        else:
            raise AssertionError("fixture quote is not in the fixture transcript")
        composed = compose_card(speaker="Sliggy", lead_in="EMEA open qualifiers",
                                quote=self.SHORT, source_name="Sliggy Stream")
        assert weighted_tweet_length(composed.text) <= TWEET_LENGTH_LIMIT, (
            "the fixture card has to START postable or the test proves nothing")
        return words, {
            "startSeconds": start,
            "endSeconds": end,
            "verbatimQuote": self.SHORT,
            "tweetDraft": composed.text,
            "leadIn": "EMEA open qualifiers",
            "verify": [],
            "corrections": [],
        }

    def _repair(self, monkeypatch, asked_for, card=None, words=None):
        if card is None:
            words, card = self._fixture()
        monkeypatch.setattr(context_repair, "_ask", lambda *a, **k: {
            "verdict": "extend", "quote": asked_for,
            "names": "the open qualifier", "why": "test"})
        return repair_card(
            card, words, "Sliggy", api_key="key", model="model",
            full_transcript=self.TRANSCRIPT, source_name="Sliggy Stream",
            is_own_stream=True)

    def test_an_extension_that_breaks_the_limit_is_refused(self, monkeypatch):
        out, why = self._repair(monkeypatch, self.GREEDY)
        assert out is None
        assert "postability" in why

    def test_the_refusal_names_both_lengths(self, monkeypatch):
        """A reason that reads in the log, so the next reader needs no rerun."""
        _, why = self._repair(monkeypatch, self.GREEDY)
        assert "300" in why and "123" in why

    def test_an_extension_that_still_fits_is_accepted(self, monkeypatch):
        """The rule is about the limit, not about length."""
        out, why = self._repair(monkeypatch, self.MODEST)
        assert out is not None, why
        assert weighted_tweet_length(out["tweetDraft"]) <= TWEET_LENGTH_LIMIT
        assert any("CONTEXT RESTORED" in note for note in out["verify"])

    def test_a_card_already_over_the_limit_is_repaired_as_before(self, monkeypatch):
        """It has nothing to lose: the subject is missing either way, and the
        CONTEXT RESTORED note is still worth having."""
        words, card = self._fixture()
        card["tweetDraft"] += " " + "x" * TWEET_LENGTH_LIMIT
        assert weighted_tweet_length(card["tweetDraft"]) > TWEET_LENGTH_LIMIT
        out, why = self._repair(monkeypatch, self.GREEDY, card=card, words=words)
        assert out is not None, why
        assert any("CONTEXT RESTORED" in note for note in out["verify"])

    def test_the_repaired_card_still_carries_the_over_limit_note(self, monkeypatch):
        """compose_card's own rail runs inside the repair, so the card that does
        get through says what it costs."""
        words, card = self._fixture()
        card["tweetDraft"] += " " + "x" * TWEET_LENGTH_LIMIT
        out, _ = self._repair(monkeypatch, self.GREEDY, card=card, words=words)
        assert out is not None
        assert weighted_tweet_length(out["tweetDraft"]) > TWEET_LENGTH_LIMIT
        assert any("OVER the" in note for note in out["verify"])
