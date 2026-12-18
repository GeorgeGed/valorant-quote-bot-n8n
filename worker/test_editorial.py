"""Tests for the code-enforced editorial rules (RULES_ANNOTATED).

Every rule here is a guarantee, not a request. The tests below encode the
specific failures that produced each rule — a wrong flag on Sentinels, a quote
that swallowed an interviewer's question, "take care" becoming Carpe.

Run: python -m pytest worker/test_editorial.py -v
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import editorial as ed  # noqa: E402

ROSTER_PRESENT = (ed.CONFIG_DIR / "roster.json").exists()
needs_roster = pytest.mark.skipif(not ROSTER_PRESENT, reason="roster.json not available")


def test_empty_editorial_config_dir_uses_the_safe_default(tmp_path, monkeypatch):
    (tmp_path / "roster.json").write_text(json.dumps({
        "players": [{"handle": "InjectedName", "verified": True}],
        "teams": {},
    }))
    try:
        with monkeypatch.context() as isolated:
            isolated.chdir(tmp_path)
            isolated.setenv("EDITORIAL_CONFIG_DIR", "")
            importlib.reload(ed)
            assert ed.CONFIG_DIR == Path.home() / "quotes-pipeline" / "config"
    finally:
        importlib.reload(ed)


# --------------------------------------------------------------------- flags


@needs_roster
def test_flag_emitted_only_when_individually_confirmed():
    """The rule kept above all others: no flag beats a guessed one."""
    fns = ed.find_person("FNS")
    assert fns is not None
    assert fns.flag_verified is True
    assert fns.flag_for_card() == "🇨🇦"


def test_unverified_nationality_yields_no_flag():
    person = ed.Person(handle="Someone", flag="🇺🇸", flag_verified=False, team=None)
    assert person.flag_for_card() == ""


@needs_roster
def test_unknown_name_is_never_resolved_to_a_near_match():
    """'tarik' is not on this roster. It must not become the closest handle."""
    assert ed.find_person("notarealplayer") is None
    assert ed.find_person("") is None


@needs_roster
def test_alias_resolves_to_canonical_handle():
    assert ed.find_person("fns").handle == "FNS"
    assert ed.find_person("f n s").handle == "FNS"


@needs_roster
def test_card_for_unrostered_speaker_ships_without_a_flag_and_flags_verify():
    card = ed.compose_card(
        speaker="SomeoneNotOnRoster",
        lead_in="a topic",
        quote="This is a long enough quote to survive the beat splitter cleanly.",
        is_own_stream=True,
    )
    assert card.flag == ""
    assert any("roster.json" in v for v in card.verify)


# ------------------------------------------------------------------- speaker


def test_quote_crossing_a_speaker_turn_is_blocked():
    """The rule most likely to save you from a libel-shaped mistake.

    Every word is present and in order, so the verbatim guard cannot see this.
    """
    card = ed.compose_card(
        speaker="FNS",
        lead_in="the roster move",
        quote="I think we played well. >> So what happened in the second half?",
        is_own_stream=True,
    )
    assert "crosses_speaker_turn" in card.blocks
    assert card.postable is False


def test_unconfident_speaker_becomes_unknown_not_a_guess():
    card = ed.compose_card(
        speaker="FNS",
        lead_in="a topic",
        quote="Some words that were definitely said by somebody in the room.",
        is_own_stream=True,
        speaker_confident=False,
    )
    assert card.speaker == "UNKNOWN"
    assert card.flag == ""
    assert any("do not post" in v.lower() for v in card.verify)


# ------------------------------------------------------------------- lead-in


def test_lead_in_over_twelve_words_is_rejected():
    ok, reason = ed.validate_lead_in(
        "why NRG keep changing their comps after losing the first seed in playoffs"
    )
    assert ok is False
    assert "12" in reason


def test_lead_in_at_the_ceiling_is_accepted():
    ok, _ = ed.validate_lead_in("a b c d e f g h i j k l")
    assert ok is True


def test_vague_lead_in_is_rejected():
    ok, reason = ed.validate_lead_in("talks about the season")
    assert ok is False
    assert "vague" in reason


def test_short_precise_lead_in_passes():
    ok, _ = ed.validate_lead_in("why NRG keep changing comps")
    assert ok is True


@pytest.mark.parametrize(("speaker", "lead_in", "expected"), [
    ("ardiis", "Ardiis on the gap between his and viewers' skill levels",
     "the gap between his and viewers' skill levels"),
    ("shanks_ttv", "Shanks on team coordination issues",
     "team coordination issues"),
    ("shahzam", "Shahzam on teammate's gameplay decisions",
     "teammate's gameplay decisions"),
])
@needs_roster
def test_lead_in_drops_a_redundant_speaker_prefix(speaker, lead_in, expected):
    card = ed.compose_card(
        speaker=speaker,
        lead_in=lead_in,
        quote="This is a long enough quote to test the published header safely.",
        is_own_stream=True,
    )
    assert card.lead_in == expected
    assert f" on {speaker.split('_')[0]} on " not in card.text.lower()


# -------------------------------------------------------------------- filler


def test_filler_and_discourse_markers_are_stripped():
    out = ed.strip_filler("uh I mean we obviously played you know badly")
    assert "uh" not in out.split()
    assert "I mean" not in out
    assert "you know" not in out
    assert "played" in out and "badly" in out


def test_stance_markers_are_kept():
    """'actually' and 'obviously' carry meaning — removing them rewords.

    The approved card reads "Does anyone actually think VARREL is a bad team?"
    Dropping 'actually' changes the sentence, so these are never stripped.
    """
    out = ed.strip_filler("does anyone actually think VARREL is a bad team")
    assert "actually" in out
    assert "obviously" in ed.strip_filler("we obviously played badly")


def test_single_word_stutters_are_kept_so_the_auditor_still_matches():
    """Stutters used to be collapsed here, and it cost whole cards.

    audit.py compares the card against its transcript span token for token and
    deliberately keeps repeated words ("repetition is evidence, not filler").
    Collapsing "every, every" to "every," made the card stop matching its own
    transcript, so the auditor rejected it outright — three of nine cards on
    13 October 2026, including johnqt's "I'm leaving the game before the game
    leaves me". The two sides have to agree on what verbatim means, and the
    auditor is the one protecting against fabrication, so the composer yields.
    """
    assert ed.strip_filler("the the practices were bad") == "the the practices were bad"
    assert ed.strip_filler("I I think so") == "I I think so"


def test_mirrored_filler_phrases_are_still_stripped():
    """What audit.drop_filler_phrases mirrors may still go: it expects it."""
    assert "you know" not in ed.strip_filler("it was close, you know, really close")
    assert "i mean" not in ed.strip_filler("i mean they played well").lower()


def test_a_dropped_tag_question_leaves_a_statement_not_a_question():
    """marteen, 18 Dec 2026: "we made the first Masters for them even, you know?" printed as
    "for them even?". The question mark was the tag's; the sentence is a statement."""
    out = ed.strip_filler("we made the first Masters for them even, you know? And they just left")
    assert out == "we made the first Masters for them even. And they just left"
    assert ed.strip_filler("they don't respect the players at all, you know?") == (
        "they don't respect the players at all.")
    # A comma-less "you know" is not a tag and keeps the old behaviour.
    assert "?" not in ed.strip_filler("it was close, you know, really close")


