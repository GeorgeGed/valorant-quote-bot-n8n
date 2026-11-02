"""The defects George found on the deck of 30 October 2026.

Forty-four of the forty-five cards carried a warning and one did not, so the
warnings had stopped carrying information. These tests pin the repairs to the
rails that were either silent where they should have spoken or loud where they
had nothing to say.

Each class names the card on that deck that proves the defect.
"""

from editorial import (
    MASKED_PROFANITY,
    casing_is_dead,
    masked_profanity_note,
    unknown_capitalised_names,
)

# Card 32, the worst-garbled card on the deck: "gentleman's", "gentlemen's",
# "shopify" and "bezera" in a body with two capitals in seventy words, and not
# one roster note on it.
CARD_32 = (
    "This is this is something the gentleman's shopify game as well like this is "
    "kind not not to this extent this is how i think you all i think gentlemen's "
    "will struggle against the sage biggest upset of the tourney yeah i think so "
    "just on welfare for Liquid right now sure they've got the guardian in bezera "
    "but bezera hasn't been able to find much value even with it"
)

# Card 34, the loudest card on the deck: four roster notes, all four noise, from
# two phrases — "World Cup" and "dot crosshairs".
CARD_34 = (
    "And get like the perfect timing of a lifetime, bro. I've never played Dock "
    "Crosshairs, but do I jump on the Dock Crosshairs or no? Like all the good "
    "players are using Dock, chat. Also, it's only one World Cup for some beef."
)


CARD_43 = (
    "There's definitely a cheating problem in Valorant right now, just perfectly "
    "in time for the open qualifiers. They needed that today, but MIBR has "
    "absolutely rattled the mental. Tway is holding that line to C Mountain, not "
    "going to be able to connect, but that is going to be information here for SK."
)


class TestBroadcastInTheQuote:
    """Card 43 went out under Sliggy's byline and is play-by-play off the feed.

    Every caster detector reads the transcript AROUND the quote. The quote's own
    words reached the module through one expression whose only effect was to
    suppress a hold — admissible as a defence, inadmissible as evidence.
    """

    def test_card_43_is_now_held(self):
        from attribution import quoted_words_are_broadcast

        held, why = quoted_words_are_broadcast(CARD_43)
        assert held
        assert "Tway is holding" in why

    def test_it_is_held_whatever_the_window_says(self):
        """It escaped in all four situations before: the window had a streamer
        signal in it, so no context branch ever fired."""
        from attribution import voice_is_uncertain

        for context, title in [
            ("", ""),
            ("", "#VCTWatchParty NRG vs LOUD"),
            ("yo bro chat what do we think", "#VCTWatchParty NRG vs LOUD"),
            ("yo bro chat what do we think", "ranked grind"),
        ]:
            assert voice_is_uncertain(context, title, CARD_43)[0], (context, title)

    def test_first_person_clears_a_quote_outright(self):
        """Absence of first person is far too common to hold on — 32 of the 204
        published cards have none — so it is a precondition, never a reason."""
        from attribution import quoted_words_are_broadcast

        assert not quoted_words_are_broadcast(
            "I think Tway is holding that line way too passively on C Mountain."
        )[0]

    def test_a_map_callout_never_fires_alone(self):
        from attribution import quoted_words_are_broadcast

        assert not quoted_words_are_broadcast(
            "Rotate to B site, that's the whole problem with the map."
        )[0]

    def test_a_pronoun_beside_an_action_verb_is_not_play_by_play(self):
        from attribution import quoted_words_are_broadcast

        assert not quoted_words_are_broadcast(
            "They were pushing every round and it just never worked out for them."
        )[0]

    def test_no_published_card_would_have_been_held(self):
        import json
        import pathlib

        from attribution import quoted_words_are_broadcast

        posted = json.loads(pathlib.Path(__file__).with_name("posted_cards.json").read_text())
        bodies = set()
        for key, row in posted.items():
            if key == "_meta":
                continue
            for entry in (row if isinstance(row, list) else [row]):
                if isinstance(entry, dict):
                    body = entry.get("verbatimQuote") or entry.get("quote") or entry.get("text")
                    if body:
                        bodies.add(body)
        held = [b for b in bodies if quoted_words_are_broadcast(b)[0]]
        assert held == [], held[:3]


class TestCasingIsDead:
    """The name rail can only see capitalised words, so Whisper's casing decides
    whether it runs at all — and it is loudest where it is least needed."""

    def test_card_32_is_recognised_as_uncased(self):
        assert casing_is_dead(CARD_32)

    def test_card_32_gets_no_roster_notes_today(self):
        """The defect itself: four garbled names, nothing to say about any of
        them. The note exists to stop the silence reading as a clean card."""
        assert unknown_capitalised_names(CARD_32) == []

    def test_a_card_whose_casing_survived_is_not_told_its_casing_died(self):
        assert not casing_is_dead(CARD_34)

    def test_a_standalone_lowercase_i_is_the_proof(self):
        """A transcriber that capitalises anything capitalises this one."""
        assert casing_is_dead("i think you'd rather have brawk than veno")
        assert not casing_is_dead("I think you'd rather have brawk than veno.")

    def test_a_punctuated_card_is_never_called_uncased(self):
        assert not casing_is_dead(
            "I looked in the LATAM specific rules. It only says that to the day "
            "you sign up to the tournament, you need to be nationalized.")

    def test_stutter_cards_are_left_alone(self):
        """Cards 4, 7, 11 and 24 are terminator-free and repetitive but their
        casing is alive. They must not collect this note on top of the rest."""
        for body in [
            "I think we can all agree, jawgemo's time in G2 has come, I, I, I, I",
            "I think Bisq's a really good player, I think Bisq should have had his "
            "team on chance, like five years ago",
        ]:
            assert not casing_is_dead(body), body


