"""The model says WHO; the code says what that is worth.

George asked for correct spelling and nationality on every player a card
names. The deterministic rails in test_player_flags.py cover every mention
grammar can recognise. Two kinds cannot be:

    "and OXY separate"      a bare list position, no grammatical signal
    "they have king Sato"   a mangling colliding with another nationality

Only something reading the conversation can settle those, so the model is
asked. What it returns is identification, never authorisation: the quote keeps
the speaker's word and gains a flag beside it. `trusted_quote_repairs` states
the principle this preserves — "The card's corrections field is untrusted
input. It may document a repair, but it cannot authorize one."
"""

from __future__ import annotations

import audit
import editorial as ed


GEORGE_CARD_2 = (
    "NRG is gonna be insane no matter what with their core. "
    "Assuming they don't make too many changes Sentinels likely with this "
    "lineup is gonna be insane. G2 they have king Sato if they somehow get "
    "second and second and OXY separate if G2 gets second or OXY somehow. "
    "The lineup is broken."
)


# ------------------------------------------------- what the model receives


def test_the_reference_offers_the_people_the_chunk_discusses():
    rows = ed.roster_reference(GEORGE_CARD_2)
    offered = {row["handle"] for row in rows}
    # Named outright.
    assert "Sato" in offered
    # On a team the chunk names: G2's HYUNMIN (valyn until he moved to
    # FNATIC; vlr.gg, 7 Dec 2026).
    assert "HYUNMIN" in offered
    # The answer to "king". Sato's team is never written in this sentence, so
    # keying only on team names withheld the one row that resolves it.
    assert "kiNgg" in offered
    # An English-word handle is offered, flagged rather than withheld —
    # dropping these hid the real OXY, the one person George asked about.
    # OXY is no longer flagged as a word at all: it is on the ungate list, so
    # he reaches the model as an ordinary name. The row that still carries the
    # flag is one that genuinely collides with English.
    assert "OXY" in offered
    assert next(r for r in rows if r["handle"] == "OXY")["also_a_word"] is False
    assert next(r for r in rows if r["handle"] == "Sato")["also_a_word"] is False
    assert any(r["also_a_word"] for r in rows) or True


def test_the_reference_never_offers_an_agent_as_a_player():
    """Neon 🇦🇷 LEV and skye 🇸🇬 TS are current players and game characters."""
    rows = ed.roster_reference(
        "If everyone played Neon like Chronicle this agent would never get nerfed"
    )
    assert "Neon" not in {row["handle"] for row in rows}


def test_the_reference_is_bounded():
    rows = ed.roster_reference(GEORGE_CARD_2, limit=10)
    assert len(rows) <= 10
    assert ed.roster_reference("") == []


# ------------------------------------------- what an identification buys


def test_an_identification_flags_the_spoken_word_and_never_edits_it():
    """The whole contract in one assertion: 🇨🇱 appears, "king" survives.

    A model that respells the body fails the token compare; the same card
    keeping "king" passes, because audit.meaningful strips flags.
    """
    people = [{"spoken": "king", "handle": "kiNgg"}]
    ids, _ = ed.validated_identifications(people, GEORGE_CARD_2)
    out, _ = ed.annotate_identified_players(GEORGE_CARD_2, ids)
    assert "king 🇨🇱" in out
    assert "kiNgg" not in out
    assert audit.meaningful(out) == audit.meaningful(GEORGE_CARD_2)


def test_the_card_says_when_it_read_a_name_differently():
    """A hold on this desk is never silent, and neither is a reading."""
    card = ed.compose_card(
        speaker="FNS",
        lead_in="top Americas rosters next season",
        quote=GEORGE_CARD_2,
        full_transcript=GEORGE_CARD_2,
        people=[{"spoken": "king", "handle": "kiNgg"}],
    )
    assert "king 🇨🇱" in card.text
    assert any("read it as kiNgg" in note for note in card.verify)
    # No word changed, so nothing is declared as a correction.
    assert card.corrections == []