def test_meaningful_repetition_is_not_a_stutter():
    """'had had' and deliberate repeats must survive — this is verbatim text."""
    out = ed.strip_filler("we win this we win the series")
    assert out.count("we win") == 2


# ------------------------------------------------------------------- lexicon


def test_always_lexicon_repairs_non_english_manglings():
    out, corrections = ed.apply_lexicon("he went ice box with kayo", "")
    assert "Icebox" in out
    assert "KAY/O" in out
    assert len(corrections) == 2


def test_if_confirmed_lexicon_requires_proof_in_the_same_transcript():
    """'Cloak' only becomes 'Clove' when the transcript proves the subject."""
    without, corr_a = ed.apply_lexicon("he picked cloak there", "no mention of the agent")
    assert "cloak" in without.lower() and "Clove" not in without
    assert corr_a == []

    with_proof, corr_b = ed.apply_lexicon(
        "he picked cloak there", "earlier he said Clove is broken right now"
    )
    assert "Clove" in with_proof
    assert any("confirmed" in c for c in corr_b)


def test_ordinary_english_is_not_rewritten_without_proof():
    out, _ = ed.apply_lexicon("the sky was clear and we had to raise our level", "")
    assert "Skye" not in out
    assert "Raze" not in out


# -------------------------------------------------------------------- casing


@needs_roster
def test_team_shorthand_is_cased_but_never_expanded():
    """Whether a speaker says PRX or Paper Rex is his wording."""
    out = ed.apply_casing("everyone is a prx fan these days")
    assert "PRX" in out
    assert "Paper Rex" not in out


def test_sentence_casing_capitalises_each_sentence():
    out = ed.apply_casing("we played badly. it was our fault.")
    assert out.startswith("We played")
    assert "It was our fault" in out


# -------------------------------------------------------------------- credit


def test_clip_channels_get_no_credit():
    """A clip channel re-cut a broadcast the speaker was already making."""
    for channel in ("AloneVal", "ValoCook", "News Valorant"):
        assert ed.credit_for(channel) is None, channel


def test_own_stream_gets_no_credit():
    assert ed.credit_for("anything", is_own_stream=True) is None


def test_real_outlet_gets_its_handle():
    assert ed.credit_for("Sheep Esports") == "@SheepEsports"