class TestLoopedPhrases:
    """Card 1 shipped "i think you'd rather have brawk" three times.

    repeated_sentence_note split on [.!?] and compared adjacent pairs, so on a
    comma-spliced monologue — seven bodies on this deck have no terminator at
    all — it returned before comparing anything.
    """

    def test_card_1(self):
        from substance import repeated_sentence_note

        assert repeated_sentence_note(
            "In my opinion i think you'd rather have brawk i think you'd rather "
            "have brawk i really i think you'd rather have brawk than veno")

    def test_card_6_repeats_three_sentences_apart(self):
        from substance import repeated_sentence_note

        assert repeated_sentence_note(
            "This wasn't supposed to be a serious team anyways. We are literally "
            "all friends. Like, people are saying on Twitter, replace Subroza. "
            "Like, this is not your team. We are literally all friends.")

    def test_card_7_stutters_a_single_word(self):
        from substance import repeated_sentence_note

        assert repeated_sentence_note(
            "I think we can all agree, jawgemo's time in G2 has come, I, I, I, "
            "I, I, I think, we can all agree it was a failure")

    def test_card_24_stutters_a_pair(self):
        from substance import repeated_sentence_note

        note = repeated_sentence_note(
            "yo, Pujan, see how, see how, see how the tables have turned")
        assert note and "see how" in note

    def test_card_4_is_emphasis_and_stays_quiet(self):
        """"worse and worse and worse" is how everybody talks."""
        from substance import repeated_sentence_note

        assert repeated_sentence_note(
            "he was getting worse and worse, normally players get better and "
            "better, jawgemo was consistently getting worse and worse and worse "
            "year on year, bro, for G2") is None

    def test_a_phrase_that_returns_later_is_rhetoric_not_a_loop(self):
        """Card 15's repeat is forty tokens apart and reads fine."""
        from substance import repeated_sentence_note

        assert repeated_sentence_note(
            "Did you see the split slots in cups for pacific i don't think it's "
            "that bad i think people are complaining a bit much there to be "
            "honest i think that it's very reasonable do i think you could have "
            "taken one of the slots away from japan and given it to the lcq yeah "
            "but i don't think it's that bad") is None

    def test_real_english_anaphora_is_left_alone(self):
        from substance import repeated_sentence_note

        assert repeated_sentence_note(
            "this was not a bad result this was not a bad year") is None
        assert repeated_sentence_note("more and more teams are doing it") is None


class TestMaskedProfanity:
    """Card 44: "His utility, his utility is f**king cracked."

    Cards 6 and 36 of the same deck printed the word in full. The desk prints
    profanity verbatim, so the defect is not the word — it is that this one card
    does not say what the speaker said. The hard block that exists for censored
    text only matched the bracketed "[ __ ]" form, and the transcriber emits
    asterisks: this file counts 139 of them across 51 of 402 VODs.
    """

    def test_card_44(self):
        note = masked_profanity_note("His utility, his utility is f**king cracked.")
        assert "f**king" in note

    def test_the_real_asr_tokens_from_the_archive(self):
        for token in ["f***", "f***ick,", "sh*t", "fu**ing"]:
            assert MASKED_PROFANITY.search(token), token

    def test_the_other_masks(self):
        for token in ["b*tch", "a**hole", "c*nt", "d*ck"]:
            assert MASKED_PROFANITY.search(token), token

    def test_profanity_in_full_is_left_alone(self):
        """Cards 6 and 36 are correct and must not start warning."""
        assert masked_profanity_note("he fucking wants to") == ""
        assert masked_profanity_note("I don't really give a fuck") == ""

    def test_asterisks_that_are_not_a_mask(self):
        """The deck is full of stats and handles carrying a star."""
        for text in ["5*5 aim duel", "rating 1.3*", "2*0 scoreline", "C9 and M80",
                     "Fnatic*", "FPS*", "*fucking*"]:
            assert masked_profanity_note(text) == "", text

    def test_it_is_a_note_and_not_a_block(self):
        """Un-masking would be a word change, and the auditor compares tokens —
        the asterisks are audit-sensitive. The card keeps its text."""
        from editorial import scan_hard_blocks

        body = "His utility is f**king cracked."
        assert scan_hard_blocks(body) == []

    def test_the_bracketed_form_is_still_a_hard_block(self):
        from editorial import scan_hard_blocks

        assert "censored_midsentence" in scan_hard_blocks("he said [ __ ] about it")