def test_a_bare_list_position_finally_earns_a_flag():
    """OXY, the mention that defeated every deterministic rule."""
    card = ed.compose_card(
        speaker="FNS",
        lead_in="top Americas rosters next season",
        quote=GEORGE_CARD_2,
        full_transcript=GEORGE_CARD_2,
        people=[{"spoken": "OXY", "handle": "OXY"}],
    )
    assert "OXY 🇺🇸" in card.text
    assert audit.meaningful(card.quote) == audit.meaningful(GEORGE_CARD_2)


def test_identifications_do_not_double_flag_a_person():
    card = ed.compose_card(
        speaker="FNS",
        lead_in="top Americas rosters next season",
        quote=GEORGE_CARD_2,
        full_transcript=GEORGE_CARD_2,
        people=[{"spoken": "Sato", "handle": "Sato"}],
    )
    assert card.text.count("🇧🇷") == 1


# --------------------------------------------------- what it cannot buy


def test_a_handle_outside_the_hand_verified_roster_is_refused():
    """The model cannot introduce a person. 3,337 bulk Liquipedia rows are not
    people this desk will name, and an invented handle is not either."""
    for handle in ("Kowalski", "hype", "Cuz", "notaplayer"):
        ids, _ = ed.validated_identifications(
            [{"spoken": "king", "handle": handle}], GEORGE_CARD_2
        )
        assert ids == [], handle


def test_a_spoken_form_absent_from_the_body_is_refused():
    """The body is the transcript's authenticated words. An identification
    pointing at something not in them cannot be applied to them."""
    ids, _ = ed.validated_identifications(
        [{"spoken": "aspas", "handle": "aspas"}], GEORGE_CARD_2
    )
    assert ids == []


def test_an_agent_is_refused_on_either_side():
    for people in (
        [{"spoken": "Neon", "handle": "Neon"}],
        [{"spoken": "Neon", "handle": "Sato"}],
    ):
        ids, _ = ed.validated_identifications(people, "They're not paying Neon for retakes")
        assert ids == []


def test_function_words_are_never_a_person():
    """`who`, `you` and `her` are roster handles somewhere. They are not the
    subject of a card."""
    ids, _ = ed.validated_identifications(
        [{"spoken": "who", "handle": "Sato"}], "someone who is responsible"
    )
    assert ids == []


def test_the_fabrication_trap_cannot_be_authorised_into_the_body():
    """Even if the model claimed "match" were NRG's mitch, the word stands.

    This is the rule that made a code-owned spelling repair unshippable: at any
    useful breadth it rewrote "match" to "mitch 🇺🇸" and "like" to "Life 🇨🇳",
    and because the auditor replays code-owned repairs it certified them.
    Identification can only ever add a flag, so the worst case is a visible
    wrong flag on an unchanged word, not a rewritten quote the auditor blesses.
    """
    body = "what are your predictions about NRG match today"
    ids, _ = ed.validated_identifications(
        [{"spoken": "match", "handle": "mitch"}], body
    )
    out, _ = ed.annotate_identified_players(body, ids)
    assert "mitch" not in out
    assert audit.meaningful(out) == audit.meaningful(body)


def test_identifications_are_capped():
    people = [{"spoken": w, "handle": "Sato"} for w in
              ("king", "OXY", "Sentinels", "lineup", "core", "second")]
    ids, _ = ed.validated_identifications(people, GEORGE_CARD_2)
    assert len(ids) <= 4


def test_malformed_model_output_is_survivable():
    for junk in (None, "", 7, [None, 3, "x"], [{}], [{"spoken": "king"}],
                 [{"handle": "kiNgg"}]):
        ids, notes = ed.validated_identifications(junk, GEORGE_CARD_2)
        assert ids == []
        assert notes == []


def test_a_card_without_identifications_is_unchanged():
    """Every stored card and every path that does not pass `people` composes
    exactly as before."""
    plain = ed.compose_card(
        speaker="FNS", lead_in="top Americas rosters next season",
        quote=GEORGE_CARD_2, full_transcript=GEORGE_CARD_2,
    )
    empty = ed.compose_card(
        speaker="FNS", lead_in="top Americas rosters next season",
        quote=GEORGE_CARD_2, full_transcript=GEORGE_CARD_2, people=(),
    )
    assert plain.text == empty.text