def test_unmapped_outlet_produces_a_visible_placeholder():
    """The credit is a thing you fill in, not forget."""
    out = ed.credit_for("Hotspawn")
    assert out is not None and "CREDIT NEEDED" in out


# ---------------------------------------------------------- esports notation


@pytest.mark.parametrize(
    "spoken,expected",
    [
        ("a fast two-o", "a fast 2-0"),
        ("a fast two - o", "a fast 2-0"),
        ("they went two nil", "they went 2-0"),
        ("lost 2 - 1 today", "lost 2-1 today"),
        ("won three one", "won three one"),  # ambiguous, left alone
    ],
)
def test_scorelines_use_esports_notation(spoken, expected):
    """Casters say 'two-o'; esports copy writes 2-0. Notation, not wording."""
    out, _ = ed.normalize_scorelines(spoken)
    assert out == expected


def test_scoreline_corrections_are_logged():
    _, corrections = ed.normalize_scorelines("a fast two-o")
    assert any("2-0" in c for c in corrections)


# ------------------------------------------------------------- team flags


@needs_roster
def test_team_flags_come_from_the_roster():
    """VARREL is a Yokohama org, so it flies 🇯🇵 despite a Korean roster —
    the flag belongs to the organisation."""
    assert ed.team_flag("VARREL") == "🇯🇵"
    assert ed.team_flag("PRX") == "🇸🇬"
    assert ed.team_flag("Paper Rex") == "🇸🇬"
    assert ed.team_flag("Sentinels") == "🇺🇸"
    assert ed.team_flag("NotATeam") == ""


@needs_roster
def test_lead_in_teams_are_flagged():
    out, notes, _ = ed.annotate_teams_with_flags("his prediction for PRX vs VARREL")
    assert "PRX 🇸🇬" in out
    assert "VARREL 🇯🇵" in out
    assert notes == []


@needs_roster
def test_a_team_is_not_double_flagged():
    out, _, _ = ed.annotate_teams_with_flags("PRX 🇸🇬 vs VARREL")
    assert out.count("🇸🇬") == 1


@needs_roster
def test_org_suffix_is_flagged_once_at_the_end():
    """'Gen.G Esports' takes one flag after the full org name.

    Regression: matching the short form first put the flag mid-phrase
    ('Gen.G 🇰🇷 Esports') and could flag the same org twice.
    """
    out, _, _ = ed.annotate_teams_with_flags("T1's chances against Gen.G Esports")
    assert "Gen.G Esports 🇰🇷" in out
    assert "Gen.G 🇰🇷 Esports" not in out
    assert out.count("🇰🇷") == 2  # T1 and Gen.G, one each


def test_bare_digits_only_become_a_scoreline_in_context():
    """'take it 2 1' is a score; 'I have 2 3 things to say' is not.

    Regression: an unbounded rule rewrote any two adjacent small numbers.
    """
    assert "2-1" in ed.normalize_scorelines("take it 2 1")[0]
    assert "13-11" in ed.normalize_scorelines("they won 13 11 on Lotus")[0]
    assert "2-3" not in ed.normalize_scorelines("I have 2 3 things to say")[0]


# ------------------------------------------------------------ closing line


def test_closer_is_optional():
    ok, _ = ed.validate_closer("")
    assert ok


def test_approved_closers_pass():
    """The two shapes the editor approved: a question, and a dry aside."""
    assert ed.validate_closer("Will they bounce back for Champions 🏆?")[0]
    assert ed.validate_closer("Poor Secret...")[0]


def test_closer_may_not_state_news():
    """The account can wonder; it cannot claim. A closer is not reporting."""
    ok, why = ed.validate_closer("Sentinels have confirmed the signing today")
    assert not ok and "news" in why


def test_closer_has_a_length_ceiling():
    ok, why = ed.validate_closer(" ".join(["word"] * 20))
    assert not ok and "max 14" in why


@needs_roster
def test_cards_end_on_the_speakers_words():
    """The editor asked for quotes only — no closing line in the account voice."""
    card = ed.compose_card(
        speaker="FNS",
        lead_in="Paper Rex being humbled pre-Champions",
        quote="You just get humbled sometimes. Better to do it now.",
        is_own_stream=True,
        closer="Will they bounce back for Champions 🏆?",
    )
    assert "Champions 🏆?" not in card.text
    assert card.closer == ""
    assert card.text.rstrip().endswith('"')


@needs_roster
def test_closer_still_works_when_explicitly_enabled():
    """The machinery is retained behind a flag, not deleted."""
    card = ed.compose_card(
        speaker="FNS",
        lead_in="Paper Rex being humbled pre-Champions",
        quote="You just get humbled sometimes. Better to do it now.",
        is_own_stream=True,
        closer="Will they bounce back for Champions 🏆?",
        allow_closer=True,
    )
    assert card.text.rstrip().endswith("Will they bounce back for Champions 🏆?")


