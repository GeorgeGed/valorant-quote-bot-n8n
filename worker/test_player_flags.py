"""Players named on a card carry their nationality, and never the wrong one.

George, 20 October 2026, on two live cards: "we need to make sure the ai knows
when the streamers are talking about players with their correct spelling and
nationality ... valyn should have a united states logo ... OXY is correct, but
where is his flag? Sato should have the brazil flag".

Teams had been flagged inside the quote since the desk started; players never
had, because `annotate_players_with_flags` had no caller anywhere in this
repo's history. These tests cover the wiring and — more importantly — the four
ways it can put a wrong nationality on somebody's words.
"""

from __future__ import annotations

import json
from pathlib import Path

import audit
import editorial as ed


# ----------------------------------------------------------- George's cards


def test_a_player_named_in_the_lead_in_carries_their_flag():
    """Card 1. valyn appears ONLY in the lead-in, so no body rule reaches him.

    125 of 2,712 stored cards name a player only in the lead-in.
    """
    card = ed.compose_card(
        speaker="FNS",
        lead_in="valyn to MIBR",
        quote="I think he might go to MIBR. They need an IGL, like a full IGL.",
        full_transcript="valyn MIBR IGL",
    )
    assert "valyn 🇺🇸" in card.text


def test_a_player_named_inside_the_quote_carries_their_flag():
    """Card 2. LEV's Sato shipped bare while the teams beside him shipped flagged."""
    quote = "G2 they have Sato if they somehow get second. The lineup is broken."
    card = ed.compose_card(
        speaker="FNS",
        lead_in="top Americas rosters next season",
        quote=quote,
        full_transcript=quote,
    )
    assert "Sato 🇧🇷" in card.text


def test_teams_in_the_lead_in_stay_plain():
    """Players earned lead-in flags; teams did not.

    George asked for valyn's flag and said nothing about the bare MIBR one word
    later, which is the shape the 23-of-34 clip-card regression was about.
    """
    card = ed.compose_card(
        speaker="FNS",
        lead_in="valyn to MIBR",
        quote="I think he might go to MIBR.",
        full_transcript="valyn MIBR",
    )
    header = card.text.splitlines()[0]
    assert "valyn 🇺🇸" in header
    assert "MIBR 🇧🇷" not in header


# ------------------------------------------------- the verbatim contract


def test_a_flag_before_a_possessive_stays_audit_equal():
    """The bug that was already live, and that discarded whole cards.

    "Oxy 🇺🇸's profile" tokenised to ['oxy', "'s", ...] against the transcript's
    ['oxy's', ...], so nothing_dropped went False and the auditor threw the card
    away over a flag the card itself had added. 63 of 296 candidate insertions
    land immediately before a clitic, and 66% of transcripts contain a
    possessive roster handle.
    """
    for span, carded in [
        ("I went to Oxy's profile", "I went to Oxy 🇺🇸's profile"),
        ("T1's chances against Gen.G", "T1 🇰🇷's chances against Gen.G"),
        ("Spike's planted", "Spike 🇧🇷's planted"),
    ]:
        assert audit.meaningful(span) == audit.meaningful(carded), span


def test_the_team_annotator_is_audit_equal_too():
    """Same defect, on the path that has shipped since the start."""
    lead = "T1's chances against Gen.G Esports"
    out, _, _ = ed.annotate_teams_with_flags(lead)
    assert audit.meaningful(lead) == audit.meaningful(out)


def test_adding_flags_never_changes_the_words():
    quote = "Jamppi is the most impactful player in EMEA. Sato was insane."
    out, _, _ = ed.annotate_named_players(quote)
    assert out != quote  # flags were added
    assert audit.meaningful(out) == audit.meaningful(quote)


# ------------------------------------------------- wrong-nationality guards


def test_masked_profanity_is_not_a_player():
    """`*` is not a \\w character, so the shipped lookbehind matched inside
    censored words: "he was f**king with me" earned the roster's King 🇨🇦.
    139 censored *king tokens across 51 of 402 VODs."""
    for text in [
        "he was f**king with me",
        "TikTok's f**king had the 4 Red Bulls bro",
        "they've done f**nothing all series",
    ]:
        out, _, flagged = ed.annotate_named_players(text)
        assert out == text, out
        assert not flagged


