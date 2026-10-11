"""Six corrections the editor made on the re-run deck.

Quoted back with his notes:

  "casey should be 'KC' = Karmine Corp, and he's talking about n4rrate"
  "you say outlaw correctly in the title then outlaw incorrectly in the quote"
  "he's talking about brawk - player for NRG"
  "typo - tenz said 'ult' meaning ultimate, not all"
  "wrong context"                      (ardiis, "I need to, two weeks bro")
  "random capitalisation and incorrect grammar"   (ardiis, "Feels")

Five of the six are the same shape: the transcriber lost a word and the desk
published the loss. The desk's standing rule is that a quote body is never
rewritten — but "never rewrite" was protecting transcription errors, not the
speaker's words. So quote-body repair now exists, with a high bar: the wrong
form must be impossible, and the right form must appear elsewhere in the SAME
transcript. Every repair is reported on the card.

The capitalisation one had a different and worse cause. A roster player is
handled "Feels", so the handle-casing pass rewrote an ordinary verb: "every
map feels bad" became "every map Feels bad", reading as a reference to a
Mexican player who was never mentioned. The collision list is built from the
system dictionary, which carries base forms only — "feel" is in it, "feels" is
not — so every inflected form of every word-handle slipped through.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import editorial as ed  # noqa: E402
from substance import lacks_substance, repair_quote_words  # noqa: E402

ARDIIS_TRANSCRIPT = ("the outlaw is ruined this game though. What they've done "
                     "with the Outlaw is ruin the game. Someone got paid to "
                     "add the outload. a guy like Brock who only uses Odin "
                     "gets MVP. Does Brock get a MVP trophy")
TENZ_TRANSCRIPT = ("I think Neon would be balanced if they removed the "
                   "movement speed on the all. that ult does a lot of damage "
                   "and the ultimate is broken")
JOHNQT_TRANSCRIPT = ("good luck to Casey and him and Champs. KC looked good "
                     "this split honestly")


# ------------------------------------------------------- 1. the Outlaw


def test_outload_becomes_outlaw():
    """He says 'outlaw' seven times in the same rant, then once as garble."""
    out, changes = repair_quote_words(
        "got paid to add the outload to this game, though.", ARDIIS_TRANSCRIPT)
    assert "Outlaw" in out
    assert "outload" not in out.lower()
    assert changes


def test_the_repair_is_reported_not_silent():
    _, changes = repair_quote_words("add the outload", ARDIIS_TRANSCRIPT)
    assert any("outload" in c for c in changes)


# ---------------------------------------------------------- 2. the ult


def test_the_all_becomes_the_ult():
    """TenZ said 'ult'. 'the all' is not a thing in this game."""
    out, changes = repair_quote_words(
        "if they removed the movement speed on the all.", TENZ_TRANSCRIPT)
    assert "on the ult" in out
    assert changes


def test_the_all_is_left_alone_without_ability_context():
    """'all' is an ordinary word; only repair it near ability vocabulary."""
    out, changes = repair_quote_words(
        "he took the movement speed on the all", "a recipe for banana bread")
    assert "the ult" not in out
    assert changes == []


# ----------------------------------------------------------- 3. brawk


def test_brock_becomes_brawk():
    """The NRG player is brawk. The roster knew; the card did not use it."""
    out, changes = repair_quote_words(
        "a guy like Brock who only uses Odin gets MVP, bro?", ARDIIS_TRANSCRIPT)
    assert "brawk" in out
    assert "Brock" not in out
    assert changes


def test_brawk_is_already_in_the_roster():
    """No new data was needed — only the repair."""
    person = ed.find_person("brawk")
    assert person is not None
    assert person.flag_for_card() == "🇺🇸"


def test_an_unrelated_brock_is_left_alone():
    out, changes = repair_quote_words("a guy like Brock from accounting", "")
    assert "brawk" not in out
    assert changes == []


# -------------------------------------------------------------- 4. KC


def test_casey_becomes_kc():
    """Karmine Corp. johnqt says KC outright elsewhere in the same stream."""
    out, changes = repair_quote_words(
        "good luck to Casey and him and Champs.", JOHNQT_TRANSCRIPT)
    assert "KC" in out
    assert "Casey" not in out


def test_casey_without_corroboration_stands():
    out, changes = repair_quote_words("Casey is my sister", "")
    assert "Casey" in out
    assert changes == []


# ------------------------------------------------- 5. the wrong-context card


def test_a_sentence_with_its_verb_missing_is_held():
    """'I need to, two weeks bro' — mid-round tilt, not a considered take."""
    held, why = lacks_substance(
        "I'm the best player this game, but like I need to, two weeks bro.",
        "on needing a break from VALORANT")
    assert held, "the editor called this one 'wrong context'"
    assert "parse" in why or "words were lost" in why


@pytest.mark.parametrize("quote", [
    "I need to get better at this map before Champions honestly.",
    "They have to nerf that agent or nobody plays anything else.",
    "I'm going to try to do more vod reviews during Champions this year.",
])
def test_ordinary_speech_with_need_or_have_survives(quote):
    held, why = lacks_substance(quote, "on his plans for the season")
    assert not held, f"held normal speech: {why}"


# ------------------------------------------------------ 6. the casing bug


def test_the_composer_applies_quote_repairs_end_to_end():
    """Through compose_card(), not the helper — the wiring is the bug risk.

    An earlier version of these tests called repair_quote_words() directly and
    PASSED with the composer's call removed, because nothing exercised the
    path the pipeline actually walks.
    """
    card = ed.compose_card(
        speaker="ardiis",
        lead_in="on Riot adding the Outlaw",
        quote="Someone got paid to add the outload to this game, though.",
        full_transcript=ARDIIS_TRANSCRIPT,
        speaker_confident=True,
    )
    assert "Outlaw" in card.text
    assert "outload" not in card.text.lower()
    assert any("outload" in c for c in card.corrections)


def test_the_composer_fixes_the_ult_typo():
    card = ed.compose_card(
        speaker="tenz",
        lead_in="on how he would fix Neon",
        quote="I think Neon would be balanced if they removed the movement "
              "speed on the all.",
        full_transcript=TENZ_TRANSCRIPT,
        speaker_confident=True,
    )
    assert "on the ult" in card.text


def test_the_composer_fixes_brock_and_casey():
    card = ed.compose_card(
        speaker="ardiis",
        lead_in="on the Odin meta",
        quote="do you think it's normal that a guy like Brock who only uses "
              "Odin gets MVP, bro?",
        full_transcript=ARDIIS_TRANSCRIPT,
        speaker_confident=True,
    )
    assert "brawk" in card.text and "Brock" not in card.text

    card = ed.compose_card(
        speaker="johnqtcs",
        lead_in="on N4RRATE moving to Europe",
        quote="Happy for him, good luck to Casey and him and Champs.",
        full_transcript=JOHNQT_TRANSCRIPT,
        speaker_confident=True,
    )
    assert "KC" in card.text and "Casey" not in card.text


def test_an_ordinary_verb_is_not_cased_into_a_player_handle():
    """THE bug: a player is handled 'Feels', so 'feels' was capitalised."""
    card = ed.compose_card(
        speaker="ardiis",
        lead_in="on the current map pool quality",
        quote="every map feels like a bad, bro. Like, this feels genuinely bad.",
        speaker_confident=True,
    )
    assert "Feels" not in card.text, "an ordinary verb was cased as a handle"
    assert "feels" in card.text


def test_slim_image_vendors_every_observed_common_word_handle():
    # python:3.11-slim has no /usr/share/dict/words. These must not depend on
    # the host dictionary or production rewrites prose as player handles.
    for word in ("you", "who", "soon", "ever", "never", "armor", "sick", "dark"):
        assert word in ed._MANUAL_WORD_HANDLES


def test_reported_you_and_soon_casing_stays_ordinary():
    fifa = ed.apply_casing(
        "The problem with FIFA is every time you play, you get to a point."
    )
    tempo = ed.apply_casing(
        "Bang is just, as soon as he hits that TP, he knows it's over."
    )
    assert "YoU" not in fifa and "you" in fifa
    assert "SoOn" not in tempo and "soon" in tempo


@pytest.mark.parametrize("plain", [
    "Have you ever played that?",
    "I never want to play armor again.",
    "That clutch was sick and the room was dark.",
])
def test_other_observed_word_handles_do_not_hijack_prose(plain):
    out = ed.apply_casing(plain)
    for wrong in ("EveR", "NeveR", "ArMor", "SicK", "DarK"):
        assert wrong not in out


@pytest.mark.parametrize("plain", [
    "Do you know who joined the team?",
    "Have you ever played for a team?",
    "As soon as he joined the roster, they changed roles.",
    "Will this player ever join the team?",
    "You never know who the next player will be.",
])
def test_nearby_team_words_do_not_turn_grammar_into_player_handles(plain):
    out = ed.apply_casing(plain)
    for wrong in ("YoU", "Who", "EveR", "SoOn", "Will", "NeveR"):
        # Sentence-initial capitalization is ordinary prose, so only compare
        # internal stylized/canonical substitutions against the original text.
        if wrong == plain.split()[0].rstrip("?,."):
            continue
        assert wrong not in out, (plain, out)


@pytest.mark.parametrize("plain,expected", [
    ("the player named sick joined", "The player named SicK joined"),
    ("the player called key won", "The player called KEY won"),
    ("a coach named life spoke", "A coach named Life spoke"),
])
def test_explicitly_named_word_handles_are_cased(plain, expected):
    assert expected in ed.apply_casing(plain)


def test_common_word_handle_still_cases_in_clear_name_context():
    assert ed.apply_casing("sick joined the roster").startswith("SicK joined")


def test_inflected_word_handles_are_in_the_collision_set():
    """The system dictionary has 'feel', not 'feels'.

    Without stemming, every plural and verb form of every word-handle slipped
    through the collision check.
    """
    words = ed._handles_that_are_words()
    assert "feels" in words


def test_a_real_handle_that_is_not_english_still_cases():
    """The fix must not stop the desk casing genuine handles."""
    words = ed._handles_that_are_words()
    assert "aspas" not in words
    assert "tenz" not in words


def test_the_collision_set_did_not_swallow_the_roster():
    """A guard: if this ever matches most of the roster, casing is dead."""
    words = ed._handles_that_are_words()
    players = ed.load_roster().get("players", [])
    assert len(words) < len(players) * 0.5


def test_named_player_handles_excludes_ordinary_grammar():
    text = (
        "FNS praised TenZ. Do you know who joined the team? "
        "As soon as you ever know, tell me."
    )
    assert ed.named_player_handles(text) == {"FNS", "TenZ"}


def test_named_player_handles_excludes_non_player_roles():
    assert ed.named_player_handles("Sliggy praised TenZ on stream") == {"TenZ"}


@pytest.mark.parametrize("role", [
    "player", "sub", "stand-in", "inactive", "loan",
    "streamer / former duelist", "streamer / former igl",
])
def test_competitive_player_statuses_remain_player_entries(role):
    assert ed.is_player_entry({"role": role})


@pytest.mark.parametrize("role", [
    "coach", "assistant coach", "analyst", "analyst / caster",
    "manager", "owner", "staff", "performance coach",
    "coach / caster / streamer", "former coach", "player manager",
    "player relations manager", "player development coach",
])
def test_explicit_non_player_roles_are_excluded(role):
    assert not ed.is_player_entry({"role": role})


def test_bundled_fallback_roster_keeps_non_player_roles(tmp_path, monkeypatch):
    ed.load_roster.cache_clear()
    monkeypatch.setattr(ed, "CONFIG_DIR", tmp_path)
    try:
        assert ed.named_player_handles(
            "Sliggy praised TenZ on stream"
        ) == {"TenZ"}
    finally:
        ed.load_roster.cache_clear()


def test_bundled_fallback_retains_roles_from_every_roster_source(
        tmp_path, monkeypatch):
    ed.load_roster.cache_clear()
    monkeypatch.setattr(ed, "CONFIG_DIR", tmp_path)
    try:
        roster = {
            p.get("handle", "").casefold(): p
            for p in ed.load_roster().get("players", [])
        }
        assert ed.is_player_entry(roster["wenty"]) is False
        assert ed.is_player_entry(roster["mini"]) is False
        assert ed.is_player_entry(roster["tenz"]) is True
    finally:
        ed.load_roster.cache_clear()


def test_bundled_role_fills_an_incomplete_external_record(tmp_path, monkeypatch):
    (tmp_path / "roster.json").write_text(json.dumps({
        "players": [{
            "handle": "Sliggy",
            "flag_verified": True,
            "aliases": ["sliggy"],
        }],
        "teams": {},
    }))
    ed.load_roster.cache_clear()
    monkeypatch.setattr(ed, "CONFIG_DIR", tmp_path)
    try:
        assert ed.named_player_handles(
            "Sliggy praised TenZ on stream"
        ) == {"TenZ"}
    finally:
        ed.load_roster.cache_clear()


def test_named_player_handles_keeps_a_word_handle_in_clear_name_context():
    assert ed.named_player_handles("The player named SicK joined") == {"SicK"}