@needs_roster
def test_a_rejected_closer_is_dropped_not_printed():
    """A bad closer must not reach the card — it goes to Verify instead."""
    card = ed.compose_card(
        speaker="FNS",
        lead_in="roster news",
        quote="I think they are good",
        is_own_stream=True,
        closer="Sentinels have confirmed the signing today",
        allow_closer=True,
    )
    assert "confirmed" not in card.text
    assert any("closer" in v for v in card.verify)


@needs_roster
def test_teams_inside_the_quote_are_flagged():
    """The approved card flags VARREL inside the quote body itself."""
    card = ed.compose_card(
        speaker="FNS",
        lead_in="the loss not being alarming",
        quote="Does anyone actually think VARREL is a bad team?",
        is_own_stream=True,
    )
    assert "VARREL 🇯🇵" in card.quote


@needs_roster
def test_a_team_is_flagged_once_per_card():
    """A team flagged in the lead-in is not flagged again in the quote."""
    card = ed.compose_card(
        speaker="FNS",
        lead_in="PRX's loss to VARREL not being alarming",
        quote="Does anyone actually think VARREL is a bad team?",
        is_own_stream=True,
    )
    assert card.text.count("🇯🇵") == 1


# --------------------------------------------------------- team name repair


@needs_roster
@pytest.mark.parametrize(
    "mangled,expected",
    [
        ("I know Varyl's good", "VARREL"),
        ("that's the paper x way", "PRX"),
        ("Veril played well", "VARREL"),
    ],
)
def test_caption_mangled_team_names_are_repaired(mangled, expected):
    out, corrections = ed.repair_team_names(mangled)
    assert expected in out
    assert corrections


@needs_roster
@pytest.mark.parametrize(
    "mangled,expected",
    [
        ("Digizine on paper is looking better", "dgzin"),
        ("he has more kills than Ospas", "aspas"),
        ("Zekin popped off", "zekken"),
        ("Mazzino with the clutch", "Mazino"),
        ("Zexi has been inconsistent", "Zexie"),
        ("Jogamo went crazy", "jawgemo"),
    ],
)
def test_caption_mangled_player_names_are_repaired(mangled, expected):
    """These forms are not English and not another player, so they repair."""
    out, corrections = ed.repair_player_names(mangled)
    assert expected in out
    assert corrections


@needs_roster
def test_roster_casing_survives_repair():
    """f0rsakeN keeps its own spelling — the roster owns the form."""
    out, _ = ed.repair_player_names("forsaken was insane")
    assert "f0rsakeN" in out


@needs_roster
def test_ambiguous_player_name_needs_corroboration():
    """'David' and 'Foxy' are real words and real names in their own right.

    Writing a player's handle where the speaker used an ordinary word is a
    fabrication that survives a verbatim check — every word really was spoken,
    only the meaning changed. So these need the canonical name to appear
    elsewhere in the stream first.
    """
    plain, fixes = ed.repair_player_names("David is a fantastic Chamber")
    assert plain == "David is a fantastic Chamber" and fixes == []

    fixed, fixes = ed.repair_player_names(
        "David is a fantastic Chamber", "d4v41 has been popping off all series"
    )
    assert "d4v41" in fixed and fixes


@needs_roster
@pytest.mark.parametrize(
    "sentence",
    [
        "I could come back later",
        "that was less impressive",
        "he was shy about it",
    ],
)
def test_repair_never_rewrites_ordinary_english(sentence):
    out, fixes = ed.repair_player_names(sentence, "")
    assert out == sentence and fixes == []


@needs_roster
def test_a_hyphenated_word_is_not_half_a_team_name():
    """'low-key' must not become 'low-KEY'.

    KEY is a real BBL player, and \\b treats a hyphen as a word boundary, so
    the handle matched inside an ordinary hyphenated word. The card shipped
    "first seed in regions is bait, low-KEY" — a player reference the speaker
    never made.
    """
    assert "low-key" in ed.apply_casing("first seed in regions is bait, low-key.")
    assert "low-key" in ed.apply_casing("he went low-key crazy that round")
    # The real player still cases correctly when used as a name.
    assert "KEY" in ed.apply_casing("key is playing well for BBL")


@needs_roster
def test_spoken_team_shorthand_is_repaired():
    """'100thies' is how the captions hear '100 Thieves'."""
    out, fixes = ed.repair_team_names(
        "I think 100thies is unbelievable", "100 Thieves are playing well"
    )
    assert "100T" in out and fixes


