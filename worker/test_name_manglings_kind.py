"""A mis-heard name is told apart from a mis-heard agent, map or gun.

George's deck of 4 November said "'Kayle' is not in roster.json — confirm it is
a real name" of the agent KAY/O, "'Corotta'" of the map Corrode and "'Gecko'"
of the agent Gekko. All three notes sent him to look for a player who does not
exist, when what he needed to know was which agent or map the transcriber had
mangled. Meanwhile cards 8 ("Caron" of Karon) and 67 ("Luxio" of lukxo) got the
same generic note, while card 23 ("Louder" of LOUD) got a good one — because
the team rail existed and the person rail did not.
"""

import pytest

from agents import AGENT_NAMES, GUNS, MAPS
from editorial import detect_name_manglings, load_roster
from enrich_cards import person_spelling_conflicts


# ── the note names the KIND of thing ────────────────────────────────────────

@pytest.mark.parametrize("heard,likely", [
    ("he's being conditioned by Kayle knives", "KAY/O"),
    ("I'm surprised people don't like Corotta. I love that map.", "Corrode"),
    ("For instance, Sunset Gecko was never good, in my opinion.", "Gekko"),
])
def test_a_mangled_agent_or_map_is_named_as_one(heard, likely):
    notes = detect_name_manglings(heard)
    assert notes, f"no note for {heard!r}"
    joined = " ".join(notes)
    assert likely in joined, joined
    assert "is not in roster.json" not in joined


def test_two_spellings_in_one_body_each_get_a_note():
    """The correction that kept this from shipping half-broken.

    The wire-in does one pattern.search per pattern, and the roster-note path
    skips every name this table matches — so a single note would have left the
    second spelling with nothing said about it at all.
    """
    notes = detect_name_manglings(
        "conditioned by Kayle knives and then Cayo on defence")
    heard = " ".join(notes)
    assert "Kayle" in heard and "Cayo" in heard, notes
    assert len(notes) == 2, notes


def test_the_quote_is_never_edited():
    """House rule: the note points, the quote keeps the speaker's words."""
    body = "he's being conditioned by Kayle knives"
    notes = detect_name_manglings(body)
    assert any("do not edit the quote" in n.lower() for n in notes), notes


def test_the_vocabulary_is_one_list():
    """Five copies of the agent list is how Hush came to be missing from one."""
    assert "gekko" in AGENT_NAMES and "hush" in AGENT_NAMES
    assert MAPS and GUNS
    assert "corrode" in {m.lower() for m in MAPS}


# ── the person sibling of the team rail ─────────────────────────────────────

@pytest.fixture(scope="module")
def roster():
    return load_roster()


def test_a_person_spelled_two_ways_draws_a_note(roster):
    """Cards 8 and 67, which got only "is not in roster.json"."""
    assert person_spelling_conflicts(
        "on Karon's baiting for Gen.G",
        "we can also agree that Caron is one of the best baiters",
        roster) == [("Caron", "Karon")]
    # Luxio is no longer a CONFLICT, because it is no longer unknown: it is a
    # hand-checked alias of lukxo, so spoken_forms rewrites it to the roster
    # spelling and the reader gets the right name instead of a warning about
    # the wrong one. The rail itself still fires on a spelling nobody has
    # verified, which is what it is for.
    from spoken_forms import repair_spoken_forms

    assert person_spelling_conflicts(
        "on lukxo's lurking impact",
        "I don't think Luxio's being aggressive enough on the lurks.",
        roster) == []
    repaired, notes = repair_spoken_forms(
        "I don't think Luxio's being aggressive enough on the lurks.")
    assert "lukxo's" in repaired and "Luxio" not in repaired
    assert any("Luxio -> lukxo" in note for note in notes)


def test_a_possessive_lead_in_or_quote_still_matches(roster):
    """The defect that made this rail silent on almost every real card.

    Both token classes hold the apostrophe, so "on Karon's baiting" tokenised
    to "karon's" and "Luxio's being aggressive" to "luxio's" — the first found
    nobody at all and the second scored 0.67 against "lukxo" where the bare
    name reaches the 0.80 threshold. The desk's lead-ins and quotes are
    overwhelmingly possessive, so this is the common case and not an edge one.
    """
    from enrich_cards import _people_named_in
    assert _people_named_in("on Karon's baiting for Gen.G", roster)
    assert _people_named_in("on lukxo's lurking impact", roster)


def test_agreement_is_silent(roster):
    assert person_spelling_conflicts(
        "on Karon's baiting", "Karon is one of the best baiters", roster) == []


@pytest.mark.parametrize("lead_in,body", [
    ("when teams should use fake executes", "they should use fakes more often"),
    ("on the Outlaw weapon in the meta", "he plays like outlaw only bro"),
    ("on a blowout loss to 100 Thieves", "we lose every single time, we lost again"),
    ("on Luke show's potential", "they plucked him straight out of ranked"),
    ("on LOUD's attack approach", "I don't know what Louder is doing"),
])
def test_the_lead_in_guards_hold(lead_in, body, roster):
    """Without about_person's own guards this raised seven false notes.

    Over the 234 archived lead-in + quote pairs the unguarded lead-in "names" a
    person 47 times and about 45 are ordinary words or game nouns — AfteR x10,
    Impact x4, Luke x3, OuTLaW x3 (the gun), Neon x3 (the agent), Will x3,
    Loss x3. enrich_cards.py:206 records the same failure by name: "'slowly
    improving' is not TYLOO's slowly".
    """
    assert person_spelling_conflicts(lead_in, body, roster) == []


def test_a_distant_spelling_is_left_alone(roster):
    """"sassy" for Saadhak scores 0.40 and must not be guessed at.

    Card 43's lead-in says Saadhak and the quote says "sassy". That is a real
    mangling, and no string rail should claim it — a note naming the wrong
    player is worse than no note.
    """
    assert person_spelling_conflicts(
        "on Saadhak's move to head coach",
        "If sassy can't do it then no other player could do it",
        roster) == []