def test_the_bulk_nationality_import_is_never_a_name_candidate():
    """player_flags.json layers 3,337 Liquipedia rows under the 456 people in
    config/roster.json to supply flags for people the roster already knows. Used
    as a detection list it produced "everyone was like, hype 🇱🇹", "Cuz 🇰🇷",
    "China Or Asia 🇵🇪" and "add like a Lucio 🇫🇷 character"."""
    for text in [
        "everyone was like, hype. And was like, holy shit.",
        "I like him cuz he pops off",
        "China Or Asia bro",
        "They need to add like a Lucio character to Valorant",
    ]:
        out, _, flagged = ed.annotate_named_players(text)
        assert out == text, out
        assert not flagged


def test_an_agent_that_is_also_a_player_earns_a_note_not_a_flag():
    """Neon is a current LEV player AND a duelist; skye is a TS player AND an
    initiator. No word list separates them, so the card says so out loud rather
    than shipping 🇦🇷 on the agent."""
    # Talking about the agent: the grammar gate already refuses it, so there is
    # nothing to report and the sentence is untouched.
    agent_talk = "Neon is probably the most strongest duelist"
    out, notes, flagged = ed.annotate_named_players(agent_talk)
    assert out == agent_talk
    assert not flagged
    assert not notes

    # Read as a name, it still gets no flag — but the card says why, because a
    # hold on this desk is never silent.
    for name_talk in ("Neon's aim has been unreal lately", "the player Neon joined LEV"):
        out, notes, flagged = ed.annotate_named_players(name_talk)
        assert out == name_talk, out
        assert not flagged
        assert any("both a player and an agent" in n for n in notes), name_talk


def test_an_ambiguous_form_earns_no_flag():
    """The roster holds a teamless Canadian `King` and LEV's Chilean `kiNgg`,
    and an exact lookup calls "king" unambiguous. George's own sentence means
    the Chilean. A wrong nationality on a real person is worse than none."""
    assert "king" in ed._ambiguous_name_forms()
    text = "G2 they have king Sato if they somehow get second"
    out, _, _ = ed.annotate_named_players(text)
    assert "king 🇨🇦" not in out
    assert "King 🇨🇦" not in out


def test_an_active_pro_is_believed_over_a_near_neighbour():
    """`Ethan` is NRG's Ethan, never the teamless Athan 🇰🇷 one letter away.
    Ambiguity only counts when the exact match has no current team."""
    assert "ethan" not in ed._ambiguous_name_forms()
    out, _, flagged = ed.annotate_named_players("Ethan's actually the GOAT")
    assert "Ethan 🇺🇸" in out
    assert flagged == {"Ethan"}


def test_ordinary_english_still_needs_name_context():
    """The grammar gate, not a vocabulary list. 59% of a naive wiring's
    insertions landed on handles the repo classifies as English words."""
    for text in [
        "turn over a new leaf",
        "there's nothing they can do",
        "I'm gonna tell you something right now",
        "that is also a thing bro",
    ]:
        out, _, flagged = ed.annotate_named_players(text)
        assert out == text, out
        assert not flagged


# --------------------------------------------------------------- mechanics


def test_one_flag_per_person_per_card():
    text = "Jamppi is good. Jamppi is still good. Jamppi always was."
    out, _, _ = ed.annotate_named_players(text)
    assert out.count("🇫🇮") == 1


def test_the_lead_in_chains_into_the_body():
    """A person flagged as the card's subject is not flagged again in their
    own quote."""
    card = ed.compose_card(
        speaker="FNS",
        lead_in="Sato joining LEV",
        quote="Sato is the best player in the Americas right now.",
        full_transcript="Sato LEV Americas",
    )
    assert card.text.count("🇧🇷") == 1


def test_a_name_already_followed_by_a_flag_is_left_alone():
    text = "Sato 🇧🇷 is insane"
    out, _, _ = ed.annotate_named_players(text)
    assert out == text


def test_an_unverified_flag_is_never_emitted():
    """Same rule as teams and the byline: no flag beats a guessed one."""
    for entry in ed.load_roster().get("players", []):
        if entry.get("verified") and not entry.get("flag_verified"):
            handle = entry["handle"]
            out, _, _ = ed.annotate_named_players(f"{handle}'s playing well")
            assert "🇦" not in out and "🇿" not in out
            break


