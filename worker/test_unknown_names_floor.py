"""The ordinary-English floor under unknown_capitalised_names.

Every case here is a real note off George's deck of 4 November 2026, where the
rail fired 53 times and 32 of those were ordinary words the transcriber had
capitalised mid-sentence. He has to read past all of them to reach the ones
that matter, so the noise is not cosmetic — it is what makes the rail ignorable.

The fix is a vendored common-English floor plus a name-slot guard. Both halves
are load-bearing and this file exists to keep them honest: the floor alone goes
quiet on real names, and the guard alone clears nothing.
"""

import editorial


def names(text: str) -> list[str]:
    return editorial.unknown_capitalised_names(text)


# ── the noise that drove this ────────────────────────────────────────────────

def test_ordinary_words_capitalised_mid_sentence_are_not_names():
    """Card 12, 18, 21, 50, 51, 63, 66, 70, 72 of the 4 November deck."""
    for text, word in [
        ("to be an asshole at the end Instead of coming in strong", "Instead"),
        ("he's playing around these knives Quite a lot of the time", "Quite"),
        ("changed away from the Vice Hoping that they've come up with ideas",
         "Hoping"),
        ("standing in the middle of nowhere It's just not really Acceptable",
         "Acceptable"),
        ("everywhere else in the world except the United States", "States"),
        ("and now expect some Fight back on mount", "Fight"),
        ("they need to be Shooting the Sage wall", "Shooting"),
        ("what time will the Live end today", "Live"),
        ("oh he timinged, ok Unlucky I'm tired", "Unlucky"),
        ("got a fairly healthy Percentage of people", "Percentage"),
        ("how player base Relates to esports conversion", "Relates"),
        ("those numbers are like Nowadays for most esports", "Nowadays"),
        ("the bigger, wider picture Road bump here", "Road"),
        ("a fairly healthy percentage of People dashing you", "People"),
    ]:
        assert word not in names(text), f"{word!r} flagged in {text!r}"


def test_the_floor_is_vendored_not_the_host_dictionary():
    """The host decides /usr/share/dict/words, so it cannot decide a card.

    web2 on a dev Mac is 234,291 entries and wamerican in the production image
    is 104,334; _handles_that_are_words already carries a frozen floor beside
    it for exactly this reason. Here the hazard runs the other way: web2 holds
    "fluorescence", so a host-dictionary rule would drop the note on the Game
    Changers player the transcriber rendered "Fluorescence" on one machine and
    keep it on the other.
    """
    floor = editorial._ordinary_english_floor()
    assert floor, "the vendored floor should load"
    assert "instead" in floor
    # Rare words are deliberately absent even though web2 has them.
    for rare in ("fluorescence", "oner", "comet", "razor"):
        assert rare not in floor, f"{rare!r} must not be on the floor"


# ── what the floor must never silence ───────────────────────────────────────

def test_a_name_in_a_name_slot_keeps_its_note():
    """A rumoured signing nobody has added to roster.json is the whole point.

    Cards 11, 32, 40, 47 and 61: "apart from Flo", "Crashy, Saucy, and Tens",
    "some of Oner's maps", "on OP and Razor", "about Comet". Every one is a
    player George had to go and verify.
    """
    assert "Flo" in names("will ever compete in tier 1 apart from Flo")
    assert "Saucy" in names("the roster is crazy. Crashy, Saucy, and Tens")
    assert "Oner" in names("so some of Oner's maps were very strong")
    assert "Razor" in names("our winning conditions now are on OP and Razor")
    assert "Comet" in names("I've heard great things about Comet")
    assert "Anders" in names("it was mostly when Anders was there")


def test_a_floor_word_standing_as_a_name_keeps_its_note():
    """"Contact" and "Live" are both on the floor and both plausible handles."""
    assert "Contact" in names("I watched the replay from Contact yesterday")
    assert "Live" in names("that was a sick play from Live on defence")