@needs_roster
def test_transcription_punctuation_debris_is_cleaned():
    """"we beat them,?" is an artifact, not something the speaker said.

    A comma the speaker never paused on colliding with an inferred question
    mark. The words are right; the punctuation is debris, and a card must not
    ship it. The auditor still verifies every word, so this cannot hide a
    dropped or altered word.
    """
    card = ed.compose_card(
        speaker="JoshRT",
        lead_in="his favorite opponent to face",
        quote="I think it's been fun playing against Sentinels, mainly because we beat them,?",
        full_transcript="I think it's been fun playing against Sentinels mainly because we beat them",
    )
    assert ",?" not in card.text
    assert "we beat them?" in card.text or "we beat them" in card.text


@needs_roster
def test_handles_that_are_words_need_name_context():
    """'Less' is a player AND an ordinary word.

    Casing it on sight turns "he played less matches" into "he played Less
    matches", inventing a player reference the speaker never made. It is only
    cased where the sentence uses it like a name.
    """
    assert "played less matches" in ed.apply_casing("he played less matches than him")
    assert ed.apply_casing("less popped off").startswith("Less")


@needs_roster
def test_split_is_only_a_map_in_map_context():
    """'this split' is a season; 'on Split' is a map."""
    assert "on Split" in ed.apply_casing("they won on split")
    assert "This split" in ed.apply_casing("this split was rough")


@needs_roster
def test_corrections_are_not_logged_twice():
    """A repair applying to both quote and lead-in is reported once."""
    card = ed.compose_card(
        speaker="FNS",
        lead_in="Digizine versus Ospas this year",
        quote="Digizine on paper is looking better than Ospas",
        is_own_stream=True,
    )
    assert len(card.corrections) == len(set(card.corrections))


@needs_roster
def test_a_speakers_own_shorthand_is_never_expanded():
    """Whether he said PRX or Paper Rex is his wording."""
    out, _ = ed.repair_team_names("everyone is a PRX fan")
    assert "PRX" in out and "Paper Rex" not in out
    out2, _ = ed.repair_team_names("everyone is a Paper Rex fan")
    assert "Paper Rex" in out2


def test_every_monitored_streamer_resolves_with_a_flag():
    """A card for any streamer on the roster must carry a verified flag.

    Five of the nine were absent from the pro-roster asset (it is built from
    active competitive rosters, so streamers and retired players fall out) and
    one was present but unverified. Their cards shipped flagless.
    """
    for handle in (
        "FNS", "TenZ", "tarik", "Sliggy", "Marved",
        "Shanks", "Subroza", "sinatraa", "aceu",
    ):
        person = ed.find_person(handle)
        assert person is not None, f"{handle} is not in the roster"
        assert person.flag_for_card(), f"{handle} has no verified flag"


def test_tracked_supplement_resolves_tenz_without_external_roster(
        tmp_path, monkeypatch):
    monkeypatch.setattr(ed, "CONFIG_DIR", tmp_path / "missing-config")
    ed.load_roster.cache_clear()
    ed.find_person.cache_clear()
    try:
        tenz = ed.find_person("tenz")
        assert tenz is not None and tenz.flag_for_card() == "🇨🇦"
        assert ed.display_handle(tenz.handle) == "TenZ"
        supplement_path = Path(ed.__file__).with_name("roster_supplement.json")
        supplement = json.loads(supplement_path.read_text())
        assert all(
            row.get("handle", "").lower() != "thinkingmansvalo"
            for row in supplement["players"]
        )
    finally:
        ed.load_roster.cache_clear()
        ed.find_person.cache_clear()


def test_supplement_never_overrides_the_source_roster():
    """The pro-roster asset wins wherever it has verified data."""
    fns = ed.find_person("FNS")
    assert fns is not None and fns.flag == "🇨🇦"


def test_subroza_flag_follows_self_identification():
    """Liquipedia says Canadian/Moroccan; his own X handle flies 🇲🇦."""
    person = ed.find_person("Subroza")
    assert person is not None and person.flag_for_card() == "🇲🇦"


@needs_roster
def test_ambiguous_mangling_needs_corroboration():
    """'barrel's' is ordinary English as well as a VARREL mangling.

    It is only repaired when the stream demonstrably discussed VARREL. Without
    that evidence the speaker's word stands — inventing a team name where none
    was said is the failure that still passes a verbatim check.
    """
    assert "Barrel's" in ed.repair_team_names("Barrel's a good team")[0]
    fixed, _ = ed.repair_team_names(
        "Barrel's a good team", "we just played VARREL and they owned us"
    )
    assert "VARREL's" in fixed
    plain, fixes = ed.repair_team_names("roll the barrel's contents", "no teams here")
    assert plain == "roll the barrel's contents" and fixes == []


def test_agent_and_region_names_are_not_flagged():
    """Agents and regions are vocabulary, not roster people."""
    assert ed.unknown_capitalised_names("I think Chamber and Sage are strong") == []
    assert ed.unknown_capitalised_names("watching EMEA and Pacific this year") == []