# ----------------------------------------------------- host independence


def test_the_word_handle_floor_is_vendored_not_read_from_the_host():
    """`_handles_that_are_words` read /usr/share/dict/words from whichever
    machine ran it: web2 here (234,291 entries), wamerican in the production
    image (104,334). They disagree about 166 handles, OXY among them, so a card
    was gated differently depending on where it was composed and no measurement
    taken on a dev box described what shipped."""
    vendored = Path(__file__).with_name("word_handles.json")
    assert vendored.exists(), "the floor must ship with the repo"
    handles = json.loads(vendored.read_text(encoding="utf-8"))["handles"]
    assert len(handles) > 100
    words = ed.HANDLES_THAT_ARE_WORDS
    missing = [h for h in handles if h not in words]
    assert not missing, f"vendored floor not applied: {missing[:5]}"
    # The handles the two dictionaries disagreed about must be in the floor,
    # or production and development diverge again the moment one is rebuilt.
    for handle in ("ethan", "chronicle", "meteor", "spike", "neon"):
        assert handle in words
    # "oxy" was the sixth, and is now in `not_words` instead: the ungate list,
    # which is subtracted AFTER the dictionary pass. It is here as the same
    # measurement from the other side — dropping a handle from `handles` only
    # lowers the floor, so a handle one host's word list carries can only be
    # settled by this list. Measured: all 17 occurrences of the word across
    # the clip transcripts are C9's OXY, and gating it cost him his name and
    # his flag on every card he appeared on.
    assert "oxy" not in words
    assert "oxy" in ed._never_a_word()


def test_a_flag_is_audit_neutral_at_every_reachable_position():
    """Cards matter more than attribution does, so the flags must never cost one.

    George, 20 October: "we need the cards more than the attribution being
    correct - i would rather make sure we arent dropping cards".

    Fuzzing a flag into all 16,508 token positions of 900 stored cards found
    exactly one that breaks the token compare: immediately before the `**` of
    masked profanity. Every insertion path refuses that position, because they
    all require a plain word edge — but this pins the whole class rather than
    the examples.
    """
    import re

    flag = "\U0001F1E7\U0001F1F7"
    bodies = [
        "I went to Oxy's profile and Sato was there",
        "Jamppi’s got the best Phoenix mollies I've seen",
        "Sato, honestly, was insane. It was Sato.",
        "Sato-adjacent plays, ending on Sato",
        'he said "Sato" loudly',
        "T1's chances against Gen.G Esports",
        "he was f**king with me and Sato played well",
    ]
    for body in bodies:
        base = audit.meaningful(body)
        for match in re.finditer(r"[A-Za-z0-9][\w'’./-]*", body):
            if body[match.end():match.end() + 1] == "*":
                continue  # inside masked profanity; no path can match here
            carded = body[:match.end()] + " " + flag + body[match.end():]
            assert audit.meaningful(carded) == base, carded


def test_no_insertion_path_reaches_inside_masked_profanity():
    body = "he was f**king with me and Sato played well"
    for out in (
        ed.annotate_named_players(body)[0],
        ed.annotate_teams_with_flags(body)[0],
        ed.annotate_identified_players(
            body,
            ed.validated_identifications([{"spoken": "f", "handle": "Sato"}], body)[0],
        )[0],
    ):
        assert audit.meaningful(out) == audit.meaningful(body), out
        assert "f**king \U0001F1E8\U0001F1E6" not in out
        assert "f \U0001F1E8\U0001F1E6**king" not in out


def test_verify_notes_never_hold_a_card():
    """Nothing this change adds may cost a card. `postable` is `not blocks`,
    and a note is advisory — it reaches the deck for a human to read."""
    quote = "G2 they have king Sato and OXY separate. Neon's aim is unreal."
    card = ed.compose_card(
        speaker="FNS", lead_in="top Americas rosters", quote=quote,
        full_transcript=quote,
        people=[{"spoken": "king", "handle": "kiNgg"},
                {"spoken": "OXY", "handle": "OXY"}],
    )
    assert len(card.verify) >= 2
    assert card.blocks == []
    assert card.postable