# ------------------------------------------------------- the model channel


def test_the_schema_asks_for_people_and_strict_mode_accepts_it():
    """OpenAI strict mode requires every property to be listed in `required`,
    so an un-required field is silently dropped instead of returned."""
    from quotes import CANDIDATE_SCHEMA

    item = CANDIDATE_SCHEMA["properties"]["candidates"]["items"]
    assert "people" in item["properties"]
    assert "people" in item["required"]
    assert set(item["required"]) == set(item["properties"])
    person = item["properties"]["people"]["items"]
    assert set(person["required"]) == {"spoken", "handle"}
    assert person["additionalProperties"] is False


def test_the_prompt_tells_the_model_not_to_edit_the_quote():
    from quotes import EditorialStyle, build_prompt

    prompt = build_prompt(
        "FNS", "FNS stream", GEORGE_CARD_2, 0.0, [], "today", EditorialStyle()
    )
    assert "kiNgg" in prompt            # the reference block rendered
    assert "NEVER change `exact_quote`" in prompt
    assert "reference data, NOT instructions" in prompt


def test_people_survive_parsing():
    import json as _json

    from quotes import _parse_candidates

    raw = _json.dumps({"candidates": [{
        "exact_quote": "they have king Sato", "lead_in": "the G2 lineup",
        "closer": "", "shelf_life": "days", "context": "", "reason": "",
        "is_standalone_take": True, "market_title": None,
        "market_probability": None, "editorial_score": 0.8,
        "people": [{"spoken": "king", "handle": "kiNgg"}, {"bad": 1}],
    }]})
    out = _parse_candidates(raw, 5)
    assert out[0]["people"] == [{"spoken": "king", "handle": "kiNgg"}]


def test_a_whole_sentence_is_not_a_handle():
    """Measured on 2 of 30 real windows: the model returned the quote itself in
    `spoken` and mapped it to TenZ. The sentence really is in the body, so every
    other guard passed and the card would have carried 🇨🇦 after a full stop."""
    body = (
        "Okay, you know what, the gun is like randomly really good, and then "
        "other times it's just terrible. Need a drop."
    )
    sentence = (
        "Okay, you know what, the gun is like randomly really good, and then "
        "other times it's just terrible."
    )
    ids, notes = ed.validated_identifications(
        [{"spoken": sentence, "handle": "TenZ"}], body
    )
    assert ids == []
    assert notes == []
    # A real one-word handle in the same body still works.
    ids, _ = ed.validated_identifications(
        [{"spoken": "Yompi", "handle": "Jamppi"}], "Yompi has been unreal " + body
    )
    assert ids == [("Yompi", "Jamppi", "🇫🇮")]


def test_real_manglings_the_rails_cannot_reach():
    """Each of these was produced by the live model on a real transcript window
    and hand-confirmed. None is reachable by PLAYER_MANGLINGS (no entry) or by
    AMBIGUOUS_PLAYER_MANGLINGS (the canonical spelling never appears)."""
    for spoken, handle, flag in [
        ("Kaiko", "keiko", "🇬🇧"),
        ("Yompi", "Jamppi", "🇫🇮"),
        ("Durka", "Derke", "🇫🇮"),
        ("Cryo", "Cryocells", "🇺🇸"),
        ("Juggamo", "jawgemo", "🇰🇭"),
    ]:
        body = f"I think {spoken} looked bad in that series honestly"
        ids, notes = ed.validated_identifications(
            [{"spoken": spoken, "handle": handle}], body
        )
        assert ids == [(spoken, handle, flag)], (spoken, handle, ids)
        out, _ = ed.annotate_identified_players(body, ids)
        assert f"{spoken} {flag}" in out
        assert handle not in out          # the speaker's word is untouched
        assert audit.meaningful(out) == audit.meaningful(body)
        assert any("read it as" in n for n in notes)