def test_transcription_faults_still_reported():
    """The 21 real flags on the 4 November deck are what the rail is for."""
    assert "LukeShow" in names("I would say that LukeShow is very passive")
    assert "Kayle" in names("he's being conditioned by Kayle knives")
    assert "Premap" in names("Fundamentally Premap If I'm on desk right now")


# ── the guard's own failure modes, measured ─────────────────────────────────

def test_a_bare_comma_is_not_a_name_slot():
    """A comma is a clause break far more often than a list of players.

    Admitting it reported Sunset, Breach and Chamber off "For instance, Sunset
    Gecko was never good" and "Like, Breach was never good here either" — all
    three are agents or maps, none of them a name the desk needs to verify.
    """
    text = ("For instance, Sunset Gecko was never good, in my opinion. "
            "Like, Breach was never good here either.")
    got = names(text)
    for agent_or_map in ("Sunset", "Breach"):
        assert agent_or_map not in got, f"{agent_or_map!r} should not flag"


def test_like_is_not_a_name_frame():
    """These speakers use "like" as filler several times a sentence."""
    assert "Nowadays" not in names("numbers are like Nowadays for like most")


def test_the_hand_vocabulary_outranks_the_name_slot():
    """An agent after "and" is not a signing.

    The hand vocabulary and the agent roster clear a word outright; only the
    wider floor is conditional on position.
    """
    assert "Chamber" not in names("LOUD with their Sage and Chamber took that "
                                  "one step further")


def test_casing_is_dead_path_is_unaffected():
    """A quote with no capitals of its own still reports nothing to verify."""
    assert names("i think harbor is more than viable over omen on all maps") == []


def test_a_name_the_quote_opens_by_addressing_is_still_checked():
    """"Kiko, one of the best players in the world" shipped unflagged.

    The sentence-initial exemption is right in general — a capital at the
    start of a sentence is grammar — but a quote very often opens on the
    person it is about, and Kiko is keiko, so the card went out misspelling
    the man it was about. Card 14, 5 September.
    """
    body = ("Kiko, one of the best players in the world over the last two "
            "years. And yet, in a chamber, head-to-head-to-head versus "
            "Lucho, he could make him look like a beginner and amateur.")
    found = editorial.unknown_capitalised_names(body)
    assert "Kiko" in found and "Lucho" in found


def test_an_ordinary_opener_is_still_grammar():
    """The exemption is only taken back for the addressed or possessive shape.

    Measured over all 274 quotes on disk: admitting every capitalised opener
    adds 20 notes, about six of them real. Requiring a following comma or a
    possessive keeps Kiko, Oxi's and Yuditan's and drops these.
    """
    for opener in ("Seems like they are good.", "Energy drinks are fine.",
                   "Destroy them all.", "Mix it up a bit.",
                   "Comfort is the whole thing.", "This is the best map."):
        assert editorial.unknown_capitalised_names(opener) == [], opener


def test_a_possessive_opener_is_checked():
    assert editorial.unknown_capitalised_names("Oxi's aim is unreal.") == ["Oxi"]


def test_keiko_and_lukxo_are_known_to_the_desk():
    """They always were, and I added them to the supplement before checking.

    config/editorial/roster.json already carried both, with the right real
    names, nationalities, flags and vlr ids. I had looked only in
    worker/roster_supplement.json — which exists for people the main roster
    does NOT carry — and concluded the desk had never heard of them. It had.
    The card said "Kiko" because the transcriber mis-heard it, not because
    the desk could not spell it.
    """
    for correct in ("Keiko", "Lukxo"):
        assert editorial.unknown_capitalised_names(
            f"I think {correct} is the best player here.") == [], correct


def test_the_mis_hearings_are_not_taught_as_correct():
    """"Kiko" and "Lucho" are transcripts to fix, not spellings to accept.

    Listing them as aliases would clear them and the cards would ship
    misspelling the men they are about, which is how they shipped already.
    """
    assert editorial.unknown_capitalised_names("I think Kiko is good.") == ["Kiko"]
    assert editorial.unknown_capitalised_names("He beat Lucho yesterday.") == ["Lucho"]
