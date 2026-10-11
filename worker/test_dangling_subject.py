"""A quote is read on its own; the lead-in is the desk's voice, not the speaker's.

George's deck of 2 October carried this card:

    FNS on Abyss in the map pool:
    "I just think of this as a horrible map and should never be played"

He went back to the transcript before publishing and ran a longer version that
named Abyss inside the quote. He did the same with a card about China. His note
on the batch: "we are missing context from a lot of these quotes to try and make
them shorter, when really it's better to make them longer to include the full
context".

So the deck now points at a quote whose subject exists only in the lead-in. It
is a note, not a block — he kept cards this fires on, and the judgement stays
his. Measured against that whole 95-card deck it fires on 6 cards, which are the
6 the reference genuinely dangles in.
"""

from editorial import dangling_subject_note


def test_a_demonstrative_standing_in_for_the_subject_is_flagged():
    note = dangling_subject_note(
        "I just think of this as a horrible map and should never be played",
        "on Abyss in the map pool",
    )
    assert note, "the quote never says Abyss — the card cannot stand alone"
    assert "Abyss" in note, "the note should show which lead-in is carrying the subject"


def test_naming_the_subject_inside_the_quote_clears_it():
    assert not dangling_subject_note(
        "I just think Abyss is a HORRIBLE map and should never be played",
        "on the map pool",
    )


def test_demonstrative_plus_generic_noun_is_flagged():
    assert dangling_subject_note("Mate 7 on defence on this map is outrageous", "on Abyss")
    assert dangling_subject_note(
        "I don't know how this region has gotten worse Evidently worse at playing",
        "on China's decline",
    )


def test_a_quote_opening_on_a_third_person_pronoun_is_flagged():
    assert dangling_subject_note(
        "They get a job for a month and then everyone realized they're frauds", ""
    )
    assert dangling_subject_note("He's the best player in the world and nobody admits it", "")


def test_that_as_a_conjunction_or_a_quantifier_is_not_a_dangling_reference():
    # 'that' does most of its work in English as a conjunction and a
    # determiner. Reading those as missing subjects would fire on half the deck.
    assert not dangling_subject_note("I think that teams are just scared of playing Icebox", "")
    assert not dangling_subject_note("I think 100 Thieves takes that 8 out of 10 times", "")


def test_a_roster_handle_that_is_also_an_english_word_does_not_resolve_anything():
    # 796 handles collide with ordinary English — 'never', 'life', 'nobody'.
    # Counting a lowercase one as a name silenced this check completely the
    # first time it was written.
    assert dangling_subject_note("That was the worst round I have ever seen in my life", "")
    assert dangling_subject_note("They were never going to win that series anyway", "")


def test_an_agent_map_or_region_named_in_the_quote_resolves_it():
    assert not dangling_subject_note("I would never pick Cypher on Abyss, it is unplayable", "")
    assert not dangling_subject_note("I don't know how China has gotten worse at this game", "")
    assert not dangling_subject_note("Paper Rex were the only team that looked ready", "")


def test_the_note_survives_an_empty_or_missing_quote():
    assert dangling_subject_note("", "") == ""
    assert dangling_subject_note(None) == ""


def test_a_long_quote_gets_more_paragraphs_than_a_short_one():
    """Four paragraphs suit a 161-character card, not a 300-character one.

    Folding a long quote into four leaves the last paragraph carrying three or
    four sentences, which is the wall of text George was breaking up by hand in
    his published versions.
    """
    from editorial import beat_budget, compose_card

    assert beat_budget("short one") == 4
    assert beat_budget("x" * 300) == 5
    assert beat_budget("x" * 500) == 6

    long_quote = (
        "This is the first time their team is dead. So they're not dipping in form "
        "anymore. They're not looking for perfection. They're trialing for other "
        "teams. And therefore, all their individual capabilities are going to be at "
        "their best. I can't blame G2 here."
    )
    card = compose_card(speaker="gofns", lead_in="on G2 after the roster collapse", quote=long_quote)
    assert len(card.beats) == 5
    # Nothing is dropped, whatever the budget: the last beat absorbs the rest.
    assert "I can't blame" in card.text