def test_an_unknown_person_name_is_still_flagged():
    assert "Jasonn" in ed.unknown_capitalised_names("I think Jasonn played well")


@needs_roster
def test_varrel_keeps_its_roster_casing_not_its_alias():
    """The roster lists the alias 'Varrel'; the org's own name is VARREL."""
    out = ed.apply_casing("varrel played well")
    assert "VARREL" in out


@needs_roster
def test_full_card_applies_notation_names_and_flags_together():
    card = ed.compose_card(
        speaker="FNS",
        lead_in="admitting his prediction for PRX vs VARREL",
        quote="Honestly, I thought this was going to be a fast two -o, but I know Varyl's good.",
        is_own_stream=True,
    )
    # Flags go on the BYLINE and inside the QUOTE — never in the lead-in.
    # The editor's own published cards are plain there:
    #     🎙️ FNS 🇨🇦 on who wins Champions 🏆:
    #     🎙️ Shanks 🇨🇦 on pro players retiring from ranked:
    # This test previously asserted the opposite and pinned a house-style
    # violation: 23 of 34 clip cards read "on whether players hesitate to
    # join Sentinels 🇺🇸". It also flagged the ordinary word "who", which is
    # a real roster handle.
    assert "on admitting his prediction for PRX vs VARREL:" in card.text
    assert "PRX 🇸🇬" not in card.text, "no flags in the lead-in"
    assert "VARREL 🇯🇵" in card.text, "the quote body still gets flags"
    assert "2-0" in card.text
    assert "two -o" not in card.text
    assert "Varyl" not in card.text
    assert card.postable


def test_the_lead_in_never_carries_a_flag():
    """The house style, pinned so a roster change cannot reopen it."""
    import re
    for lead in ("who's responsible for MIBR's season",
                 "whether players hesitate to join Sentinels",
                 "who wins Champions",
                 "LOUD destroying G2"):
        card = ed.compose_card(speaker="FNS", lead_in=lead,
                               quote="They have been the best team all year.",
                               is_own_stream=True)
        head = card.text.split("\n", 1)[0]
        subject = head.split(" on ", 1)[1] if " on " in head else head
        assert not re.search(r"[\U0001F1E6-\U0001F1FF]{2}", subject), \
            f"flag leaked into the lead-in: {head}"


# -------------------------------------------------------------- hard blocks


@pytest.mark.parametrize(
    "text,expected",
    [
        ("I've already cried about it this week", "mental_health"),
        ("I was really depressed last split", "mental_health"),
        ("in scrims we looked completely lost", "scrim"),
        ("he was hospitalised and played anyway", "family_faith_health"),
        ("they're getting off their ADHD medication", "medication_punchline"),
        ("chat is actual coma status today", "own_chat_insult"),
        ("that [ __ ] play cost us the round", "censored_midsentence"),
    ],
)
def test_hard_blocks_fire_independently_of_the_model(text, expected):
    assert expected in ed.scan_hard_blocks(text)


def test_ordinary_analysis_is_not_blocked():
    assert ed.scan_hard_blocks("we lost the eco round and it flipped the map") == []


def test_blocked_card_is_not_postable():
    card = ed.compose_card(
        speaker="FNS",
        lead_in="his season",
        quote="Honestly I was depressed for most of the split and it showed.",
        is_own_stream=True,
    )
    assert card.postable is False
    assert "mental_health" in card.blocks


# ---------------------------------------------------------------- card shape


def test_card_layout_matches_the_house_format():
    card = ed.compose_card(
        speaker="FNS",
        lead_in="the pivotal eco round",
        quote="This is one of those rounds. If we win this, we win the series.",
        is_own_stream=True,
    )
    lines = card.text.split("\n")
    assert lines[0].startswith("🎙️ FNS")
    assert lines[0].endswith("on the pivotal eco round:")
    assert card.text.count('"') == 2, "exactly one pair of quotation marks"
    assert "\n\n" in card.text, "beats are separated by blank lines"


def test_record_claims_are_routed_to_verify():
    card = ed.compose_card(
        speaker="FNS",
        lead_in="the streak",
        quote="That is the first time any team has done that in a final.",
        is_own_stream=True,
    )
    assert any("verify" in v.lower() or "claim" in v.lower() for v in card.verify)


@needs_roster
def test_client_detection():
    assert ed.is_client("Sentinels") is True
    assert ed.is_client("SEN") is True
    assert ed.is_client("Polymarket") is True
    assert ed.is_client("NRG") is False


def test_a_teams_own_word_is_not_an_unknown_name():
    """"100 Thieves" is in the roster and "Thieves" was not: seventeen cards on
    George's deck of 28 September 2026 carried "'Thieves' is not in roster.json"."""
    assert ed.unknown_capitalised_names(
        "Genuinely, 100 Thieves is probably the best team in the world") == []


def test_ordinary_words_capitalised_mid_line_are_not_names():
    """Whisper ends a sentence wherever the speaker pauses, so ordinary words arrive
    capitalised in mid-line: Bro, Tier, Holy, Act, Period, Spike and Rookie were all
    flagged as possible players on the same deck."""
    quotes = [
        "Best Phoenix in the world Period End of story And it's not even close",
        "Bro, I actually feel like this Act of Play to Abyss, like, 60 times, bro.",
        "I thought NRG was going to get owned Rookie mistake bro",
        "Everyone seems to think that their Neon player is spike Which they're not",
        "Dude, I got like, genuinely God can appear on their rosters.",
        "T1 have not played Summit.",
    ]
    for quote in quotes:
        assert ed.unknown_capitalised_names(quote) == [], quote


def test_a_real_surname_is_still_flagged():
    """The point of the note is the name nobody can confirm."""
    assert "Banks" in ed.unknown_capitalised_names(
        "Larry Banks might be the worst pro player I've ever played")


def test_game_words_are_not_names_on_the_15_october_deck():
    """Verbatim quote bodies from George's deck of 15 October 2026.

    That deck raised 14 of these notes across 13 cards and only 3 of them named
    anything real, so the note was on nine cards and worth reading on one. The
    worst of it was "Agent": all 25 agent CHARACTER names were vocabulary while
    the word agent itself was not, so three cards arguing about a character each
    asked George to confirm "Agent" against roster.json.

    Taken from the batch files, not from the paste:
    gs://polymarketval-quote-state/work/c-{subroza,johnqtcs,zellsis}-*.json
    """
    quotes = [
        # johnqt, Riot shipping a bad agent / refusing to buy its utility.
        "Who actually made this Agent The worst part they actually were testing"
        " it for months",
        "Honestly playing this Agent when I don't even want to play the game is"
        " like questionable Like He nades Why would I buy any of his utility",
        "This Agent is so Like actually It makes me so angry",
        # johnqt, eco rounds. "Ecos" is cleared by "eco", "Cause" by itself.
        "I hate playing Ecos Cause it's like Like next time every time I play"
        " Ecos I'm gonna just go and fight and just play like a moron",
        # subroza, Riot anti-cheat. He says AWP 46 times in the 14 October VOD.
        "Alright guys get up Get the AWP man, get the AWP I fucking hate that",
        # subroza, ranked becoming Op Simulator.
        "Those like Op Simulator walk around games like holy fuck I genuinely"
        " like want to go on my phone and watch Reels Like it's so boring",
        # zellsis, map pool and franchising.
        "Thoughts on the map change You like them Nope Bro this might this might",
        "Franchise was alright But I think 1 4 Team burn Unfortunate I think"
        " franchise could have been so good",
    ]
    for quote in quotes:
        assert ed.unknown_capitalised_names(quote) == [], quote


def test_the_names_a_reader_cannot_check_still_reach_a_human():
    """The same deck's one real catch, which the fix above must not swallow.

    subroza listing the lobby he had just loaded into: "It's a NoCom DC
    Quintree Thunderpik Just pick your poison brother". Three spellings nobody
    can confirm without looking them up, which is exactly what the note is for.
    """
    found = ed.unknown_capitalised_names(
        "It's a NoCom DC Quintree Thunderpik Just pick your poison brother")
    assert "NoCom" in found and "Quintree" in found and "Thunderpik" in found


def test_an_inflected_ordinary_word_is_still_ordinary():
    """One rule instead of a hand-written pair per plural.

    The list had grown eight of those pairs to work around exact matching, so
    every new plural shipped a note until somebody added it. These all pass on
    the stem alone.
    """
    for quote in [
        "I hate playing Ecos every time",          # eco
        "they were Droning the site",              # drone
        "he kept Ulting for no reason",            # ult
        "we lost all our Scrims this week",        # scrim
        "the Duelists are not pulling their weight",
        "Honestly I was Flashing myself",          # flash
        "throwing Mollies into the site",          # molly
    ]:
        assert ed.unknown_capitalised_names(quote) == [], quote


def test_a_short_unknown_is_not_cleared_by_a_two_letter_stem():
    """The stem has to be a word, not an accident of chopping a letter off.

    The vocabulary holds we, he, it, no, so, my, op, na and eu, so stemming
    without a length guard would clear any three-letter unknown ending in s.
    Three-letter handles are everywhere, so "Nas" must not be cleared by the
    region entry "na". The cost of the guard is that "Ops" keeps its note.
    """
    assert "Nas" in ed.unknown_capitalised_names("I played with Nas yesterday")
    assert "Jasonn" in ed.unknown_capitalised_names("I think Jasonn played well")


def test_a_team_that_does_not_exist_is_flagged_as_a_mangling():
    """Each of these shipped on a card as a team name no reader would recognise."""
    assert ed.detect_name_manglings("NRG maybe Piprek Maybe throw in G2 there")
    assert ed.detect_name_manglings("this is ADD's best shot for a CN team")
    assert ed.detect_name_manglings("foot can only beat up on bottom two teams")
    assert ed.detect_name_manglings("he is a great football player") == []


def test_oxy_and_crashies_survive_asr_in_a_player_list():
    """29 Oct 2026. FNS listed three players and only one carried a flag.

    The card read "the zekken's, the Oxi, the Crash's". zekken resolved because
    his roster entry lists ASR aliases; OXY and crashies carry `aliases: []`,
    so both resolved to nobody. George: "zekken is correct, but we're missing
    OXY, crashies".
    """
    sentence = "like the zekken's, the Oxi, the Crash's, those players will get slots"
    out, fixes = ed.repair_player_names(sentence, sentence)
    assert "OXY" in out and "crashies" in out
    assert any("oxi" in f for f in fixes) and any("crash's" in f for f in fixes)


def test_an_ordinary_crash_is_never_crashies():
    """Bare "crash" is deliberately not in the table: a crashed game must not
    become a player, a flag and a face. Only the possessive is repaired."""
    for innocent in ("the game crashed and the server crash was bad",
                     "that was a crash out",
                     "my client crashes every round"):
        out, fixes = ed.repair_player_names(innocent, innocent)
        assert out == innocent and fixes == []


def test_repaired_names_reach_the_model_candidate_list():
    """The repair is what puts them in front of the model.

    `annotate_players_with_flags` refuses a bare list position by design, so
    these two can only be flagged by the identification pass — and that pass
    only sees what `roster_reference` offers it. Before the repair the list
    held five names and neither of them.
    """
    raw = "like the zekken's, the Oxi, the Crash's, those players will get slots"
    repaired, _ = ed.repair_player_names(raw, raw)
    offered = {row["handle"] for row in ed.roster_reference(repaired)}
    assert {"OXY", "crashies"} <= offered


def test_lucho_is_lukxo():
    """29 Oct 2026, Sideshow on the LOUD exodus. George: "he's talking about
    lukxo". Unconditional, not corroborated: "lukxo" appears zero times in the
    32,792-word transcript, so a corroborated rule could never have fired."""
    out, fixes = ed.repair_player_names(
        "There was only a report 24 hours ago that Lucho said no to MIBR", "")
    assert "lukxo" in out
    assert any("lucho" in f for f in fixes)


def test_veno_is_verno():
    """29 Oct 2026, ardiis comparing free agents. George: "veno instead of
    verno". Unconditional: Verno 🇺🇸 is at edit distance 1 and nothing else is
    nearer than 2, and the card's own subject is MIBR, which is his team."""
    out, fixes = ed.repair_player_names(
        "i think you'd rather have brawk than veno, veno always has issues", "")
    assert "Verno" in out and "veno" not in out
    assert any("veno" in f for f in fixes)


def test_alias_spellings_get_repaired_not_silently_dropped():
    """29 Oct sweep. 95 verified players carry aliases the flag path never
    reads, and roster_name_forms silences the "not in roster.json" note for
    them — so an alias spelling shipped with no flag and no warning."""
    out, _ = ed.repair_player_names("a guy like Brock who only uses Odin gets MVP", "")
    assert "brawk" in out
    out, _ = ed.repair_player_names("Valen is leaving G2 apparently", "")
    assert "valyn" in out


def test_scuba_needs_corroboration_because_it_is_a_real_word():
    """skuba's own alias, but a streamer who went scuba diving must not
    acquire an American flag and another man's face."""
    out, _ = ed.repair_player_names("I went scuba diving last week", "I went scuba diving last week")
    assert "skuba" not in out
    out, _ = ed.repair_player_names(
        "scuba was popping off", "scuba was popping off and skuba is underrated")
    assert "skuba" in out


def test_a_team_code_inside_a_longer_name_is_not_flagged_mid_word():
    """18 Dec 2026: whisper's "GEN.G" came out as "GEN 🇰🇷.G" on a Sliggy card."""
    text, _notes, _flagged = ed.annotate_teams_with_flags(
        "Oh boy, we have another one here between T1, GEN.G.")
    assert "GEN 🇰🇷.G" not in text
    assert "T1 🇰🇷" in text


def test_a_pronoun_the_model_identified_gets_no_flag():
    """18 Dec 2026: "someone like myself 🇺🇸" on valyn's card."""
    text = "I think having someone like myself for a new team is really good."
    out, flagged = ed.annotate_identified_players(text, [("myself", "valyn", "🇺🇸")])
    assert out == text and not flagged
    out, _ = ed.annotate_identified_players("Valyn is the leader.", [("Valyn", "valyn", "🇺🇸")])
    assert out == "Valyn 🇺🇸 is the leader."
